"""Round-trip every converted source table through disposable PostgreSQL binary COPY."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import io
import os
from pathlib import Path
import json
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "storage-fixtures"))
from test_history_projection import exercise as verify_history_installation
from sqlite_copy_archive import publish
from sqlite_preflight import SCHEMA_DIR, SCHEMA_FILES, identifier, inspect_source


PRODUCT = Path(os.environ.get("WRIT_TEST_PG_SCHEMA_DIR", Path(__file__).resolve().parent))

def verify_accounting(directory, converter, mapping_hash, stage_hash):
    account = directory / "accounting.json"
    output = directory / "accounted.tar"
    command = [*converter, mapping_hash, "--target-accounting", str(account), "--expected-target-accounting"]
    command[5] = str(output)
    quota = {"tenant": "tenant", "quota_limit": 5, "prior_outstanding": 2, "expected_outstanding": 4}
    first = {"source_first": 1, "source_last": 4, "target_first": 41}
    last = {"source_first": 5, "source_last": 6, "target_first": 45}
    allocator = {"prior_next_permit": 41, "expected_next_permit": 47}
    doc = {"contract": "writ-migration-accounting-input/1", "stage_sha256": stage_hash,
           "assignment_sha256": mapping_hash, "prior_inventory_sha256": "c"*64,
           "quota": [quota], "permit_ranges": [last, first], "allocator": allocator}

    def run(changes, pin=None):
        account.write_bytes(json.dumps({**doc, **changes}).encode())
        account.chmod(0o600)
        return subprocess.run([*command, pin or hashlib.sha256(account.read_bytes()).hexdigest()],
                              capture_output=True, text=True)

    for changes in (
        {"quota": []}, {"quota": [quota, quota]}, {"quota": [{**quota, "quota_limit": 3}]},
        {"quota": [{**quota, "expected_outstanding": 3}]}, {"stage_sha256": "0"*64},
        {"assignment_sha256": "0"*64}, {"permit_ranges": [first]},
        {"permit_ranges": [first, {**last, "source_first": 4}]},
        {"permit_ranges": [first, {**last, "target_first": 44}]},
        {"permit_ranges": [{**first, "target_first": 43}, {**last, "target_first": 41}]},
        {"allocator": {**allocator, "prior_next_permit": 42}},
        {"allocator": {"prior_next_permit": 2**63-2, "expected_next_permit": 2**63-1}},
        {"allocator": {**allocator, "expected_next_permit": True}},
    ):
        assert run(changes).returncode and not output.exists(), changes
    assert run({}, pin="0"*64).returncode and not output.exists()
    completed = run({})
    assert completed.returncode == 0, completed.stderr
    assert run({}).stdout == completed.stdout
    with tarfile.open(output) as projected:
        manifest = json.load(projected.extractfile("manifest.json"))
        assert manifest["contract"] == "writ-migration-receipt-projection/2"
        assert manifest["prior_inventory_sha256"] == doc["prior_inventory_sha256"]
        assert manifest["accounting_input_sha256"] == hashlib.sha256(account.read_bytes()).hexdigest()
        assert len(manifest["streams"]) == 7
        for table, expected in (("staged_tenant_charge", ["tenant|5|2|2|2|4"]),
                                ("staged_permit_allocator", ["6|41|47"]),
                                ("staged_permit_range", ["1|4|41", "5|6|45"])):
            item = manifest["streams"][table]
            raw = projected.extractfile(table + ".copy").read()
            assert hashlib.sha256(raw).hexdigest() == item["sha256"]
            (directory / "export.copy").write_bytes(raw)
            columns = ", ".join(" ".join(field) for field in zip(item["columns"], item["types"], strict=True))
            query = (f"CREATE TEMP TABLE exported ({columns});\n"
                     "\\copy exported FROM 'export.copy' WITH (FORMAT binary)\nSELECT * FROM exported ORDER BY 1;")
            readback = subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1"], cwd=directory,
                                       input=query, capture_output=True, text=True, check=True)
            assert readback.stdout.splitlines() == expected
    print("Receipt quota and allocator conversion verified three PostgreSQL binary streams")

    verify_controlled_history(directory, [*command, hashlib.sha256(account.read_bytes()).hexdigest()])


def verify_controlled_history(directory, command):
    from controlled_history import capture

    effects = directory / "controlled.sqlite"
    Path(str(effects) + ".owner").touch(mode=0o600)
    output = directory / "controlled-projection.tar"
    command[5] = str(output)
    options = [*command, "--controlled-effects", str(effects), "--expected-controlled-effects"]

    with sqlite3.connect(effects) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript((SCHEMA_DIR / "effects.sql").read_text())
        db.execute("INSERT INTO meta VALUES ('ledger_id',?)", ("b"*32,))
        db.execute("INSERT INTO consumed_permits VALUES ('permit-4','tenant','dispatched',?,'applied')",
                   ("sha256:" + "a"*64,))
        db.execute("INSERT INTO effects(permit_id,tenant_id,idempotency_key,request_fingerprint) "
                   "SELECT permit_id,tenant_id,idempotency_key,request_fingerprint FROM consumed_permits")
        db.commit()
        _, count, pin = capture(effects)
        assert count == 1

        def convert(committed, success):
            result = subprocess.run([*options, committed], capture_output=True, text=True)
            assert (result.returncode == 0) == success, result.stderr
            return result.stdout.strip()

        convert("0"*64, False)
        assert not output.exists()
        expected = convert(pin, True)
        assert expected == convert(pin, True)
        with tarfile.open(output, "r:") as archive:
            manifest = json.load(archive.extractfile("manifest.json"))
            assert manifest["contract"] == "writ-migration-receipt-projection/4"
            assert manifest["controlled_source"] == {"ledger_id": "b"*32, "records": 1, "sha256": pin}
            stream = archive.extractfile("staged_controlled_effect.copy").read()
            schema = manifest["streams"]["staged_controlled_effect"]
        assert hashlib.sha256(stream).hexdigest() == schema["sha256"]
        (directory / "readback.copy").write_bytes(stream)
        columns = ",".join(" ".join(pair) for pair in zip(schema["columns"], schema["types"], strict=True))
        readback = (f"CREATE TEMP TABLE proof ({columns});\n"
                    "\\copy proof FROM 'readback.copy' WITH (FORMAT binary)\n"
                    "SELECT source_ledger,source_permit,target_permit,tenant,project,idempotency_key,"
                    "fingerprint,result,source_effect_seq FROM proof;")
        def read_effect():
            return subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1"], cwd=directory,
                                  input=readback, check=True, capture_output=True, text=True).stdout.strip()
        assert read_effect() == "b"*32 + "|4|44|tenant|project|dispatched|sha256:" + "a"*64 + "|applied|1"
        output.unlink()
        db.execute("UPDATE effects SET idempotency_key='different'")
        db.commit()
        convert(pin, False)
        assert not output.exists()
        db.execute("DELETE FROM effects")
        db.execute("UPDATE consumed_permits SET result='failed'")
        db.commit()
        _, _, failure = capture(effects)
        convert(pin, False)
        convert(failure, True)
        with tarfile.open(output, "r:") as archive:
            (directory / "readback.copy").write_bytes(archive.extractfile("staged_controlled_effect.copy").read())
        assert read_effect().endswith("|failed|")
        output.unlink()
        for changes in ["UPDATE meta SET value='" + "c"*32 + "' WHERE key='ledger_id'",
                        "UPDATE consumed_permits SET permit_id='permit-5'",
                        "UPDATE consumed_permits SET tenant_id='other'",
                        "UPDATE consumed_permits SET request_fingerprint='sha256:' || replace(printf('%064d',0),'0','c')"]:
            db.execute(changes)
            db.commit()
            _, _, wrong = capture(effects)
            convert(wrong, False)
            assert not output.exists()
            db.execute("UPDATE meta SET value=? WHERE key='ledger_id'", ("b"*32,))
            db.execute("UPDATE consumed_permits SET permit_id='permit-4',tenant_id='tenant',request_fingerprint=?",
                       ("sha256:"+"a"*64,))
            db.commit()

def verify_current_source_stage(directory, original):
    from load_sqlite_archive import load

    source = directory / "current.sqlite"
    with closing(sqlite3.connect(original)) as initial, closing(sqlite3.connect(source)) as current:
        initial.backup(current)
        current.executescript((SCHEMA_DIR / "schema_delegation.sql").read_text())
        current.execute("UPDATE meta SET value='writ-ledger-7' WHERE key='schema_version'")
        current.execute("INSERT INTO delegation_authorities VALUES "
                        "('tenant','project',?,'issuer','realm',1,'ingress/writer','ingress/agent',1,?)",
                        ("b"*32, "sha256:"+"c"*64))
        current.execute("INSERT INTO delegation_scopes VALUES ('tenant','project',1)")
        current.execute("INSERT INTO delegation_events VALUES ('tenant','project',1,'history-session',1,"
                        "'principal','agent',NULL,NULL)")
        current.commit()
    census = inspect_source(source, postgres=True)
    output = directory / "current.tar"
    pin = publish(source, output, census["source_rows_sha256"])
    receipt = load(output, pin, census["source_rows_sha256"], None)
    assert receipt["tables"] == 45 and census["source_revision"] == "writ-ledger-7"
    schema = receipt["schema"]
    readback = subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1","-c",f"""
        SELECT a.writer_key,a.ingress_key,s.through,e.session FROM "{schema}".delegation_authorities a
        JOIN "{schema}".delegation_scopes s USING (tenant,project)
        JOIN "{schema}".delegation_events e USING (tenant,project);"""],
        text=True, capture_output=True, check=True).stdout.strip()
    assert readback == "ingress/writer|ingress/agent|1|history-session"
    assert receipt == load(output, pin, census["source_rows_sha256"], receipt["staged_inventory_sha256"])



def main():
    with tempfile.TemporaryDirectory(prefix="writ-m10-copy-") as temporary:
        directory = Path(temporary)
        source = directory / "source.sqlite"
        with closing(sqlite3.connect(source)) as db:
            for sql in SCHEMA_FILES:
                db.executescript((SCHEMA_DIR / sql).read_text())
            db.execute("INSERT INTO meta VALUES ('ledger_id', ?)", ("b" * 32,))
            db.execute("INSERT INTO audit_refusals (code) VALUES ('拒否')")
            db.execute("INSERT INTO time_floor VALUES (1, -9223372036854775808, 3)")
            db.execute("""
                INSERT INTO registrations (registration_id, operation, issuer, subject, rp_id,
                    origin, ceremony_state, issued_at, expires_at, status)
                VALUES ('test', 'bootstrap', 'fixture', 'fixture', 'localhost',
                    'fixture', X'0001FF', 'now', 'later', 'issued')
            """)
            db.execute("""INSERT INTO receipts VALUES
                ('tenant', 'dispatched', ?, 'grant', 'dispatched'),
                ('tenant', 'legacy', ?, NULL, 'unknown_reconcile')""",
                       ("sha256:" + "a" * 64, "sha256:" + "b" * 64))
            db.execute("INSERT INTO grants VALUES ('grant', '{}', 123, 0, 3, 1)")
            db.execute("INSERT INTO grant_uses (label, tenant_id, idempotency_key) "
                       "VALUES ('grant','tenant','dispatched')")
            db.execute("INSERT INTO receipt_permits VALUES ('tenant','dispatched',4)")
            db.executemany("INSERT INTO receipt_events (tenant_id,idempotency_key,status,cause) VALUES ('tenant',?,?,?)", [
                ("dispatched", "reserved", "reserve"), ("dispatched", "dispatched", "dispatch"),
                ("legacy", "reserved", "reserve"), ("legacy", "dispatched", "dispatch"),
                ("legacy", "unknown_reconcile", "reconcile"),
            ])
            db.execute("INSERT INTO reconciliations (tenant_id,idempotency_key,outcome,evidence) "
                       "VALUES ('tenant','legacy','unknown_reconcile','none')")
            requests = {}
            for state in ("pending", "approved", "denied", "expired"):
                context = {"request_id": "id-" + state, "tenant_id": "tenant", "project_id": "project",
                           "context": "writ.approval-request-context.v1", "action": {}, "action_kind": "write",
                           "action_digest": "a", "agent": None, "capabilities": [], "canonical_resource_id": "r",
                           "required_approvers": 1, "requester": {"issuer": "i", "subject": "u"},
                           "delegation_chain": "unavailable", "request_fingerprint": "fingerprint",
                           "policy_bundle_sha": "policy", "created_at": "2026-12-01T00:00:00Z",
                           "expires_at": "2026-12-02T00:00:00Z"}
                text = json.dumps(context, separators=(",", ":"), sort_keys=True)
                fingerprint = "sha256:" + hashlib.sha256(text.encode()).hexdigest()
                request_id = context["request_id"]
                requests[request_id] = (text, state)
                db.execute("INSERT INTO approval_requests VALUES (?,?,?,?,?,?,?,?)",
                           (request_id,"tenant","project",text,fingerprint,context["created_at"],context["expires_at"],state))
                db.execute("""INSERT INTO approval_events (kind,target_id,tenant_id,project_id,at,
                           request_fingerprint,policy_bundle_sha,provenance_version)
                           VALUES ('request_created',?,'tenant','project',?,'fingerprint','policy','writ-provenance-2')""",
                           (request_id,context["created_at"]))
            db.executescript("""
                INSERT INTO subjects VALUES ('issuer','operator','human','2026-12-01T00:00:00Z',NULL),
                    ('issuer','gone','human','2026-12-01T00:00:00Z','2026-12-02T00:00:00Z');
                INSERT INTO credentials VALUES ('operator-id','issuer','operator',x'00','active','2026-12-01T00:00:00Z','issuer','admin');
                INSERT INTO ledger_sequence VALUES (1,'revocation','challenge-r');
                INSERT INTO challenges VALUES ('challenge-r','challenge-digest',x'00','issuer','operator','["operator-id"]',
                    'revoke','revoked','*','*','subject:6:issuer:gone','context-digest','none',0,
                    '2026-12-01T00:00:00Z','2026-12-03T00:00:00Z','r-idem','localhost','https://localhost',
                    'consumed',NULL,NULL);
                INSERT INTO revocations VALUES (1,'subject','subject:6:issuer:gone','issuer','operator',
                    '2026-12-02T00:00:00Z','offboard','challenge-r','not_applicable',1);
                INSERT INTO approval_events VALUES (5,'revoked','subject:6:issuer:gone','*','*','issuer','operator',
                    'operator-id','local','2026-12-02T00:00:00Z','challenge-r',NULL,NULL,'writ-provenance-2',1);
            """)
            db.execute("UPDATE counters SET value=6 WHERE name='next_permit'")
            db.commit()

        sql = ["BEGIN;"]
        streams = {}

        result = inspect_source(source, postgres=True)
        package = directory / "snapshot.tar"
        before = result["source_rows_sha256"]
        try:
            publish(source, package, "0" * 64)
        except ValueError:
            assert not package.exists()
        else:
            raise AssertionError("published a different source snapshot")
        package.write_bytes(b"conflicting prior archive")
        try:
            publish(source, package, before)
        except ValueError:
            assert package.read_bytes() == b"conflicting prior archive"
        else:
            raise AssertionError("accepted a conflicting prior archive")
        package.unlink()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(publish, source, package, before) for _ in range(2)]
            digest, retry_digest = (result.result() for result in results)
            assert digest == retry_digest
        inode = package.stat().st_ino
        assert publish(source, package, before) == digest and package.stat().st_ino == inode
        with package.open("rb") as published:
            assert hashlib.file_digest(published, "sha256").hexdigest() == digest

        loader = [sys.executable, "-B", str((PRODUCT / "load_sqlite_archive.py").resolve()),
                  str(package), "--expected-archive", digest, "--expected-source-rows", before]
        def psql(statement):
            return subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1","-c",statement],
                                  capture_output=True, text=True, check=True).stdout.strip()

        # Pin a synthetic archive with a wrong final table count. The loader
        # must roll back all previously staged tables and its binding.
        damaged = directory / "bad-count.tar"
        with tarfile.open(package) as original, tarfile.open(damaged, "w") as copy:
            for member in original.getmembers():
                with original.extractfile(member) as data:
                    if member.name == "manifest.json":
                        manifest = json.load(data)
                        last = sorted(manifest["table_counts"])[-1]
                        manifest["table_counts"][last] += 1
                        manifest["postgres_copy"]["tables"][last]["rows"] += 1
                        replacement = json.dumps(manifest).encode()
                        member.size = len(replacement)
                        copy.addfile(member, io.BytesIO(replacement))
                    else:
                        copy.addfile(member, data)
        damaged.chmod(0o600)
        count_stages = "SELECT count(*) FROM pg_namespace WHERE nspname LIKE 'writ_copy_%'"
        stage_count = psql(count_stages)
        with damaged.open("rb") as file:
            damaged_digest = hashlib.file_digest(file,"sha256").hexdigest()
        failed = subprocess.run([*loader[:3], str(damaged), "--expected-archive", damaged_digest,
                                 "--expected-source-rows", before], capture_output=True, text=True)
        assert failed.returncode != 0 and psql(count_stages) == stage_count
        with ThreadPoolExecutor(max_workers=2) as pool:
            runs = [pool.submit(subprocess.run, loader, capture_output=True, text=True, check=True) for _ in range(2)]
            stage, replay = (json.loads(run.result().stdout) for run in runs)
        assert stage == replay and stage["tables"] == 42 and stage["source_rows_sha256"] == before
        assert stage["archive_sha256"] == digest
        pinned = [*loader, "--expected-stage", stage["staged_inventory_sha256"]]
        assert json.loads(subprocess.run(pinned,capture_output=True, text=True,check=True).stdout) == stage
        assignments = directory / "assignments.csv"
        assignments.write_text(
            "source_ledger,tenant,idempotency_key,fingerprint,project,source_permit,target_permit\n"
            + "b" * 32 + ",tenant,legacy,sha256:" + "b" * 64 + ",project,,\n"
            + "b" * 32 + ",tenant,dispatched,sha256:" + "a" * 64 + ",project,4,44\n"
        )
        assignments.chmod(0o600)
        converted = directory / "converted.tar"
        mapping_hash = hashlib.sha256(assignments.read_bytes()).hexdigest()
        converter = [sys.executable, "-B", str((PRODUCT / "convert_receipts.py")),
                     str(package), str(assignments), str(converted), "--expected-archive", digest,
                     "--expected-source-rows", before, "--expected-stage", stage["staged_inventory_sha256"],
                     "--expected-assignments"]
        def convert(expected, destination=converted):
            command = converter.copy()
            command[5] = str(destination)
            return subprocess.run([*command, expected], capture_output=True, text=True)
        assert convert("0" * 64).returncode != 0 and not converted.exists()
        first = convert(mapping_hash)
        if first.returncode:
            raise AssertionError(first.stderr)
        assert first.stdout.strip() == hashlib.sha256(converted.read_bytes()).hexdigest()
        assert convert(mapping_hash).stdout == first.stdout
        with tarfile.open(converted) as projected:
            manifest = json.load(projected.extractfile("manifest.json"))
            assert manifest["staged_inventory_sha256"] == stage["staged_inventory_sha256"]
            assert manifest["assignment_sha256"] == mapping_hash and len(manifest["streams"]) == 4
            for table, item in manifest["streams"].items():
                with projected.extractfile(table + ".copy") as stream:
                    assert hashlib.file_digest(stream, "sha256").hexdigest() == item["sha256"]
        approval_file = directory / "approvals.tar"
        approval_command = [*converter, mapping_hash, "--include-approvals"]
        approval_command[5] = str(approval_file)
        def run_approval_export():
            return subprocess.run(approval_command, capture_output=True, text=True, check=True).stdout
        assert run_approval_export() == run_approval_export()
        with tarfile.open(approval_file) as package_file:
            manifest = json.load(package_file.extractfile("manifest.json"))
            assert manifest["contract"] == "writ-migration-receipt-projection/3"
            assert len(manifest["streams"]) == 6 and manifest["staged_inventory_sha256"] == stage["staged_inventory_sha256"]
            rows = []
            for name in ("staged_approval_request", "staged_request_creation"):
                file = package_file.extractfile(name + ".copy").read()
                schema = manifest["streams"][name]
                assert hashlib.sha256(file).hexdigest() == schema["sha256"]
                (directory / "readback.copy").write_bytes(file)
                columns = ", ".join(" ".join(pair) for pair in zip(schema["columns"],schema["types"],strict=True))
                query = (f"CREATE TEMP TABLE readback ({columns});\n"
                         "\\copy readback FROM 'readback.copy' WITH (FORMAT binary)\n"
                         "SELECT row_to_json(readback) FROM readback ORDER BY request_id;")
                result_rows = subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1"],cwd=directory,
                                             input=query,capture_output=True,text=True,check=True)
                rows.append([json.loads(line) for line in result_rows.stdout.splitlines()])
            assert {r["request_id"]: (r["context"],r["status"]) for r in rows[0]} == requests
            assert [(r["request_id"],r["tenant"],r["project"],r["effective"]) for r in rows[1]] == [
                (r["request_id"],r["tenant"],r["project"],r["created_at"]) for r in rows[0]]
            assert sorted(r["source_seq"] for r in rows[1]) == [1,2,3,4]
        revoked_file = directory / "revoked.tar"
        revocations = [*converter, mapping_hash, "--include-revocations"]
        revocations[5] = str(revoked_file)
        for _ in range(2):
            subprocess.run(revocations, capture_output=True, text=True, check=True)
        with tarfile.open(revoked_file) as package_file:
            manifest = json.load(package_file.extractfile("manifest.json"))
            assert manifest["contract"] == "writ-migration-receipt-projection/5"
            assert b"subject:6:issuer:gone" in package_file.extractfile("staged_revocation.copy").read()
        verify_history_installation(PRODUCT, converted, approval_file, revoked_file, directory, converter, mapping_hash)
        verify_accounting(directory, converter, mapping_hash, stage["staged_inventory_sha256"])
        verify_current_source_stage(directory, source)
        original_csv = assignments.read_bytes()
        for changed in (
            original_csv.replace(b"project,4,44", b"project,99,44"),
            original_csv.replace(b"project,,", b'project,"",'),
            original_csv.replace(b"source_ledger,tenant,", b"tenant,source_ledger,", 1),
            original_csv + b"\\.\nignored,extra,assignment,after,end,7,8\n",
            original_csv + b'"unterminated',
        ):
            assignments.write_bytes(changed)
            rejected = directory / "rejected.tar"
            assert convert(hashlib.sha256(changed).hexdigest(), rejected).returncode != 0
            assert not rejected.exists()
        assert first.stdout.strip() == hashlib.sha256(converted.read_bytes()).hexdigest()

        # A backslash-dot physical line inside a CSV field is project text.
        # Confirm actual wire values by importing the exported binary stream.
        multiline = original_csv.replace(b"project,,", b'"first\n\\.\nlast",,')
        assignments.write_bytes(multiline)
        alternate = directory / "quoted-project.tar"
        alternate_digest = hashlib.sha256(multiline).hexdigest()
        assert convert(alternate_digest, alternate).returncode == 0
        assert convert(alternate_digest, converted).returncode != 0
        assert first.stdout.strip() == hashlib.sha256(converted.read_bytes()).hexdigest()
        with tarfile.open(alternate) as projected:
            with projected.extractfile("staged_execution_receipt.copy") as src, (directory / "receipts.bin").open("xb") as out:
                shutil.copyfileobj(src, out)
        observed = subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1"], cwd=directory, input=r"""
            CREATE TEMP TABLE returned (
                tenant text, project text, idempotency_key text, fingerprint text, grant_label text,
                status text, permit bigint, outstanding_charge boolean);
            \copy returned FROM 'receipts.bin' WITH (FORMAT binary)
            SELECT idempotency_key,encode(convert_to(project,'UTF8'),'hex'),permit,outstanding_charge
            FROM returned ORDER BY idempotency_key;
        """, capture_output=True, check=True, text=True)
        assert observed.stdout.splitlines() == [
            "dispatched|" + b"project".hex() + "|44|t",
            "legacy|" + b"first\n\\.\nlast".hex() + "||t",
        ]
        name = identifier(stage["schema"])
        assert psql(f"SELECT code FROM {name}.audit_refusals") == "拒否"
        psql(f"UPDATE {name}.audit_refusals SET code='changed'")
        assert subprocess.run(pinned, capture_output=True).returncode != 0
        assert psql(f"SELECT code FROM {name}.audit_refusals") == "changed"
        psql(f"UPDATE {name}.audit_refusals SET code='拒否'")
        psql(f"GRANT SELECT ON {name}.registrations TO PUBLIC")
        try:
            assert subprocess.run(pinned,capture_output=True).returncode != 0
        finally:
            psql(f"REVOKE SELECT ON {name}.registrations FROM PUBLIC")
        assert json.loads(subprocess.run(pinned,capture_output=True, text=True,check=True).stdout) == stage
        assert subprocess.run([*loader,"--expected-stage","0"*64],capture_output=True).returncode != 0

        def load_table(archive, table, names, kinds):
            ordinal = len(streams)
            streams[table] = ordinal
            name = identifier(table)
            fields = ",".join(identifier(col) for col in names)
            definitions = ",".join(f"{identifier(col)} {kind}" for col, kind in zip(names, kinds, strict=True))
            sql.extend([
                f"CREATE TEMP TABLE {name} (copy_order bigint GENERATED ALWAYS AS IDENTITY, {definitions});",
                f"\\copy {name} ({fields}) FROM '{ordinal}.input' WITH (FORMAT binary)",
                f"\\copy (SELECT {fields} FROM {name} ORDER BY copy_order) TO '{ordinal}.output' WITH (FORMAT binary)",
            ])
            with archive.extractfile(f"tables/{table}.copy") as data, (directory / f"{ordinal}.input").open("xb") as target:
                shutil.copyfileobj(data, target)

        with tarfile.open(package, "r:") as archive:
            with archive.extractfile("manifest.json") as manifest:
                assert json.load(manifest) == json.loads(json.dumps(result))
            for table, projection in result["postgres_copy"]["tables"].items():
                names, kinds = zip(*projection["columns"], strict=True)
                load_table(archive, table, names, kinds)
        sql.extend([
            """CREATE TEMP TABLE receipt_assignment (
                source_ledger text, tenant text, idempotency_key text, fingerprint text,
                project text, source_permit bigint, target_permit bigint) ON COMMIT DROP;""",
            """INSERT INTO receipt_assignment VALUES
                (repeat('b',32),'tenant','dispatched','sha256:'||repeat('a',64),'project',4,44),
                (repeat('b',32),'tenant','legacy','sha256:'||repeat('b',64),'project',NULL,NULL);""",
        ])
        approval_sql = (PRODUCT / "stage_approval_requests.sql").read_text()
        for change, error in (
            ("DELETE FROM approval_events WHERE seq=1", "creation binding differ"),
            ("UPDATE approval_events SET project_id='other' WHERE seq=1", "creation binding differ"),
            ("UPDATE approval_events SET actor_subject='wrong' WHERE seq=1", "unexpected authority"),
            ("UPDATE approval_requests SET context_fingerprint='wrong' WHERE status='approved'", "creation binding differ"),
            ("UPDATE approval_events SET target_id='unknown' WHERE seq=1", "foreign key constraint"),
            ("UPDATE approval_events SET request_fingerprint='stale' WHERE seq=2", "creation binding differ"),
        ):
            failure = subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1"],cwd=directory,
                                     input="\n".join([*sql,change+";",approval_sql]),capture_output=True,text=True)
            if failure.returncode == 0 or error not in failure.stderr:
                raise AssertionError(f"expected {error} for approval source mismatch: {change}")
        revocation_sql = (PRODUCT / "stage_revocations.sql").read_text()
        for change in (
            "UPDATE subjects SET revoked_at=NULL WHERE subject='gone'",
            "UPDATE challenges SET status='issued' WHERE challenge_id='challenge-r'",
            "UPDATE approval_events SET actor_subject='other' WHERE seq=5",
            "UPDATE ledger_sequence SET reference='other' WHERE seq=1",
            "DELETE FROM revocations",
        ):
            failure = subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1"], cwd=directory,
                                     input="\n".join([*sql,change+";",revocation_sql]),capture_output=True,text=True)
            assert failure.returncode and "source revocation provenance differs" in failure.stderr, failure.stderr
        projection = (PRODUCT / "stage_execution_receipts.sql").read_text()
        # Each negative runs on the same verified input, in a fresh transaction.
        for mutation, error in [
            ("DELETE FROM receipt_events", "receipt_event_seq"),
            ("UPDATE reconciliations SET permit_number=9", "not-null constraint"),
            ("UPDATE reconciliations SET evidence='adapter_record'", "check constraint"),
            ("UPDATE receipts SET status='observed_success' WHERE idempotency_key='legacy'",
             "inconsistent source reconciliation history"),
            ("UPDATE grants SET uses=2", "source grant consumption mismatch"),
            ("DELETE FROM grants", "source grant consumption mismatch"),
            ("DELETE FROM grant_uses", "source grant consumption mismatch"),
            ("UPDATE grant_uses SET idempotency_key='legacy'", "source grant consumption mismatch"),
            ("UPDATE grant_uses SET label='unknown'", "source grant consumption mismatch"),
            ("DELETE FROM receipt_assignment WHERE idempotency_key='legacy'", "assignment mismatch"),
            ("UPDATE receipt_assignment SET idempotency_key='extra' WHERE idempotency_key='legacy'", "assignment mismatch"),
            ("UPDATE receipt_assignment SET fingerprint='other'", "assignment mismatch"),
            ("UPDATE receipt_assignment SET project=''", "assignment mismatch"),
            ("UPDATE receipt_assignment SET source_ledger=repeat('f',32)", "assignment mismatch"),
            ("UPDATE receipt_assignment SET source_permit=5 WHERE source_permit=4", "assignment mismatch"),
            ("UPDATE receipt_assignment SET target_permit=1 WHERE target_permit IS NULL", "assignment mismatch"),
            ("INSERT INTO receipt_assignment SELECT source_ledger, tenant, idempotency_key, fingerprint, "
             "'different-project', source_permit, target_permit FROM receipt_assignment", "duplicate key"),
            ("INSERT INTO receipt_permits (tenant_id, idempotency_key, permit_number) "
             "VALUES ('tenant','orphan',5)", "orphan source receipt permit"),
        ]:
            failed = subprocess.run(["psql", "-XqAt", "-v", "ON_ERROR_STOP=1"], cwd=directory,
                                    input="\n".join([*sql, mutation + ";", projection]), capture_output=True, text=True)
            if failed.returncode == 0 or error not in failed.stderr:
                raise AssertionError(f"invalid staged receipt projection did not fail with {error}")
        # A later adapter observation resolves an earlier unknown outcome.
        # Preserve both source orderings and remap the historic permit.
        resolved_history = """
            UPDATE receipts SET status='observed_success' WHERE idempotency_key='dispatched';
            INSERT INTO receipt_events (seq, tenant_id, idempotency_key, status, cause)
            VALUES (9,'tenant','dispatched','unknown_reconcile','reconcile'),
                   (11,'tenant','dispatched','observed_success','reconcile');
            INSERT INTO reconciliations (seq, tenant_id, idempotency_key, permit_number, outcome, evidence)
            VALUES (7,'tenant','dispatched',4,'unknown_reconcile','none'),
                   (8,'tenant','dispatched',4,'observed_success','adapter_record');
        """
        redispatched = subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1"], cwd=directory,
                                     input="\n".join([*sql, resolved_history,
                                         "INSERT INTO receipt_events (seq,tenant_id,idempotency_key,status,cause) "
                                         "VALUES (12,'tenant','dispatched','dispatched','dispatch');",
                                         projection, "ROLLBACK;"]), capture_output=True, text=True)
        assert redispatched.returncode != 0 and "history" in redispatched.stderr
        mapped = subprocess.run(["psql", "-XqAtw", "-v", "ON_ERROR_STOP=1"], cwd=directory,
                                input="\n".join([*sql, resolved_history, projection,
                                    "SELECT source_seq,receipt_event_seq,status,source_permit,target_permit "
                                    "FROM staged_reconciliation WHERE idempotency_key='dispatched' ORDER BY source_seq;",
                                    "ROLLBACK;"]), capture_output=True, text=True, check=True)
        assert mapped.stdout.splitlines() == ["7|9|unknown_reconcile|4|44", "8|11|observed_success|4|44"]
        # The earlier unknown may predate persisted reconciliation detail.
        # Retain its actual source event, and bind only the observed outcome
        # to adapter evidence and the original dispatch permit.
        historical = subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1"], cwd=directory,
                                    input="\n".join([*sql, resolved_history,
                                        "DELETE FROM reconciliations WHERE seq=7;", projection,
                                        "SELECT source_seq,status,cause FROM staged_receipt_event "
                                        "WHERE idempotency_key='dispatched' ORDER BY source_seq;",
                                        "SELECT source_seq,receipt_event_seq,target_permit FROM staged_reconciliation "
                                        "WHERE idempotency_key='dispatched';","ROLLBACK;"]),
                                    capture_output=True, text=True, check=True)
        assert historical.stdout.splitlines() == ["1|reserved|reserve","2|dispatched|dispatch",
                                                  "9|unknown_reconcile|reconcile","11|observed_success|reconcile","8|11|44"]
        sql.append(projection)
        sql.append("SELECT source_seq, receipt_event_seq, project, status, evidence, target_permit "
                   "FROM staged_reconciliation;")
        sql.append("SELECT source_seq, label, project, idempotency_key FROM staged_grant_use;")
        sql.append("""SELECT project, idempotency_key, permit, grant_label, outstanding_charge
                      FROM staged_execution_receipt ORDER BY idempotency_key;""")
        sql.extend([
            "SELECT code FROM audit_refusals;",
            "SELECT floor_s FROM time_floor;",
            "SELECT encode(ceremony_state, 'hex'), public_material IS NULL FROM registrations;",
            "ROLLBACK;",
        ])
        run = subprocess.run(["psql", "-XqAt", "-v", "ON_ERROR_STOP=1"], cwd=directory,
                             input="\n".join(sql) + "\n", capture_output=True, text=True, check=True)
        if run.stdout.splitlines() != ["1|5|project|unknown_reconcile|none|", "1|grant|project|dispatched", "project|dispatched|44|grant|t", "project|legacy|||t",
                                      "拒否", "-9223372036854775808", "0001ff|t"]:
            raise AssertionError("PostgreSQL did not retain the source field values")
        for table, ordinal in streams.items():
            expected = result["postgres_copy"]["tables"][table]
            with (directory / f"{ordinal}.output").open("rb") as exported:
                if hashlib.file_digest(exported, "sha256").hexdigest() != expected["sha256"]:
                    raise AssertionError(f"PostgreSQL readback differs for {table}")
        print(f"PostgreSQL binary COPY round trip verified {len(streams)} source tables")


if __name__ == "__main__":
    main()
