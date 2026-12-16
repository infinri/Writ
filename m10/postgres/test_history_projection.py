"""Verify the package operator on the real SQLite conversion fixture's archives."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import subprocess
import sys


def exercise(product, receipts, approvals, global_revocations, directory, converter, mapping_pin):
    # The disposable source converter keeps its own database. Create a distinct
    # governed database to catch accidental dependence on source staging tables.
    subprocess.run(["createdb", "fixture_history_target"], check=True)
    owner = {**os.environ, "PGDATABASE": "fixture_history_target"}
    installer = {**owner, "PGUSER": "fixture_history"}

    def sql(statement, env=owner, *, success=True):
        run = subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1","-c",statement],
                             env=env, capture_output=True, text=True)
        assert (run.returncode == 0) == success, run.stderr
        return run.stdout.strip()

    def operator(mode, file=approvals, env=installer, *, success=True, project="project", epoch=1, pin=None):
        with file.open("rb") as stream:
            archive = hashlib.file_digest(stream,"sha256").hexdigest()
        run = subprocess.run([sys.executable,"-B",str(product/"install_history.py"),mode,str(file),
                              "--expected-archive",pin or archive,"--tenant","tenant","--project",project,
                              "--epoch",str(epoch)], env=env, capture_output=True, text=True)
        assert (run.returncode == 0) == success, (mode, file, run.stderr)
        if success:
            return json.loads(run.stdout)
        assert not run.stdout

    signature = "writ_migration.install_historical_projection(text,text,text,text,bigint,text,jsonb)"
    try:
        subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1","-f",product/"writer_admission.sql",
                        "-f",product/"history_projection.sql"], env=owner, check=True)
        sql("CREATE ROLE fixture_history LOGIN")
        sql("GRANT USAGE ON SCHEMA writ_migration TO fixture_history")
        sql("GRANT EXECUTE ON FUNCTION " + signature + "," + signature.replace("install_", "recover_") + " TO fixture_history")
        preview = operator("inspect")
        operator("inspect", receipts)
        operator("inspect", global_revocations, success=False)
        operator("inspect", project="other", success=False)
        operator("install", pin="0"*64, success=False)
        operator("install", success=False)
        src, stage, archive, pin = (preview[k] for k in ("source","stage","archive","records_sha256"))
        sql(f"INSERT INTO writ_migration.writer_admission VALUES ('tenant','project','{src}','{stage}',1,NULL)")
        sql(f"""INSERT INTO writ_migration.history_install_plan
            SELECT tenant,project,'fixture_history',writ_migration.history_target_sha256(a),'{archive}','{pin}'
            FROM writ_migration.writer_admission a""")
        operator("install", env=owner, success=False)
        operator("install", epoch=2, success=False)
        operator("install", receipts, success=False)
        sql("UPDATE writ_migration.history_install_plan SET target_sha256=repeat('0',64)")
        operator("install", success=False)
        assert sql("SELECT count(*) FROM writ_migration.historical_projection") == "0"
        sql("UPDATE writ_migration.history_install_plan p SET target_sha256=writ_migration.history_target_sha256(a)"
            " FROM writ_migration.writer_admission a WHERE (a.tenant,a.project)=(p.tenant,p.project)")
        sql("UPDATE writ_migration.history_install_plan SET records_sha256=repeat('0',64)")
        operator("install", success=False)
        assert sql("SELECT count(*) FROM writ_migration.historical_projection") == "0"
        sql(f"UPDATE writ_migration.history_install_plan SET records_sha256='{pin}'")
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(lambda _: operator("install"), range(2))) == [preview, preview]
        assert operator("install") == preview
        stored = json.loads(sql("SELECT records FROM writ_migration.historical_projection"))
        assert len(stored["staged_execution_receipt"]) == 2 and len(stored["staged_grant_use"]) == 1
        assert [r["status"] for r in stored["staged_approval_request"]] == ["approved","denied","expired","pending"]
        assert sql("SELECT admitted_epoch IS NULL FROM writ_migration.writer_admission") == "t"
        assert sql("SELECT to_regnamespace('writ_ledger') IS NULL AND to_regnamespace('writ_effect_sink') IS NULL") == "t"
        sql("SELECT records FROM writ_migration.historical_projection", installer, success=False)
        sql("DELETE FROM writ_migration.history_install_plan", installer, success=False)
        sql("UPDATE writ_migration.writer_admission SET admitted_epoch=epoch,epoch=epoch+1")
        assert operator("recover") == preview
        operator("recover", epoch=2, success=False)
        operator("recover", env=owner, success=False)
        operator("install", success=False)
        sql("UPDATE writ_migration.writer_admission SET admitted_epoch=NULL,epoch=1")
        sql("UPDATE writ_migration.historical_projection SET records='{}'")
        operator("install", success=False)
        operator("recover", success=False)
        assert sql("SELECT records FROM writ_migration.historical_projection") == "{}"
        from test_history_set import exercise as verify_set
        verify_set(directory, product, converter, mapping_pin, sql, installer)
    finally:
        subprocess.run(["dropdb","fixture_history_target"], check=True)
        subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1","-c","DROP ROLE IF EXISTS fixture_history"],check=True)
