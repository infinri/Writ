"""Exercise the encrypted local cohort against the real management suite's scoped product stores."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

root, program = map(Path, sys.argv[1:])
repo = Path(__file__).resolve().parents[3]
installed = Path(os.environ.get("WRIT_TEST_NATIVE_DELIVERY", repo))
if "WRIT_TEST_NATIVE_DELIVERY" in os.environ:
    program = installed / "bin/writ-manage-local"
sys.path[:0] = [str(repo / "m12/migration-fixtures"), str(installed / "m8")]
from test_recover_local_stores import ControlledRecovery
from durable_recall import SQLiteRecall
from management_recovery import checkpoint_db
from recall_fixture import Scope

case = ControlledRecovery()
case.test_scope = ("tenant", "project")
case.setUp()
try:
    work = case.root
    case.program = installed / "m12/migration-fixtures/recover_local_stores.py"
    stores = {**case.files, "management": root / "management.db", "identity":root / "identity.db",
              "knowledge_policy":root / "policy.db", "publication_registry":work / "registry.db"}
    registry = stores["publication_registry"]
    with closing(sqlite3.connect(registry)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        for sql in ("store", "management"):
            db.executescript((installed / f"m6/publication/src/{sql}.sql").read_text())
        db.execute("INSERT INTO registry_head VALUES (1,'writ-policy-registry/1','tenant','project',0,NULL,0,NULL)")
        db.commit()
    Path(str(registry)+".owner").touch(mode=0o600)
    recall = work / "recall.db"
    source = SQLiteRecall.create(recall, Scope(*case.test_scope), "review")
    cp = source.restore_checkpoint()
    key, flags = case.profile(1)
    doc = json.loads(flags[1].read_bytes())
    with closing(sqlite3.connect(stores["knowledge_policy"])) as db:
        policy = db.execute("SELECT policy_digest,checkpoint_revision,checkpoint_digest,generation FROM knowledge_publications "
                            "WHERE tenant=? AND project=?", case.test_scope).fetchone()
    signatures = {}
    for name in ("management", "identity", "knowledge_policy", "publication_registry"):
        with closing(sqlite3.connect(stores[name])) as db:
            signatures[name] = checkpoint_db(db)
    command = [sys.executable, "-E", "-s", "-S", "-B", installed / "m12/migration-fixtures/management_recovery.py",
               stores["management"]]
    assert subprocess.check_output(command, cwd=work).decode().strip() == signatures["management"]
    with program.open("rb") as binary:
        verifier = hashlib.file_digest(binary, "sha256").hexdigest()
    record = dict(zip(("policy_digest","checkpoint_revision","checkpoint_digest","generation"),policy))
    doc.update(contract="writ-controlled-local-recovery/3", control={**record,"stores":signatures,"verifier_sha256":verifier},
               recall=dict(tenant="tenant",project="project",store_id="review",revision=cp.binding.revision,
                           state_sha256=cp.state_sha256,operations_sha256=cp.operations_sha256))
    flags[1].write_text(json.dumps(doc))
    flags[3] = hashlib.sha256(flags[1].read_bytes()).hexdigest()
    sealed, stage = work / "sealed.cms", work / "restored"
    args = [arg for name, path in stores.items() for arg in ("--"+name.replace("_","-"), path)]
    capture = ["capture", *args, "--catalog", root, "--recall", recall, "--control-verifier", program,
               "--destination", sealed, *flags]
    with closing(sqlite3.connect(stores["knowledge_policy"])) as busy:
        busy.execute("BEGIN IMMEDIATE")
        case.command(*capture, ok=False)
    started = time.monotonic_ns()
    archive = case.command(*capture)
    # The caller still owns the management fixture. Retain it; the restore runs
    # solely from the independent commitment, separate key and encrypted image.
    restored = time.monotonic_ns()
    cmd = ["restore", "--archive", sealed, "--archive-sha256", archive["archive_sha256"], "--destination", stage,
           "--key", key, "--control-verifier", program, *flags]
    stage_result = case.command(*cmd)
    assert stage_result["identity_sha256"] == signatures["identity"]
    assert (stage_result["tenant"], stage_result["project"]) == case.test_scope
    stage_report = work / "stage-report.json"
    stage_report.write_bytes(json.dumps(stage_result).encode())
    stage_pin = hashlib.sha256(stage_report.read_bytes()).hexdigest()
    auditor_db = work / "auditor.db"
    with closing(sqlite3.connect(stage / "identity")) as db, closing(sqlite3.connect(auditor_db)) as live:
        db.backup(live)
        through = db.execute("SELECT max(seq) FROM credential_audit WHERE tenant=? AND project=? "
                             "AND change IN ('grant.added','grant.removed')", case.test_scope).fetchone()[0]
        live.execute("INSERT INTO scoped_grants VALUES('user','tenant','project','security-auditor')")
        live.commit()
        assert db.execute("SELECT subject,role FROM scoped_grants WHERE tenant='tenant' AND project='project'").fetchone() == ("user","viewer")
    assert (stage / "catalog.checkpoint").read_bytes() == (root / "catalog.checkpoint").read_bytes()
    elapsed = time.monotonic_ns()
    case.command(*cmd)
    history = work / "grant-history.jsonl"
    access = [sys.executable, "-I", installed / "m9/access_review.py"]
    shared = [history, "--tenant", "tenant", "--project", "project", "--management-db", stores["management"],
              "--manage", program, "--credential", root / "credential"]
    environment = os.environ | {"WRIT_MANAGEMENT_IDENTITY_DB": str(auditor_db)}
    pin = subprocess.check_output([*access, "export", *shared, "--through", str(through)], env=environment).decode().strip()
    check = [*access, "verify-restored", *shared, "--identity-db", stage/"identity", "--sha256", pin,
             "--stage-receipt", stage_report, stage_pin]
    drill_result = json.loads(subprocess.check_output(check, env=environment))
    assert drill_result["contract"] == "writ-verified-local-recovery-drill/1"
    assert drill_result["archive_sha256"] == archive["archive_sha256"] and drill_result["through"] == through
    # The audit history can still agree when another table in the inert identity store differs.
    with closing(sqlite3.connect(stage/"identity")) as different:
        different.execute("INSERT INTO principals VALUES ('unrelated','management',1)")
        different.commit()
    mismatch = subprocess.run(check, env=environment, capture_output=True)
    assert mismatch.returncode and not mismatch.stdout
    # Re-pin a malformed publication whose SQL constraints and recorded head still agree.
    # The registry's own recovery decoder must reject it before any archive is published.
    with closing(sqlite3.connect(registry)) as db:
        db.execute("INSERT INTO publications VALUES (1,'{}',?)", ("sha256:" + "0" * 64,))
        db.commit()
        invalid = json.loads(json.dumps(doc))
        invalid["control"]["stores"]["publication_registry"] = checkpoint_db(db)
        invalid_profile = work / "invalid-registry.json"
        invalid_profile.write_text(json.dumps(invalid))
        invalid_profile.chmod(0o600)
        wrong = capture.copy()
        wrong[wrong.index("--profile")+1] = invalid_profile
        wrong[wrong.index("--profile-sha256")+1] = hashlib.sha256(invalid_profile.read_bytes()).hexdigest()
        wrong[wrong.index("--destination")+1] = work / "registry.cms"
        case.command(*wrong, ok=False)
        assert not (work / "registry.cms").exists()
        db.execute("DELETE FROM publications WHERE version=1")
        db.commit()
    # Publish a wrong active generation with a newly retained state/profile hash.
    # Even consistent SQLite pins cannot substitute for the actual scope-selected M7 index.
    with closing(sqlite3.connect(stores["knowledge_policy"])) as db:
        db.execute("UPDATE knowledge_publications SET generation=generation+1")
        db.commit()
        doc["control"]["stores"]["knowledge_policy"] = checkpoint_db(db)
    doc["control"]["generation"] += 1
    try:
        flags[1].write_text(json.dumps(doc)); changed = hashlib.sha256(flags[1].read_bytes()).hexdigest()
        wrong = capture.copy()
        wrong[wrong.index("--profile-sha256")+1] = changed
        wrong[wrong.index("--destination")+1] = work / "wrong.cms"
        case.command(*wrong, ok=False)
    finally:
        with closing(sqlite3.connect(stores["knowledge_policy"])) as db:
            db.execute("UPDATE knowledge_publications SET generation=generation-1"); db.commit()
    print(json.dumps({"capture_ms": round((restored-started)/1e6,2),
                      "verified_stage_ms": round((elapsed-restored)/1e6,2), "bytes":sealed.stat().st_size}))
finally:
    case.doCleanups()
