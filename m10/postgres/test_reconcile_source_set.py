"""Verify reviewed per-source allocations against an independent PostgreSQL target."""
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile

from controlled_history import capture
from convert_receipts import convert
from sqlite_preflight import SCHEMA_DIR


def pin(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def exercise(directory, product, first_converter, first_mapping, second_source, sql):
    subprocess.run(["createdb","fixture_accounting_sink"],check=True)
    try:
        verify(directory,product,first_converter,first_mapping,second_source,sql)
    finally:
        subprocess.run(["dropdb","fixture_accounting_sink"],check=True)


def verify(directory, product, first_converter, first_mapping, second_source, sql):
    target = dict(os.environ, PGDATABASE="fixture_history_target", PGUSER="fixture_owner")
    audit = {**target, "PGUSER": "fixture_history"}
    sink = {**audit, "PGDATABASE":"fixture_accounting_sink"}
    sink_owner = {**sink, "PGUSER":"fixture_owner"}
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"m12/migration-fixtures"))
    from assemble_postgres_schema import COORDINATOR
    for name in COORDINATOR:
        if name not in ("writer_admission", "history_projection"):
            subprocess.run(["psql","-Xqw","-v","ON_ERROR_STOP=1","-f",product/(name+".sql")],
                           env=target,check=True,capture_output=True)
    subprocess.run(["psql","-Xqw","-v","ON_ERROR_STOP=1","-f",product/"effect_sink.sql"],
                   env=sink_owner,check=True,capture_output=True)
    sql("""UPDATE writ_migration.writer_admission SET admitted_epoch=NULL;
        UPDATE writ_ledger.permit_allocator SET next_permit=41;
        INSERT INTO writ_ledger.tenant_quota VALUES('tenant',5,0);
        INSERT INTO writ_ledger.scope_role VALUES('tenant','project','fixture_history');
        INSERT INTO writ_ledger.takeover_sink VALUES('tenant','project','controlled','fixture_history');
        GRANT USAGE ON SCHEMA writ_ledger TO fixture_history;
        GRANT SELECT ON writ_migration.writer_admission,writ_ledger.permit_allocator,writ_ledger.takeover_sink,
            writ_ledger.execution_receipt,writ_ledger.tenant_quota,writ_ledger.m4_grant_use,writ_ledger.promotion_receipt TO fixture_history;
        GRANT EXECUTE ON FUNCTION pg_control_system() TO fixture_history""")
    scope = sql("SELECT source_digest||' '||staged_digest||' '||epoch FROM writ_migration.writer_admission"
                " WHERE tenant='tenant' AND project='project'").split()
    def sink_sql(query):
        result = subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1","-v","src="+scope[0],"-v","stage="+scope[1],
            "-v","epoch="+scope[2]], input=query, env=sink_owner,check=False,capture_output=True,text=True)
        assert result.returncode==0,result.stderr
    sink_sql("""INSERT INTO writ_effect_sink.epoch_adapter VALUES('tenant','project',:'epoch','fixture_history');
        INSERT INTO writ_effect_sink.scope VALUES('tenant','project','controlled',:'src',:'stage',:'epoch',false,
            'fixture_history','fixture_owner','pg_read_all_stats');
        GRANT USAGE ON SCHEMA writ_effect_sink TO fixture_history;
        GRANT SELECT ON writ_effect_sink.scope,writ_effect_sink.permit,writ_effect_sink.dispatch_binding TO fixture_history;
        GRANT EXECUTE ON FUNCTION pg_control_system() TO fixture_history""")

    def operator(*args, success=True, env=audit):
        run = subprocess.run([sys.executable,"-B", product/"reconcile_source_set.py",*args],
                             env=env, capture_output=True, text=True)
        assert (run.returncode == 0) == success, run.stderr
        if success:
            return json.loads(run.stdout)
        assert not run.stdout

    baseline = operator("baseline")["target_sha256"]
    sink_file = directory/"sink.json"

    def capture_sink():
        sink_file.unlink(missing_ok=True)
        return operator("sink",sink_file,env=sink)["sink_sha256"]

    sink_pin = capture_sink()
    packages = directory/"controlled-sources"
    packages.mkdir(mode=0o700)
    first, second = "b"*32, "e"*32
    sources = {}
    for ledger, key, digest, result in ((first, "dispatched", "a", "applied"), (second, "second", "f", "failed")):
        effects = directory/(ledger + ".sqlite")
        Path(str(effects)+".owner").touch(mode=0o600)
        with sqlite3.connect(effects) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript((SCHEMA_DIR/"effects.sql").read_text())
            db.execute("INSERT INTO meta VALUES('ledger_id',?)", (ledger,))
            db.execute("INSERT INTO consumed_permits VALUES('permit-4','tenant',?,?,?)",
                       (key,"sha256:"+digest*64,result))
            if result == "applied":
                db.execute("INSERT INTO effects(permit_id,tenant_id,idempotency_key,request_fingerprint)"
                           " SELECT permit_id,tenant_id,idempotency_key,request_fingerprint FROM consumed_permits")
        sources[ledger] = (effects,capture(effects)[2])

    def project(ledger, prior, outstanding):
        if ledger == first:
            _, _, _, archive, mapping, _, _, archive_pin, _, census, _, stage, _ = first_converter
            mapping_sha = first_mapping
            issued, charge = 6, 2
        else:
            archive, archive_pin, census, stage = second_source
            mapping = directory/"controlled-second.csv"
            mapping.write_text("source_ledger,tenant,idempotency_key,fingerprint,project,source_permit,target_permit\n"
                               f"{ledger},tenant,second,sha256:{'f'*64},project,4,{prior+3}\n")
            mapping.chmod(0o600)
            mapping_sha = pin(mapping)
            issued, charge = 4, 1
        config = directory/(ledger+".json")
        config.write_text(json.dumps({"contract":"writ-migration-accounting-input/1","stage_sha256":stage,
            "assignment_sha256":mapping_sha,"prior_inventory_sha256":baseline,
            "quota":[{"tenant":"tenant","quota_limit":5,"prior_outstanding":outstanding,"expected_outstanding":outstanding+charge}],
            "allocator":{"prior_next_permit":prior,"expected_next_permit":prior+issued},
            "permit_ranges":[{"source_first":1,"source_last":issued,"target_first":prior}]}))
        config.chmod(0o600)
        projected = packages/(ledger+".tar")
        projected.unlink(missing_ok=True)
        effects, evidence = sources[ledger]
        return convert(archive,archive_pin,census,stage,mapping,mapping_sha,projected,
                       config,pin(config),controlled_effects=effects,controlled_pin=evidence)

    plan = directory/"controlled-set.json"

    def run(success=True):
        plan.write_text(json.dumps({"contract":"writ-accounting-source-set/1","target_sha256":baseline,"sink_sha256":sink_pin,
            "sources":[{"ledger":key,"projection_sha256":pin(packages/(key+".tar")),"controlled_sha256":evidence}
                       for key, (_,evidence) in sources.items()]}))
        plan.chmod(0o600)
        return operator("reconcile",plan,"--expected-plan",pin(plan),"--source-directory",packages,"--sink",sink_file,success=success)

    project(first,41,0)
    project(second,46,2)
    run(False)  # locally valid ranges overlap the preceding source's full issued range
    project(second,47,0)
    run(False)  # locally valid quota would drop the preceding source's two charges
    project(second,47,2)
    report = run()
    assert report == run() and report["next_permit"] == 51 and report["additional_outstanding"] == 3
    assert (report["applied"],report["failed"],report["unresolved_without_outcome"]) == (1,1,1)
    assert operator("baseline")["target_sha256"] == baseline
    sql("UPDATE writ_ledger.permit_allocator SET next_permit=42")
    run(False)
    sql("UPDATE writ_ledger.permit_allocator SET next_permit=41")
    sink_sql("UPDATE writ_effect_sink.scope SET accepting=true")
    sink_pin = capture_sink()
    run(False)
    sink_sql("UPDATE writ_effect_sink.scope SET accepting=false")
    sink_sql("""INSERT INTO writ_effect_sink.dispatch_binding VALUES('tenant','project',:'epoch',43,
        'sha256:'||repeat('c',64),'existing')""")
    sink_pin = capture_sink()
    run(False)  # range collision even without any retained source receipt for permit 43
    sink_sql("UPDATE writ_effect_sink.dispatch_binding SET permit=29,idempotency_key='legacy'")
    sink_pin = capture_sink()
    run(False)  # existing remote idempotency binding, different permit
    sink_sql("DELETE FROM writ_effect_sink.dispatch_binding")
    sink_pin = capture_sink()
    assert report == run()
    # Even an internally consistent repinned projection cannot substitute for
    # the controlled owner's actual commitment to the observed source rows.
    original = packages/(second+".tar")
    altered = packages/"altered.tar"
    with tarfile.open(original) as src, tarfile.open(altered, "w") as dst:
        for member in src:
            data = src.extractfile(member).read()
            if member.name == "manifest.json":
                manifest = json.loads(data)
                manifest["controlled_source"]["sha256"] = "0"*64
                data = json.dumps(manifest).encode()
                member.size = len(data)
            dst.addfile(member, io.BytesIO(data))
    altered.chmod(0o600)
    altered.replace(original)
    sources[second] = (sources[second][0],"0"*64)
    run(False)
    # A pre-existing grant spend also reserves its label if the source uses
    # an entirely different idempotency key. Refresh the privately reviewed
    # baseline and reproject so this reaches the namespace check.
    sources[second] = (sources[second][0], capture(sources[second][0])[2])
    sql("""INSERT INTO writ_ledger.execution_receipt(tenant,project,idempotency_key,fingerprint,status)
        VALUES('tenant','project','existing-spend','sha256:'||repeat('a',64),'observed_success');
        INSERT INTO writ_ledger.m4_grant_use(tenant,project,grant_label,idempotency_key)
        VALUES('tenant','project','grant','existing-spend')""")
    baseline = operator("baseline")["target_sha256"]
    project(first,41,0)
    project(second,47,2)
    run(False)
    sql("""DELETE FROM writ_ledger.m4_grant_use WHERE idempotency_key='existing-spend';
        DELETE FROM writ_ledger.execution_receipt WHERE idempotency_key='existing-spend'""")
    # A workflow transition reserves the same tenant/key as an execution
    # receipt. Populate a real predecessor and an anchored ordinary transition.
    sql("""INSERT INTO writ_ledger.authorization_revision VALUES('tenant','project',1,'sha256:'||repeat('1',64),1,current_user);
        INSERT INTO writ_ledger.workflow_revision VALUES('tenant','project','workflow',1,'task','reviewed','snapshot',
            'sha256:'||repeat('a',64),1,'operator','fixture','local','audit','2026-01-01T00:00:00Z',1,current_user);
        INSERT INTO writ_ledger.promotion_receipt VALUES('tenant','project','legacy','workflow',1,'sha256:'||repeat('f',64),
            NULL,NULL,'{"record":null,"criteria":[]}','{"consumed":[]}', 'seal','sha256:'||repeat('2',64),1,current_user)""")
    baseline = operator("baseline")["target_sha256"]
    project(first,41,0)
    project(second,47,2)
    run(False)
    assert sql("SELECT count(*) FROM writ_ledger.execution_receipt") == "0"
