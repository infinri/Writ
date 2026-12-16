"""Load an authenticated Writ SQLite COPY archive into an isolated PostgreSQL staging schema."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "storage-fixtures"))
from postgres_copy import column_types
from sqlite_preflight import CONTRACT, REVISION, SCHEMA_DIR, expected_schema, schema_files, identifier, json_bytes


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def columns_for_source(revision=REVISION):
    columns = {}
    with closing(sqlite3.connect(":memory:")) as db:
        for name in schema_files(revision):
            db.executescript((SCHEMA_DIR / name).read_text())
        for table, in db.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name"):
            fields = db.execute(f"PRAGMA table_info({identifier(table)})").fetchall()
            columns[table] = [[field[1], kind] for field, kind in zip(fields, column_types(table, fields), strict=True)]
    return columns


def verify_manifest(archive, archive_digest, source_digest):
    members = archive.getmembers()
    manifests = [m for m in members if m.name == "manifest.json"]
    require(len(manifests) == 1 and manifests[0].isreg() and manifests[0].size <= 1024 * 1024,
            "invalid manifest member")
    with archive.extractfile(manifests[0]) as stream:
        manifest = json.load(stream)
    revision = manifest["source_revision"]
    columns = columns_for_source(revision)
    names = {"manifest.json"} | {f"tables/{table}.copy" for table in columns}
    require(len(members) == len(names) and {m.name for m in members} == names and
            all(m.isreg() for m in members), "unexpected archive members")
    schema = hashlib.sha256(json_bytes(expected_schema(revision))).hexdigest()
    require(manifest["contract"] == CONTRACT and
            manifest["source_rows_sha256"] == source_digest and manifest["schema_sha256"] == schema,
            "source commitment differs")
    projection = manifest["postgres_copy"]
    tables = projection["tables"]
    require(projection["format"] == "postgres-binary-copy/1" and projection["encoding"] == "UTF8"
            and tables.keys() == columns.keys() == manifest["table_counts"].keys(), "unsupported COPY projection")
    for table, fields in columns.items():
        spec = tables[table]
        require(spec["columns"] == fields and digest(spec["sha256"])
                and type(spec["rows"]) is int and spec["rows"] >= 0 and spec["rows"] == manifest["table_counts"][table]
                and type(spec["bytes"]) is int and spec["bytes"] == archive.getmember(f"tables/{table}.copy").size,
                "invalid COPY table commitment")
    inventory = {"contract": "writ-postgres-source-stage/1", "archive_sha256": archive_digest,
                 "source_rows_sha256": source_digest, "schema_sha256": schema, "tables": tables}
    return tables, hashlib.sha256(json_bytes(inventory)).hexdigest()


def private_snapshot(path, frozen, expected, *, max_bytes=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as original:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                "archive must be a private regular file")
        if max_bytes is None:
            shutil.copyfileobj(original, frozen)
        else:
            require(info.st_size <= max_bytes, "oversized archive")
            frozen.write(original.read(max_bytes + 1))
            require(frozen.tell() <= max_bytes, "oversized archive")
    frozen.seek(0)
    require(hashlib.file_digest(frozen, "sha256").hexdigest() == expected, "archive digest differs")
    frozen.seek(0)


def sql_check(condition):
    return f"DO $$ BEGIN IF ({condition}) IS DISTINCT FROM true THEN RAISE EXCEPTION 'invalid isolated COPY stage'; END IF; END $$;"


def check_staging_table(name):
    return sql_check(f"""EXISTS (SELECT FROM pg_class c WHERE c.oid='{name}'::regclass
        AND c.relkind='r' AND c.relpersistence='p' AND c.relowner=current_user::regrole
        AND NOT c.relrowsecurity AND NOT c.relhasrules AND NOT c.relhastriggers AND NOT c.relhassubclass
        AND NOT c.relispartition AND NOT c.relhasindex
        AND NOT EXISTS (SELECT FROM pg_constraint k WHERE k.conrelid=c.oid AND k.contype<>'n')
        AND NOT EXISTS (SELECT FROM pg_attribute att JOIN pg_type t ON t.oid=att.atttypid
                        WHERE att.attrelid=c.oid AND att.attnum>0 AND (att.attisdropped OR
                            att.attgenerated<>'' OR att.atthasdef OR att.attcollation<>t.typcollation))
        AND NOT EXISTS (SELECT FROM aclexplode(c.relacl) a WHERE a.grantee<>c.relowner)
        AND NOT EXISTS (SELECT FROM pg_attribute att, LATERAL aclexplode(att.attacl) a
                        WHERE att.attrelid=c.oid AND a.grantee<>c.relowner))""")


def check_columns(name, descriptor):
    expected = ",".join("'" + item + "'" for item in descriptor)
    return sql_check(f"""(SELECT array_agg(a.attname||':'||format_type(a.atttypid,a.atttypmod)||':'||
            a.attidentity::text||':'||a.attnotnull::text ORDER BY a.attnum)
        FROM pg_attribute a WHERE a.attrelid='{name}'::regclass AND a.attnum>0 AND NOT a.attisdropped)=ARRAY[{expected}]""")


def stage_tables(session, archive, directory, tables, archive_digest, source_digest, staged, conversion):
    # The full digest in the retained binding disambiguates truncated schema names.
    schema = "writ_copy_" + staged[:48]
    quoted = identifier(schema)

    def exchange(statements):
        session.stdin.write("\n".join([*statements, r"\echo writ_copy_ready"]) + "\n")
        session.stdin.flush()
        require(session.stdout.readline().rstrip("\n") == "writ_copy_ready", "stage operation failed")

    exchange([
        "BEGIN;", "SET LOCAL search_path=pg_catalog;", "SET LOCAL synchronous_commit=on;",
        "SET LOCAL client_encoding='UTF8';",
        sql_check("current_setting('server_encoding')='UTF8'"),
        f"SELECT pg_advisory_xact_lock(hashtextextended('{schema}',0)) \\g /dev/null",
        f"SELECT to_regnamespace('{schema}') IS NULL AS new_stage \\gset",
        r"\if :new_stage", f"CREATE SCHEMA {quoted};",
        f"CREATE TABLE {quoted}.stage_binding (archive text NOT NULL, source_rows text NOT NULL, inventory text NOT NULL);",
        f"INSERT INTO {quoted}.stage_binding VALUES ('{archive_digest}','{source_digest}','{staged}');", r"\endif",
        sql_check(f"""EXISTS (SELECT FROM pg_namespace n WHERE n.nspname='{schema}'
            AND n.nspowner=current_user::regrole AND NOT EXISTS (SELECT FROM aclexplode(n.nspacl) a WHERE a.grantee<>n.nspowner))"""),
        f"LOCK TABLE ONLY {quoted}.stage_binding IN ACCESS EXCLUSIVE MODE;",
        check_staging_table(f"{quoted}.stage_binding"),
        check_columns(f"{quoted}.stage_binding", [f"{field}:text::true" for field in ("archive","source_rows","inventory")]),
        sql_check(f"""(SELECT count(*)=1 AND bool_and(archive='{archive_digest}' AND source_rows='{source_digest}' AND inventory='{staged}')
                         FROM ONLY {quoted}.stage_binding)"""),
    ])
    for table, spec in tables.items():
        name = f"{quoted}.{identifier(table)}"
        fields = ",".join(identifier(col) for col, _ in spec["columns"])
        definitions = ",".join(f"{identifier(col)} {kind}" for col, kind in spec["columns"])
        with archive.extractfile(f"tables/{table}.copy") as data, (directory / "input").open("xb+") as target:
            shutil.copyfileobj(data, target)
            target.seek(0)
            require(hashlib.file_digest(target, "sha256").hexdigest() == spec["sha256"], "table stream differs")
        # Verify the durable column order and PostgreSQL types, including empty tables.
        descriptor = ["copy_order:bigint:a:true"] + [f"{col}:{kind}::false" for col, kind in spec["columns"]]
        exchange([
            r"\if :new_stage",
            f"CREATE TABLE {name} (copy_order bigint GENERATED ALWAYS AS IDENTITY, {definitions});",
            f"\\copy {name} ({fields}) FROM 'input' WITH (FORMAT binary)", r"\endif",
            f"LOCK TABLE ONLY {name} IN ACCESS EXCLUSIVE MODE;",
            check_staging_table(name),
            check_columns(name, descriptor),
            sql_check(f"""(SELECT count(*)={spec['rows']} AND count(DISTINCT copy_order)=count(*)
                AND coalesce(min(copy_order),1)=1 AND coalesce(max(copy_order),0)=count(*) FROM ONLY {name})"""),
            f"\\copy (SELECT {fields} FROM ONLY {name} ORDER BY copy_order) TO 'readback' WITH (FORMAT binary)",
        ])
        with (directory / "readback").open("rb") as returned:
            require(os.fstat(returned.fileno()).st_size == spec["bytes"] and
                    hashlib.file_digest(returned, "sha256").hexdigest() == spec["sha256"], "staged readback differs")
        (directory / "input").unlink()
        (directory / "readback").unlink()
    exchange([
        sql_check(f"""(SELECT count(*)={1 + 2*len(tables)} AND bool_and(
            c.relkind IN ('r','S') AND c.relpersistence='p' AND c.relowner=current_user::regrole
            AND NOT c.relrowsecurity AND NOT c.relhassubclass
            AND NOT EXISTS (SELECT FROM aclexplode(c.relacl) a WHERE a.grantee<>c.relowner))
            FROM pg_class c WHERE c.relnamespace='{schema}'::regnamespace)
            AND NOT EXISTS (SELECT FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                            WHERE c.relnamespace='{schema}'::regnamespace)"""),
    ])
    if conversion is not None:
        conversion(exchange, schema, directory)
    exchange(["COMMIT;"])
    return {"schema": schema, "archive_sha256": archive_digest, "source_rows_sha256": source_digest,
            "staged_inventory_sha256": staged, "tables": len(tables)}


def load(path, archive_digest, source_digest, expected_stage=None, *, conversion=None):
    require(digest(archive_digest) and digest(source_digest) and (expected_stage is None or digest(expected_stage)),
            "invalid migration commitment")
    require(all(os.environ.get(k) for k in ("PGHOST", "PGDATABASE", "PGUSER")) and
            "," not in os.environ["PGHOST"] and not os.environ.get("PGSERVICE") and not os.environ.get("PGHOSTADDR"),
            "specify a single staging host, database and login")
    local_socket = os.path.isabs(os.environ["PGHOST"])
    connection = "sslmode=verify-full channel_binding=" + ("prefer" if local_socket else "require")
    with tempfile.TemporaryDirectory(prefix="writ-copy-load-") as temporary:
        directory = Path(temporary)
        with tempfile.TemporaryFile(dir=directory) as frozen:
            private_snapshot(path, frozen, archive_digest)
            with tarfile.open(fileobj=frozen, mode="r:") as archive:
                tables, staged = verify_manifest(archive, archive_digest, source_digest)
                require(expected_stage is None or expected_stage == staged, "staged commitment differs")
                with subprocess.Popen(["psql", "-XqAtw", "-v", "ON_ERROR_STOP=1", "--dbname", connection],
                                      cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, text=True, umask=0o077) as session:
                    try:
                        result = stage_tables(session, archive, directory, tables, archive_digest, source_digest, staged, conversion)
                    finally:
                        session.stdin.close()  # EOF rolls back any incomplete transaction.
                    require(session.wait() == 0, "stage completion is uncertain")
                    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--expected-archive", required=True)
    parser.add_argument("--expected-source-rows", required=True)
    parser.add_argument("--expected-stage")
    args = parser.parse_args()
    try:
        print(json.dumps(load(args.archive, args.expected_archive, args.expected_source_rows, args.expected_stage),
                         sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, tarfile.TarError):
        parser.exit(1, "PostgreSQL COPY stage could not be verified\n")


if __name__ == "__main__":
    main()
