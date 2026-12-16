"""Exercise a two-ledger historical merge through the normal conversion and operator commands."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import sqlite3
import subprocess
import sys

from convert_receipts import convert
from load_sqlite_archive import load
from sqlite_copy_archive import publish
from sqlite_preflight import SCHEMA_DIR, SCHEMA_FILES, inspect_source


def pin(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def exercise(directory, product, first_converter, mapping_pin, sql, installer):
    packages = directory / "historical-sources"
    packages.mkdir(mode=0o700)
    first, second = "b" * 32, "e" * 32
    first_archive = packages / (first + ".tar")
    command = [*first_converter, mapping_pin, "--include-revocations", "--source-ledger"]
    command[5] = str(first_archive)
    assert subprocess.run([*command, second], capture_output=True).returncode != 0
    assert not first_archive.exists()
    subprocess.run([*command, first], check=True, capture_output=True)
    second_archive = packages / (second + ".tar")
    source = directory / "second.sqlite"
    with closing(sqlite3.connect(source)) as db:
        for filename in SCHEMA_FILES:
            db.executescript((SCHEMA_DIR / filename).read_text())
        db.execute("INSERT INTO meta VALUES ('ledger_id',?)", (second,))
        db.execute("UPDATE counters SET value=4 WHERE name='next_permit'")
        fp = "sha256:" + "f" * 64
        db.execute("INSERT INTO receipts VALUES ('tenant','second',?,NULL,'dispatched')", (fp,))
        db.execute("INSERT INTO receipt_permits VALUES ('tenant','second',4)")
        db.execute("""INSERT INTO receipt_events (tenant_id,idempotency_key,status,cause) VALUES
                   ('tenant','second','reserved','reserve'), ('tenant','second','dispatched','dispatch')""")
        db.commit()
    census = inspect_source(source)["source_rows_sha256"]
    captured = directory / "second-source.tar"
    digest = publish(source, captured, census)
    stage = load(captured, digest, census)["staged_inventory_sha256"]
    assignments = directory / "second.csv"

    def project(target):
        assignments.write_text("source_ledger,tenant,idempotency_key,fingerprint,project,source_permit,target_permit\n"
                               f"{second},tenant,second,{fp},project,4,{target}\n")
        assignments.chmod(0o600)
        convert(captured, digest, census, stage, assignments, pin(assignments), second_archive, source_ledger=second)

    plan = directory / "sources.json"

    def write_plan(globals_):
        plan.write_text(json.dumps({"contract": "writ-historical-source-set/1", "tenant": "tenant", "project": "project",
                                    "sources": [{"ledger": ledger, "projection_sha256": pin(path),
                                                 "global_revocations": events}
                                                for ledger, path, events in ((first, first_archive, globals_),
                                                                             (second, second_archive, []))]}))
        plan.chmod(0o600)

    def run(mode, success=True):
        result = subprocess.run([sys.executable, "-B", product / "install_history.py", mode, plan,
                                 "--expected-archive", pin(plan), "--source-directory", packages, "--tenant", "tenant",
                                 "--project", "project", "--epoch", "1"], env=installer, capture_output=True, text=True)
        assert (result.returncode == 0) == success, (mode, result.stderr)
        if success:
            return json.loads(result.stdout)
        assert not result.stdout

    project(44)
    write_plan([1])
    run("inspect", success=False)  # overlapping target permits
    second_archive.unlink()
    project(45)
    for allocation in ([], [1, 2], [1, 1]):
        write_plan(allocation)
        run("inspect", success=False)
    write_plan([1])
    preview = run("inspect")
    archive, source_pin, stage_pin, records = (preview[k] for k in ("archive", "source", "stage", "records_sha256"))
    # This disposable target previously ran the single-source fixture.
    sql("TRUNCATE writ_migration.historical_projection,writ_migration.history_install_plan")
    sql(f"""UPDATE writ_migration.writer_admission SET source_digest='{source_pin}',staged_digest='{stage_pin}',
        admitted_epoch=NULL,epoch=1 WHERE tenant='tenant' AND project='project'""")
    run("install", success=False)
    sql(f"""INSERT INTO writ_migration.history_install_plan
            SELECT tenant,project,'fixture_history',writ_migration.history_target_sha256(a),'{archive}','{records}'
            FROM writ_migration.writer_admission a""")
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(lambda _: run("install"), range(2))) == [preview, preview]
    stored = json.loads(sql("SELECT records FROM writ_migration.historical_projection"))
    assert {(r["source_ledger"], r["permit"]) for r in stored["staged_execution_receipt"]} == {
        (first, 44), (first, None), (second, 45)}
    assert {r["source_ledger"] for r in stored["staged_receipt_event"] if r["source_seq"] == 1} == {first, second}
    [revoked] = stored["staged_revocation"]
    assert (revoked["tenant"], revoked["project"], revoked["source_tenant"], revoked["source_project"],
            revoked["source_seq"], revoked["source_ledger"]) == ("tenant", "project", "*", "*", 1, first)
    sql("UPDATE writ_migration.writer_admission SET admitted_epoch=1,epoch=2")
    run("install", success=False)
    assert run("recover") == preview
    assert sql("SELECT to_regnamespace('writ_ledger') IS NULL AND to_regnamespace('writ_effect_sink') IS NULL") == "t"
    from test_reconcile_source_set import exercise as verify_accounting_set
    verify_accounting_set(directory, product, first_converter, mapping_pin, (captured,digest,census,stage), sql)
