"""Compare pinned multi-ledger accounting and controlled-effect projections with a PostgreSQL target."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

from controlled_history import CONTRACT as CONTROLLED_SOURCE
from convert_receipts import unique_object
from install_history import LIMIT, prepare
from postgres_copy import HEADER, TRAILER, write_row
from sqlite_copy_archive import publish_private_archive
from load_sqlite_archive import digest, json_bytes, private_snapshot, require, sql_check

# The sink observer exports collision facts without disclosing target keys.
# Each observed row also commits to its complete original binding and outcome.
SINK = """
SELECT jsonb_build_object('contract','writ-controlled-sink-inventory/1',
    'system',(SELECT system_identifier::text FROM pg_control_system()),
    'database',(SELECT oid::bigint FROM pg_database WHERE datname=current_database()),
    'scopes',coalesce((SELECT jsonb_agg(to_jsonb(s) ORDER BY tenant COLLATE "C",project COLLATE "C")
        FROM writ_effect_sink.scope s),'[]'),
    'occupied',coalesce((SELECT jsonb_agg(jsonb_build_array(num,identity,commitment) ORDER BY num,identity,commitment)
        FROM (SELECT permit num,encode(sha256(convert_to(jsonb_build_array(tenant,idempotency_key)::text,'UTF8')),'hex') identity,
                encode(sha256(convert_to(jsonb_build_array('dispatch',to_jsonb(d))::text,'UTF8')),'hex') commitment
                FROM writ_effect_sink.dispatch_binding d
              UNION ALL SELECT permit,encode(sha256(convert_to(jsonb_build_array(tenant,idempotency_key)::text,'UTF8')),'hex'),
                encode(sha256(convert_to(jsonb_build_array('permit',to_jsonb(p))::text,'UTF8')),'hex')
                FROM writ_effect_sink.permit p) r),'[]'));
"""

# Include the database identity and complete migration-relevant state, including
# consumed permit allocations for which the target retains no receipt.
BASELINE = """
CREATE TEMP VIEW target_baseline AS
SELECT encode(sha256(convert_to(jsonb_build_array('writ-accounting-target/1',
    (SELECT system_identifier::text FROM pg_control_system()),
    (SELECT oid::bigint FROM pg_database WHERE datname=current_database()),
    (SELECT next_permit FROM writ_ledger.permit_allocator WHERE singleton),
    (SELECT encode(sha256(coalesce(string_agg(sha256(convert_to(to_jsonb(a)::text,'UTF8')),''::bytea
        ORDER BY tenant COLLATE "C",project COLLATE "C"),''::bytea)),'hex') FROM writ_migration.writer_admission a),
    (SELECT encode(sha256(coalesce(string_agg(sha256(convert_to(to_jsonb(q)::text,'UTF8')),''::bytea
        ORDER BY tenant COLLATE "C"),''::bytea)),'hex') FROM writ_ledger.tenant_quota q),
    (SELECT encode(sha256(coalesce(string_agg(sha256(convert_to(to_jsonb(b)::text,'UTF8')),''::bytea
        ORDER BY tenant COLLATE "C",project COLLATE "C"),''::bytea)),'hex') FROM writ_ledger.takeover_sink b),
    (SELECT encode(sha256(coalesce(string_agg(sha256(convert_to(to_jsonb(g)::text,'UTF8')),''::bytea
        ORDER BY tenant COLLATE "C",idempotency_key COLLATE "C"),''::bytea)),'hex') FROM writ_ledger.m4_grant_use g),
    (SELECT encode(sha256(coalesce(string_agg(sha256(convert_to(to_jsonb(p)::text,'UTF8')),''::bytea
        ORDER BY tenant COLLATE "C",idempotency_key COLLATE "C"),''::bytea)),'hex') FROM writ_ledger.promotion_receipt p),
    (SELECT encode(sha256(coalesce(string_agg(sha256(convert_to(to_jsonb(r)::text,'UTF8')),''::bytea
        ORDER BY tenant COLLATE "C",idempotency_key COLLATE "C"),''::bytea)),'hex') FROM writ_ledger.execution_receipt r)
)::text,'UTF8')),'hex') AS pin;
"""


def sources(directory, path, plan_pin, packages, sink_file):
    with tempfile.TemporaryFile(dir=directory) as frozen:
        private_snapshot(path, frozen, plan_pin, max_bytes=65536)
        plan = json.load(frozen, object_pairs_hook=unique_object)
    require(set(plan) == {"contract", "target_sha256", "sink_sha256", "sources"}
            and plan["contract"] == "writ-accounting-source-set/1" and digest(plan["target_sha256"])
            and digest(plan["sink_sha256"]) and isinstance(plan["sources"], list) and 2 <= len(plan["sources"]) <= 64,
            "invalid accounting source set")
    with tempfile.TemporaryFile(dir=directory) as frozen:
        private_snapshot(sink_file, frozen, plan["sink_sha256"], max_bytes=LIMIT)
        sink = json.load(frozen, object_pairs_hook=unique_object)
    require(set(sink) == {"contract","system","database","scopes","occupied"}
            and sink["contract"] == "writ-controlled-sink-inventory/1" and isinstance(sink["system"], str)
            and type(sink["database"]) is int and isinstance(sink["scopes"], list)
            and isinstance(sink["occupied"], list), "invalid sink snapshot")
    for row in sink["occupied"]:
        require(isinstance(row,list) and len(row)==3 and type(row[0]) is int and 0<row[0]<2**63
                and digest(row[1]) and digest(row[2]), "invalid sink permit binding")
    with (directory/"sink.copy").open("xb") as copy:
        copy.write(HEADER)
        write_row(["text"],[json_bytes(sink).decode()],copy.write)
        copy.write(TRAILER)
    sql = [sql_check(f"(SELECT pin FROM pg_temp.target_baseline)='{plan['target_sha256']}'"),
           "CREATE TEMP TABLE sink_doc(doc jsonb NOT NULL) ON COMMIT DROP;",
           "CREATE TEMP TABLE sink_input(doc text NOT NULL) ON COMMIT DROP;",
           r"\copy pg_temp.sink_input FROM 'sink.copy' WITH (FORMAT binary)",
           "INSERT INTO pg_temp.sink_doc SELECT doc::jsonb FROM pg_temp.sink_input;",
           "CREATE TEMP TABLE streams(name text PRIMARY KEY,entries jsonb NOT NULL) ON COMMIT DROP;",
           "CREATE TEMP TABLE source_set(ord integer PRIMARY KEY,ledger text UNIQUE,controlled_count bigint) ON COMMIT DROP;",
           "CREATE TEMP TABLE records(ord integer,name text,entry jsonb) ON COMMIT DROP;"]
    remaining = LIMIT + 65536
    seen = set()
    for index, source in enumerate(plan["sources"]):
        require(set(source) == {"ledger", "projection_sha256", "controlled_sha256"}, "invalid source fields")
        ledger = source["ledger"]
        require(isinstance(ledger, str) and re.fullmatch("[a-f0-9]{32}", ledger) and ledger not in seen
                and digest(source["projection_sha256"]) and digest(source["controlled_sha256"]), "invalid source identity")
        seen.add(ledger)
        with tempfile.TemporaryFile(dir=directory) as frozen:
            private_snapshot(packages / (ledger + ".tar"), frozen, source["projection_sha256"], max_bytes=remaining)
            frozen.seek(0, 2)
            remaining -= frozen.tell()
            frozen.seek(0)
            with tarfile.open(fileobj=frozen, mode="r:") as package:
                manifest, copy = prepare(package, directory, prefix=f"{index}-",
                                         controlled=(ledger, source["controlled_sha256"]))
        require(manifest["prior_inventory_sha256"] == plan["target_sha256"], "accounting source targets another inventory")
        sql.extend(copy)
        sql += [f"INSERT INTO pg_temp.source_set VALUES ({index},'{ledger}',{manifest['controlled_source']['records']});",
                f"INSERT INTO pg_temp.records SELECT {index},name,r FROM pg_temp.streams, LATERAL jsonb_array_elements(entries) r;",
                "TRUNCATE pg_temp.streams;"]
    sql.append(Path(__file__).with_suffix(".sql").read_text())
    return sql, {source["ledger"]: source["controlled_sha256"] for source in plan["sources"]}


def run(args):
    require(all(os.environ.get(k) for k in ("PGHOST","PGDATABASE","PGUSER")) and "," not in os.environ["PGHOST"]
            and not os.environ.get("PGHOSTADDR") and not os.environ.get("PGSERVICE"), "explicit database, host and login required")
    connection = "sslmode=verify-full channel_binding=" + ("prefer" if os.path.isabs(os.environ["PGHOST"]) else "require")
    with tempfile.TemporaryDirectory(prefix="writ-accounting-set-") as tmp:
        directory = Path(tmp)
        script = ["BEGIN ISOLATION LEVEL REPEATABLE READ;", "SET LOCAL search_path=pg_catalog;",
                  "SET LOCAL row_security=off;", "SET LOCAL client_encoding='UTF8';"]
        if args.mode == "sink":
            script += [sql_check("(SELECT count(*) FROM writ_effect_sink.dispatch_binding)"
                                 "+(SELECT count(*) FROM writ_effect_sink.permit)<=65536"), SINK]
        else:
            script.append(BASELINE)
        if args.mode == "baseline":
            script.append("SELECT jsonb_build_object('target_sha256',pin) FROM pg_temp.target_baseline;")
        elif args.mode == "reconcile":
            require(digest(args.expected_plan) and args.plan is not None and args.source_directory is not None, "missing source plan")
            projected, commitments = sources(directory, args.plan, args.expected_plan, args.source_directory, args.sink)
            script.extend(projected)
            script.extend([r"\o effect-rows", """SELECT json_build_array(ledger,original,tenant,key,fp,result,effect_seq)
                FROM pg_temp.outcomes ORDER BY ord, ('permit-'||original) COLLATE "C";""", r"\o"])
        script.append("ROLLBACK;")
        result = subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1","--dbname",connection],
                                cwd=directory, input="\n".join(script)+"\n", capture_output=True, text=True, check=True)
        report = json.loads(result.stdout)
        if args.mode == "sink":
            raw = json_bytes(report)
            require(len(raw) <= LIMIT, "sink inventory too large")
            return {"sink_sha256": publish_private_archive(args.destination, lambda out: out.write(raw))}
        require(digest(report["target_sha256"]), "invalid readback")
        if args.mode == "reconcile":
            # Recreate each independent effect owner commitment from the actual PostgreSQL
            # readback; the source owner hashes the lexical SQLite permit-ID ordering.
            hashes = {ledger: hashlib.sha256(json_bytes([CONTROLLED_SOURCE, ledger]) + b"\n") for ledger in commitments}
            with (directory / "effect-rows").open(encoding="utf-8") as readback:
                for raw in readback:
                    ledger, *row = json.loads(raw)
                    hashes[ledger].update(json_bytes(row) + b"\n")
            require(all(hashes[ledger].hexdigest() == pin for ledger, pin in commitments.items()),
                    "controlled owner readback differs")
            report["plan_sha256"] = args.expected_plan
            report["reconciliation_sha256"] = hashlib.sha256(json_bytes(["writ-accounting-reconciliation/1", report])).hexdigest()
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("baseline")
    sub.add_parser("sink").add_argument("destination", type=Path)
    reconcile = sub.add_parser("reconcile")
    reconcile.add_argument("plan", type=Path)
    reconcile.add_argument("--expected-plan", required=True)
    reconcile.add_argument("--sink", required=True, type=Path)
    reconcile.add_argument("--source-directory", required=True, type=Path)
    try:
        print(json.dumps(run(parser.parse_args()), sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, tarfile.TarError, subprocess.SubprocessError):
        parser.exit(1, "accounting or controlled-effect reconciliation unavailable\n")
