"""Inspect or install one pinned, scoped historical receipt projection in PostgreSQL."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import tarfile
import tempfile

from convert_receipts import (ACCOUNTING, CONTROLLED, APPROVAL_PROJECTIONS, PROJECTIONS, REVOCATION_COLUMNS,
                              projection_types, unique_object)
from load_sqlite_archive import digest, private_snapshot, require
from merge_history import prepare_set


# A bounded historical slice is materialized as a JSONB document on the server.
LIMIT = 16 * 1024 * 1024
CONTRACT = "writ-migration-receipt-projection/"


def prepare(package, directory, *, ledger=None, prefix="", controlled=None):
    members = package.getmembers()
    require(len(members) <= (12 if controlled is not None else 8) and all(m.isreg() and m.size <= LIMIT for m in members)
            and sum(m.size for m in members) <= LIMIT, "unsupported historical archive size")
    meta = package.getmember("manifest.json")
    require(meta.size <= 65536, "oversized projection manifest")
    with package.extractfile(meta) as stream:
        manifest = json.load(stream, object_pairs_hook=unique_object)
    version = manifest["contract"]
    extra = set()
    if version == CONTRACT + "6":
        require(ledger is not None and isinstance(manifest["source_ledger"], str)
                and re.fullmatch("[a-f0-9]{32}", manifest["source_ledger"]),
                "invalid source identity")
        extra = {"source_ledger", "projection_contract"}
        version = CONTRACT + manifest["projection_contract"]
    if ledger is not None:
        require(extra and ledger == manifest["source_ledger"], "source ledger differs")
    versions = ("4", "5") if controlled is not None else ("1", "3", "5")
    require(version in {CONTRACT + v for v in versions}, "unsupported history contract")
    specs = dict(PROJECTIONS)
    bindings = {"projection_sql_sha256": "stage_execution_receipts.sql"}
    if controlled is not None:
        evidence = manifest["controlled_source"]
        require(set(evidence) == {"ledger_id", "sha256", "records"}
                and (evidence["ledger_id"], evidence["sha256"]) == controlled
                and type(evidence["records"]) is int and evidence["records"] >= 0
                and digest(manifest["prior_inventory_sha256"]) and digest(manifest["accounting_input_sha256"]),
                "invalid controlled-effect or accounting binding")
        extra.update(("controlled_source", "prior_inventory_sha256", "accounting_input_sha256"))
        specs.update(ACCOUNTING)
        specs.update(CONTROLLED)
        bindings["accounting_sql_sha256"] = "stage_receipt_accounting.sql"
    if version in (CONTRACT + "3", CONTRACT + "5") or (controlled is not None and "approval_sql_sha256" in manifest):
        specs.update(APPROVAL_PROJECTIONS)
        bindings["approval_sql_sha256"] = "stage_approval_requests.sql"
    if version == CONTRACT + "5":
        specs["staged_revocation"] = (REVOCATION_COLUMNS, "source_seq")
        bindings["revocation_sql_sha256"] = "stage_revocations.sql"
    fields = {"contract","schema","archive_sha256","source_rows_sha256","staged_inventory_sha256",
              "tables","assignment_sha256","streams"} | bindings.keys() | extra
    require(set(manifest) == fields and manifest["streams"].keys() == specs.keys(),
            "unexpected source or projection stream")
    for field in ("archive_sha256","source_rows_sha256","staged_inventory_sha256","assignment_sha256"):
        require(digest(manifest[field]), "invalid history binding")
    require(manifest["schema"] == "writ_copy_" + manifest["staged_inventory_sha256"][:48],
            "invalid stage schema")
    for field, filename in bindings.items():
        actual = hashlib.sha256(Path(__file__).with_name(filename).read_bytes()).hexdigest()
        require(actual == manifest[field], "projection SQL differs")
    expected = {"manifest.json"} | {name + ".copy" for name in specs}
    require(len(members) == len(expected) and {m.name for m in members} == expected, "archive members differ")
    statements = []
    for table, (columns, _) in specs.items():
        desc = manifest["streams"][table]
        kinds = projection_types(columns)
        name = table + ".copy"
        require(set(desc) == {"columns","types","bytes","sha256"} and desc["columns"] == columns.split(",")
                and desc["types"] == kinds and type(desc["bytes"]) is int and desc["bytes"] == package.getmember(name).size,
                "stream descriptor differs")
        with package.extractfile(name) as stream:
            raw = stream.read()
        require(hashlib.sha256(raw).hexdigest() == desc["sha256"], "stream digest differs")
        (directory / (prefix + name)).write_bytes(raw)
        fields = ",".join(col + " " + kind for col, kind in zip(columns.split(","), kinds, strict=True))
        statements += [
            f"CREATE TEMP TABLE {table} (row_number bigint GENERATED ALWAYS AS IDENTITY,{fields}) ON COMMIT DROP;",
            f"\\copy pg_temp.{table} ({columns}) FROM '{prefix}{name}' WITH (FORMAT binary)",
            f"INSERT INTO pg_temp.streams SELECT '{table}',coalesce(jsonb_agg(to_jsonb(r)-'row_number'"
            f" ORDER BY row_number),'[]'::jsonb) FROM pg_temp.{table} r;",
            f"DROP TABLE pg_temp.{table};",
        ]
    return manifest, statements


def run(args):
    require(digest(args.expected_archive) and args.epoch > 0 and args.tenant not in ("","*")
            and args.project not in ("","*"), "invalid installation binding")
    require(all(os.environ.get(k) for k in ("PGHOST","PGDATABASE","PGUSER")) and
            "," not in os.environ["PGHOST"] and not os.environ.get("PGHOSTADDR") and not os.environ.get("PGSERVICE"),
            "explicit database, host and login required")
    connection = "sslmode=verify-full channel_binding=" + ("prefer" if os.path.isabs(os.environ["PGHOST"]) else "require")
    with tempfile.TemporaryDirectory(prefix="writ-install-history-") as tmp:
        directory = Path(tmp)
        if args.source_directory is not None:
            source, stage, copy = prepare_set(args.archive, args.expected_archive, args.source_directory,
                                              directory, args.tenant, args.project, prepare, LIMIT)
        else:
            with tempfile.TemporaryFile(dir=directory) as frozen:
                private_snapshot(args.archive, frozen, args.expected_archive, max_bytes=LIMIT + 65536)
                with tarfile.open(fileobj=frozen, mode="r:") as archive:
                    manifest, copy = prepare(archive, directory)
            source = manifest["source_rows_sha256"]
            stage = manifest["staged_inventory_sha256"]
        script = ["BEGIN;", "SET LOCAL search_path=pg_catalog;", "SET LOCAL synchronous_commit=on;",
                  "SET LOCAL client_encoding='UTF8';",
                  "CREATE TEMP TABLE streams (name text PRIMARY KEY, entries jsonb NOT NULL) ON COMMIT DROP;", *copy,
                  "CREATE TEMP VIEW inventory AS SELECT jsonb_object_agg(name,entries) AS records FROM pg_temp.streams;",
                  "SELECT EXISTS(SELECT FROM pg_temp.streams s, LATERAL jsonb_array_elements(s.entries) r"
                  " WHERE (r->>'tenant',r->>'project') IS DISTINCT FROM (:'tenant',:'project')) AS foreign_scope \\gset",
                  r"\if :foreign_scope", "DO $$ BEGIN RAISE EXCEPTION 'foreign archive scope'; END $$;", r"\endif"]
        if args.mode == "inspect":
            script += ["SELECT encode(sha256(convert_to(records::text,'UTF8')),'hex') FROM pg_temp.inventory;"]
        else:
            function = {"install":"install_historical_projection","recover":"recover_historical_projection"}[args.mode]
            script += [f"SELECT writ_migration.{function}(:'tenant',:'project',:'source',"
                       ":'stage',:'epoch'::bigint,:'archive',records) FROM pg_temp.inventory;"]
        script.append("COMMIT;")
        variables = {"tenant":args.tenant,"project":args.project,"epoch":str(args.epoch),"archive":args.expected_archive,
                     "source":source,"stage":stage}
        command = ["psql","-XqAtw","-v","ON_ERROR_STOP=1","--dbname",connection]
        for key, value in variables.items():
            command += ["-v", key + "=" + value]
        result = subprocess.run(command, input="\n".join(script)+"\n", cwd=directory, capture_output=True,
                                check=True, text=True)
        pin = result.stdout.strip()
        require(digest(pin), "invalid installation result")
        return {**variables, "records_sha256":pin}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("inspect","install","recover"))
    parser.add_argument("archive", type=Path)
    parser.add_argument("--source-directory", type=Path, help="read the pinned source-set plan and its ledger-named archives")
    for option in ("expected-archive","tenant","project"):
        parser.add_argument("--" + option, required=True)
    parser.add_argument("--epoch", required=True, type=int)
    try:
        print(json.dumps(run(parser.parse_args()), sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, subprocess.SubprocessError):
        parser.exit(1, "historical projection unavailable\n")
