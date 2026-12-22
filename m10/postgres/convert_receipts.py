"""Export historical receipt projections from an independently bound PostgreSQL source stage."""

import argparse
import csv
import hashlib
import io
import json
import re
from pathlib import Path
import sys
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile

from load_sqlite_archive import digest, json_bytes, load, private_snapshot, require, sql_check
from postgres_copy import HEADER, TRAILER, write_row
from sqlite_copy_archive import add_member, publish_private_archive


SOURCE_TABLES = ("meta", "receipts", "receipt_permits", "receipt_events", "grants", "grant_uses", "reconciliations")
PROJECTIONS = {
    "staged_execution_receipt": ("tenant,project,idempotency_key,fingerprint,grant_label,status,permit,outstanding_charge",
                                 'tenant COLLATE "C",idempotency_key COLLATE "C"'),
    "staged_receipt_event": ("source_seq,tenant,project,idempotency_key,status,cause", "source_seq"),
    "staged_grant_use": ("source_seq,label,tenant,project,idempotency_key", "source_seq"),
    "staged_reconciliation": ("source_seq,receipt_event_seq,tenant,project,idempotency_key,status,evidence,source_permit,target_permit",
                              "source_seq"),
}


APPROVAL_PROJECTIONS = {
    "staged_approval_request": ("request_id,tenant,project,context,context_fingerprint,created_at,expires_at,status",
                                'request_id COLLATE "C"'),
    "staged_request_creation": ("source_seq,request_id,tenant,project,effective,request_fingerprint,policy_bundle_sha,provenance_version",
                                "source_seq"),
}

REVOCATION_TABLES = ("revocations", "subjects", "credentials", "role_assignments", "signoffs",
                     "approval_grants", "ledger_sequence", "challenges")
REVOCATION_COLUMNS = ("source_seq,source_ledger_seq,source_event_seq,target_kind,target_id,tenant,project,"
                      "actor_issuer,actor_subject,credential_id,channel,effective,reason,use_state,"
                      "challenge_id,operation,challenge_digest,context_fingerprint")

CONTROLLED = {"staged_controlled_effect": (
    "source_ledger,source_permit,target_permit,tenant,project,idempotency_key,fingerprint,result,source_effect_seq",
    "source_permit")}

INTEGER_COLUMNS = {"source_ledger_seq", "source_event_seq", "permit", "source_seq", "receipt_event_seq", "source_permit", "target_permit", "source_effect_seq"}


ACCOUNTING = {
    "staged_tenant_charge": ("tenant,quota_limit,prior_outstanding,source_charge,projected_charge,expected_outstanding",
                             'tenant COLLATE "C"'),
    "staged_permit_allocator": ("source_last_issued,prior_next_permit,expected_next_permit", "source_last_issued"),
    "staged_permit_range": ("source_first,source_last,target_first", "source_first"),
}
INTEGER_COLUMNS.update(col for columns, _ in ACCOUNTING.values() for col in columns.split(",") if col != "tenant")


def projection_types(columns):
    return ["bigint" if col in INTEGER_COLUMNS else "boolean" if col == "outstanding_charge" else "text"
            for col in columns.split(",")]


ASSIGNMENT_COLUMNS = ("source_ledger", "tenant", "idempotency_key", "fingerprint", "project",
                      "source_permit", "target_permit")


def write_assignments(frozen, destination):
    # Keep the last physical line so quoted empty permit strings stay distinct
    # from PostgreSQL CSV's unquoted NULL. A valid allocation has two numbers
    # or two absent permits.
    last_line = ""

    def lines():
        nonlocal last_line
        for last_line in frozen:
            yield last_line

    rows = csv.reader(lines(), strict=True)
    require(next(rows, None) == list(ASSIGNMENT_COLUMNS), "assignment header differs")
    with destination.open("xb") as output:
        output.write(HEADER)
        types = ("text",) * len(ASSIGNMENT_COLUMNS)
        for row in rows:
            require(len(row) == len(ASSIGNMENT_COLUMNS) and all(row[:5]), "invalid assignment record")
            if not all(row[5:]):
                require(row[5:] == ["", ""] and last_line.rstrip("\r\n").endswith(",,"),
                        "invalid optional permits")
                row[5:] = [None, None]
            write_row(types, row, output.write)
        output.write(TRAILER)


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate accounting field")
    return obj


def prepare_accounting(directory, path, pin, stage, assignments):
    with tempfile.TemporaryFile(dir=directory) as frozen:
        private_snapshot(path, frozen, pin)
        document = json.load(frozen, object_pairs_hook=unique_object)
    require(set(document) == {"contract", "stage_sha256", "assignment_sha256", "prior_inventory_sha256",
                              "allocator", "quota", "permit_ranges"} and
            document["contract"] == "writ-migration-accounting-input/1" and
            document["stage_sha256"] == stage and document["assignment_sha256"] == assignments and
            digest(document["prior_inventory_sha256"]), "accounting input commitments differ")
    for name, columns, records in (
        ("allocator_input", "prior_next_permit,expected_next_permit", [document["allocator"]]),
        ("quota_input", "tenant,quota_limit,prior_outstanding,expected_outstanding", document["quota"]),
        ("staged_permit_range", "source_first,source_last,target_first", document["permit_ranges"]),
    ):
        require(type(records) is list, "expected accounting records")
        fields = columns.split(",")
        with (directory / (name + ".copy")).open("xb") as output:
            output.write(HEADER)
            for record in records:
                require(type(record) is dict and set(record) == set(fields), "invalid accounting fields")
                row = [record[field] for field in fields]
                for field, value in zip(fields, row, strict=True):
                    if field == "tenant":
                        require(isinstance(value, str) and value, "invalid accounting tenant")
                    else:
                        require(type(value) is int and 0 <= value < 2**63, "invalid accounting integer")
                write_row(projection_types(columns), row, output.write)
            output.write(TRAILER)
    return document["prior_inventory_sha256"]


def convert(archive, archive_digest, source_digest, stage_digest, assignments, assignments_digest, output, accounting=None, accounting_digest=None,
            *, include_approvals=False, include_revocations=False, controlled_effects=None, controlled_pin=None, source_ledger=None):
    require(digest(stage_digest) and digest(assignments_digest), "invalid receipt migration commitments")
    with tempfile.TemporaryDirectory(prefix="writ-receipt-convert-") as scratch:
        directory = Path(scratch)
        with tempfile.TemporaryFile(dir=directory) as frozen:
            private_snapshot(assignments, frozen, assignments_digest)
            with io.TextIOWrapper(frozen, encoding="utf-8", newline="") as records:
                write_assignments(records, directory / "assignments.copy")
        projection = Path(__file__).with_name("stage_execution_receipts.sql").read_bytes()

        projections = PROJECTIONS.copy()
        extra_manifest = {}
        require((accounting is None) == (accounting_digest is None), "accounting requires both file and digest")
        if accounting is not None:
            prior_inventory = prepare_accounting(directory, accounting, accounting_digest, stage_digest, assignments_digest)
            accounting_sql = Path(__file__).with_name("stage_receipt_accounting.sql").read_bytes()
            extra_manifest = {"accounting_input_sha256": accounting_digest, "prior_inventory_sha256": prior_inventory,
                              "accounting_sql_sha256": hashlib.sha256(accounting_sql).hexdigest()}
            projections.update(ACCOUNTING)

        if source_ledger is not None:
            require(isinstance(source_ledger, str) and re.fullmatch("[0-9a-f]{32}", source_ledger)
                    and accounting is None and controlled_effects is None, "invalid historical source identity")
        if include_revocations:
            include_approvals = True
            revocations_sql = Path(__file__).with_name("stage_revocations.sql").read_bytes()
            extra_manifest["revocation_sql_sha256"] = hashlib.sha256(revocations_sql).hexdigest()
            projections["staged_revocation"] = (REVOCATION_COLUMNS, "source_seq")
        if include_approvals:
            approvals_sql = Path(__file__).with_name("stage_approval_requests.sql").read_bytes()
            extra_manifest["approval_sql_sha256"] = hashlib.sha256(approvals_sql).hexdigest()
            projections.update(APPROVAL_PROJECTIONS)

        if (controlled_effects is None) != (controlled_pin is None):
            raise ValueError("controlled owner requires both source and commitment")
        if controlled_effects is not None:
            from controlled_history import capture

            require(accounting is not None and digest(controlled_pin), "controlled outcomes require permit accounting")
            with (directory / "controlled.copy").open("xb") as evidence:
                owner_ledger, source_count, actual = capture(controlled_effects, evidence)
            require(actual == controlled_pin, "controlled source differs")
            extra_manifest["controlled_source"] = {"ledger_id": owner_ledger, "sha256": actual, "records": source_count}
            projections.update(CONTROLLED)

        def project(exchange, schema, session_dir):
            shutil.move(directory / "assignments.copy", session_dir / "assignments.copy")
            # Read from the tables locked and verified in this transaction.
            # Identifiers below are generated by the loader or fixed above.
            for table in SOURCE_TABLES:
                exchange([f'CREATE TEMP VIEW {table} AS SELECT * FROM ONLY "{schema}".{table};'])
            if source_ledger is not None:
                exchange([sql_check(f"(SELECT value FROM pg_temp.meta WHERE key='ledger_id')='{source_ledger}'")])
            exchange([
                "CREATE TEMP TABLE assignment_input (source_ledger text,tenant text,idempotency_key text,"
                " fingerprint text,project text,source_permit text,target_permit text) ON COMMIT DROP;",
                "\\copy pg_temp.assignment_input FROM 'assignments.copy' WITH (FORMAT binary)",
                "CREATE TEMP VIEW receipt_assignment AS SELECT source_ledger,tenant,idempotency_key,fingerprint,"
                " project,source_permit::bigint AS source_permit,target_permit::bigint AS target_permit"
                " FROM pg_temp.assignment_input;",
                projection.decode("utf-8"),
                sql_check("""NOT EXISTS (SELECT FROM pg_temp.staged_execution_receipt
                    WHERE outstanding_charge IS DISTINCT FROM (status IN ('reserved','dispatched','unknown_reconcile'))
                       OR permit<=0 OR (status='reserved' AND permit IS NOT NULL)
                       OR (status='dispatched' AND permit IS NULL))
                    AND NOT EXISTS (SELECT FROM pg_temp.staged_execution_receipt WHERE permit IS NOT NULL
                                    GROUP BY permit HAVING count(*)>1)
                    AND NOT EXISTS (SELECT FROM pg_temp.staged_execution_receipt
                                    GROUP BY tenant,idempotency_key HAVING count(*)>1)"""),
            ])
            if accounting is not None:
                exchange([f'CREATE TEMP VIEW counters AS SELECT * FROM ONLY "{schema}".counters;'])
                for name, definition in (
                    ("allocator_input", "prior_next_permit bigint, expected_next_permit bigint"),
                    ("quota_input", 'tenant text COLLATE "C" PRIMARY KEY, quota_limit bigint, prior_outstanding bigint,'
                                   ' expected_outstanding bigint'),
                    ("staged_permit_range", "source_first bigint PRIMARY KEY, source_last bigint, target_first bigint UNIQUE"),
                ):
                    shutil.move(directory / (name + ".copy"), session_dir / "input.copy")
                    exchange([f"CREATE TEMP TABLE {name} ({definition}) ON COMMIT DROP;",
                              f"\\copy pg_temp.{name} FROM 'input.copy' WITH (FORMAT binary)"])
                    (session_dir / "input.copy").unlink()
                exchange([accounting_sql.decode("utf-8")])
            if include_approvals:
                for table in ("approval_requests", "approval_events"):
                    exchange([f'CREATE TEMP VIEW {table} AS SELECT * FROM ONLY "{schema}".{table};'])
                exchange([approvals_sql.decode("utf-8")])
            if include_revocations:
                for table in REVOCATION_TABLES:
                    exchange([f'CREATE TEMP VIEW {table} AS SELECT * FROM ONLY "{schema}".{table};'])
                exchange([revocations_sql.decode("utf-8")])
            if controlled_effects is not None:
                shutil.move(directory / "controlled.copy", session_dir / "controlled.copy")
                # owner_ledger has been parsed as a fixed lowercase hex ledger identity.
                exchange([sql_check(f"(SELECT value FROM pg_temp.meta WHERE key='ledger_id')='{owner_ledger}'"),
                          'CREATE TEMP TABLE controlled_input (source_permit bigint PRIMARY KEY,tenant text COLLATE "C",'
                          ' idempotency_key text COLLATE "C",fingerprint text COLLATE "C",result text COLLATE "C",'
                          ' source_effect_seq bigint UNIQUE) ON COMMIT DROP;',
                          "\\copy pg_temp.controlled_input FROM 'controlled.copy' WITH (FORMAT binary)",
                          """CREATE TEMP TABLE staged_controlled_effect ON COMMIT DROP AS
                             SELECT a.source_ledger,c.source_permit,a.target_permit,a.tenant,a.project,a.idempotency_key,
                                    a.fingerprint,c.result,c.source_effect_seq
                             FROM pg_temp.controlled_input c JOIN pg_temp.receipt_assignment a
                               ON (c.source_permit,c.tenant,c.idempotency_key,c.fingerprint)=
                                  (a.source_permit,a.tenant,a.idempotency_key,a.fingerprint)
                             JOIN pg_temp.staged_execution_receipt r ON (r.tenant,r.project,r.idempotency_key,r.permit)=
                                  (a.tenant,a.project,a.idempotency_key,a.target_permit)
                             WHERE r.status IN ('dispatched','unknown_reconcile')
                                OR (r.status='observed_success' AND c.result='applied')
                                OR (r.status='observed_failure' AND c.result='failed');""",
                          sql_check(f"(SELECT count(*) FROM pg_temp.staged_controlled_effect)={source_count}")])
            for table, (columns, order) in projections.items():
                descriptors = ",".join(f"('{col}','{kind}')" for col, kind in
                                       zip(columns.split(","), projection_types(columns), strict=True))
                exchange([sql_check(f"""NOT EXISTS (SELECT FROM (VALUES {descriptors}) AS expected(name,kind)
                            LEFT JOIN pg_attribute a ON a.attrelid='pg_temp.{table}'::regclass
                                AND a.attname=expected.name AND NOT a.attisdropped
                            WHERE format_type(a.atttypid,a.atttypmod) IS DISTINCT FROM expected.kind)"""),
                          f"\\copy (SELECT {columns} FROM pg_temp.{table} ORDER BY {order}) "
                          f"TO '{table}.copy' WITH (FORMAT binary)"])
                shutil.move(session_dir / (table + ".copy"), directory / (table + ".copy"))

        result = load(archive, archive_digest, source_digest, stage_digest, conversion=project)
        version = "3" if include_approvals else ("2" if accounting is not None else "1")
        if controlled_effects is not None:
            version = "4"
        if include_revocations:
            version = "5"
        if source_ledger is not None:
            extra_manifest.update(source_ledger=source_ledger, projection_contract=version)
            version = "6"
        manifest = {"contract": "writ-migration-receipt-projection/" + version, **result, **extra_manifest,
                    "assignment_sha256": assignments_digest, "projection_sql_sha256": hashlib.sha256(projection).hexdigest(),
                    "streams": {}}

        def write_archive(output_file):
            with tarfile.open(fileobj=output_file, mode="w|", format=tarfile.USTAR_FORMAT) as package:
                for table, (columns, _) in projections.items():
                    path = directory / (table + ".copy")
                    with path.open("rb") as stream:
                        size = path.stat().st_size
                        manifest["streams"][table] = {"columns": columns.split(","), "types": projection_types(columns), "bytes": size,
                                                      "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
                        stream.seek(0)
                        add_member(package, path.name, stream, size)
                raw = json_bytes(manifest)
                add_member(package, "manifest.json", io.BytesIO(raw), len(raw))

        return publish_private_archive(output, write_archive)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "assignments", "destination"):
        parser.add_argument(name, type=Path)
    for name in ("archive", "source-rows", "stage", "assignments"):
        parser.add_argument("--expected-" + name, required=True)
    parser.add_argument("--include-approvals", action="store_true",
                        help="also map approval request state and its original creation audit")
    parser.add_argument("--include-revocations", action="store_true",
                        help="also map approvals and corroborated historical human revocations")
    parser.add_argument("--source-ledger", help="bind this historical slice to the verified source ledger identity")
    parser.add_argument("--target-accounting", type=Path)
    parser.add_argument("--expected-target-accounting")
    parser.add_argument("--controlled-effects", type=Path)
    parser.add_argument("--expected-controlled-effects")
    args = parser.parse_args()
    # Match PostgreSQL text capacity instead of the csv module's default 128 KiB limit.
    csv.field_size_limit(sys.maxsize)
    try:
        print(convert(args.archive, args.expected_archive, args.expected_source_rows, args.expected_stage,
                      args.assignments, args.expected_assignments, args.destination, args.target_accounting,
                      args.expected_target_accounting, include_approvals=args.include_approvals,
                      include_revocations=args.include_revocations, controlled_effects=args.controlled_effects, controlled_pin=args.expected_controlled_effects,
                      source_ledger=args.source_ledger))
    except (OSError, ValueError, KeyError, TypeError, csv.Error, sqlite3.Error, tarfile.TarError, subprocess.SubprocessError):
        parser.exit(1, "receipt projection could not be verified and published\n")
