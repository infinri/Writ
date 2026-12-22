"""Conventional multi-worker fence/drain properties on two disposable PostgreSQL databases."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from itertools import permutations
import os
from pathlib import Path
import random
import subprocess
import time


def query(db, sql, *, check=True):
    result = subprocess.run(["psql","-XqAtw","-v","ON_ERROR_STOP=1","-d",db],input=sql,text=True,capture_output=True)
    if check and result.returncode:
        raise RuntimeError(result.stderr)
    return result.stdout.strip() if check else result


coordinator = "postgres"
sink = "fixture_independent_effects"
source = "a"*64
staged = "b"*64
schema_dir = Path(os.environ.get("WRIT_TEST_PG_SCHEMA_DIR", Path(__file__).parent))
original = (schema_dir / "effect_sink.sql").read_text()


def run_case(case, schema):
    tenant = "prop-"+case
    prefix = f"'{tenant}','p','{source}','{staged}'"
    operation = query(coordinator,"SELECT gen_random_uuid()")
    query(coordinator,f"""
        INSERT INTO writ_migration.writer_admission VALUES('{tenant}','p','{source}','{staged}',1,1);
        INSERT INTO writ_ledger.tenant_quota VALUES('{tenant}',16,0);
        INSERT INTO writ_ledger.scope_role VALUES ('{tenant}','p','fixture_observer'),('{tenant}','p','fixture_takeover');
        INSERT INTO writ_ledger.takeover_role VALUES ('{tenant}','p','fixture_takeover');
        INSERT INTO writ_ledger.takeover_sink VALUES ('{tenant}','p','effect-sink','fixture_observer');""")
    query(coordinator,f"CREATE DATABASE {sink}")
    try:
        query(sink,schema)
        query(sink,f"""
            GRANT USAGE ON SCHEMA writ_effect_sink TO fixture_worker,fixture_readonly,fixture_takeover,fixture_observer;
            GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA writ_effect_sink TO fixture_worker,fixture_readonly,fixture_takeover,fixture_observer;
            INSERT INTO writ_effect_sink.epoch_adapter VALUES ('{tenant}','p',1,'fixture_worker'),('{tenant}','p',2,'fixture_readonly');
            INSERT INTO writ_effect_sink.scope VALUES('{tenant}','p','effect-sink','{source}','{staged}',1,true,
                'fixture_worker','fixture_takeover','fixture_observer');
            CREATE TABLE fixture_resource(id integer PRIMARY KEY, result text NOT NULL);
            INSERT INTO fixture_resource VALUES (0,''),(1,'');
            GRANT SELECT,UPDATE ON fixture_resource TO fixture_worker,fixture_readonly;""")
        def invoke(db,login,sql):
            return query(db,f"SET SESSION AUTHORIZATION {login}; "+sql)
        def adapter(sql):
            return invoke(sink,"fixture_worker",sql)
        def bridge(sql):
            return invoke(sink,"fixture_observer",sql)
        def coordinator_sink(sql):
            return invoke(coordinator,"fixture_observer",sql)
        def drain():
            return invoke(sink,"fixture_takeover",f"SELECT * FROM writ_effect_sink.drain_predecessor({prefix},1,'{operation}')")
        def claim(i,epoch=1):
            return f"SELECT writ_effect_sink.claim({prefix},{epoch},{permits[i]},'k{i}','{fingerprints[i]}')"
        def settle(i,result):
            return f"SELECT writ_effect_sink.settle({prefix},1,{permits[i]},'k{i}','{fingerprints[i]}','{result}')"

        # The source DB's live transition captures each permit's issuing epoch.
        # The group starts at existing dispatched receipts and does not manufacture a human grant.
        modes = ["applied","applied","failed","unknown","rollback","applied"]
        random.Random("writ-properties/1/"+case).shuffle(modes)
        fingerprints = ["sha256:"+hashlib.sha256(f"{case}-{i}".encode()).hexdigest() for i in range(len(modes))]
        # Distinct permits across cases even when this disposable coordinator retains earlier histories.
        start = int(query(coordinator,"SELECT coalesce(max(permit),0)+1 FROM writ_ledger.execution_receipt"))
        permits = list(range(start,start+len(modes)))
        query(coordinator,f"UPDATE writ_ledger.permit_allocator SET next_permit=greatest(next_permit,{permits[-1]+1})")
        for i in range(len(modes)):
            query(coordinator,f"""INSERT INTO writ_ledger.execution_receipt(tenant,project,idempotency_key,fingerprint,status)
                 VALUES('{tenant}','p','k{i}','{fingerprints[i]}','reserved');
                 UPDATE writ_ledger.execution_receipt SET status='dispatched',permit={permits[i]}
                 WHERE tenant='{tenant}' AND idempotency_key='k{i}';""")
            original_permit = coordinator_sink(f"SELECT writ_ledger.read_sink_dispatch({prefix},1,'k{i}','{fingerprints[i]}')")
            if original_permit!=str(permits[i]):
                raise AssertionError("dispatch binding")
            if bridge(f"SELECT writ_effect_sink.register_dispatch({prefix},1,{original_permit},'k{i}','{fingerprints[i]}')")!="t":
                raise AssertionError("independent registration")
        bad = adapter(claim(0).replace(fingerprints[0],fingerprints[1]))
        if bad!="f":
            raise AssertionError("per-key dispatch identity")

        def work(i):
            mode = modes[i]
            with ThreadPoolExecutor(max_workers=2) as contenders:
                arrivals = list(contenders.map(adapter,[claim(i),claim(i)]))
            if sorted(arrivals)!=["f","t"]:
                raise AssertionError("single effect claim")
            if mode=="unknown":
                return
            # Inject a genuine rollback inside the durable effect transaction. A second
            # connection later recovers the persisted claim and proves the failed outcome.
            tx = f"UPDATE fixture_resource SET result=result||'[{i}]' WHERE id={i%2};"
            if mode in ("applied","rollback"):
                fault = "SELECT 1/0;" if mode=="rollback" else ""
                res = query(sink,"SET SESSION AUTHORIZATION fixture_worker; BEGIN; "+tx+fault+settle(i,"applied")+"; COMMIT;",check=False)
                if bool(res.returncode)!=(mode=="rollback"):
                    raise AssertionError("independent effect rollback")
            else:
                if adapter(settle(i,"failed"))!="t":
                    raise AssertionError("failed outcome persistence")
            if adapter(claim(i))!="f":
                raise AssertionError("single effect claim")

        with ThreadPoolExecutor(max_workers=len(modes)) as pool:
            list(pool.map(work,range(len(modes))))
        # Lose a connection after the sink committed a controlled effect. The
        # application gets no reply, while a fresh session discovers its exact outcome.
        lost = len(modes)
        permits.append(permits[-1]+1)
        fingerprints.append("sha256:"+hashlib.sha256((case+"-lost").encode()).hexdigest())
        query(coordinator,f"UPDATE writ_ledger.permit_allocator SET next_permit=greatest(next_permit,{permits[lost]+1})")
        query(coordinator,f"""INSERT INTO writ_ledger.execution_receipt(tenant,project,idempotency_key,fingerprint,status)
            VALUES('{tenant}','p','k{lost}','{fingerprints[lost]}','reserved');
            UPDATE writ_ledger.execution_receipt SET status='dispatched',permit={permits[lost]}
            WHERE tenant='{tenant}' AND idempotency_key='k{lost}';""")
        num = coordinator_sink(f"SELECT writ_ledger.read_sink_dispatch({prefix},1,'k{lost}','{fingerprints[lost]}')")
        if bridge(f"SELECT writ_effect_sink.register_dispatch({prefix},1,{num},'k{lost}','{fingerprints[lost]}')")!="t":
            raise AssertionError("lost-reply binding")
        if adapter(claim(lost))!="t":
            raise AssertionError("lost-reply claim")
        client = subprocess.Popen(["psql","-XqAtw","-v","ON_ERROR_STOP=1","-d",sink],stdin=subprocess.PIPE,
                                  stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,text=True)
        try:
            client.stdin.write("SET SESSION AUTHORIZATION fixture_worker; BEGIN; "
              f"UPDATE fixture_resource SET result=result||'[{lost}]' WHERE id={lost%2}; "
              +settle(lost,"applied")+"; COMMIT; SELECT pg_sleep(15);\n")
            client.stdin.close()
            for _ in range(100):
                if query(sink,f"SELECT outcome FROM writ_effect_sink.permit WHERE permit={num}")=="applied":
                    break
                time.sleep(0.02)
            else:
                raise AssertionError("lost effect commit")
        finally:
            client.kill()
            client.wait()
        if adapter(claim(lost))!="f":
            raise AssertionError("single effect claim")
        modes.append("applied")
        req = invoke(coordinator,"fixture_takeover",f"SELECT writ_ledger.request_sink_drain({prefix},1,'{operation}')")
        if req!="effect-sink" or drain()!="effect-sink||":
            raise AssertionError("unresolved drain")
        if adapter(claim(modes.index("unknown")))!="f":
            raise AssertionError("closed predecessor")
        for i in range(len(modes)):
            if modes[i] in ("unknown","rollback"):
                # This controlled target's own durable rows establish that the injected
                # operations did not commit. A generic absence does not authorize settlement.
                present = query(sink,f"SELECT EXISTS(SELECT FROM fixture_resource WHERE position('[{i}]' in result)>0)")
                if present!="f" or adapter(settle(i,"failed"))!="t":
                    raise AssertionError("recovering failed effect")
        saved = drain()
        if saved!=drain():
            raise AssertionError("durable drain retry")
        identity,receipt,digest = saved.split("|")
        if not receipt or not digest or identity!="effect-sink":
            raise AssertionError("drained evidence")
        ack = coordinator_sink(f"SELECT writ_ledger.acknowledge_sink_drain({prefix},1,'{operation}','effect-sink','{receipt}','{digest}')")
        if ack!="t":
            raise AssertionError("acknowledgement")
        result = invoke(coordinator,"fixture_takeover",f"SELECT successor_epoch FROM writ_ledger.advance_accounted_fence({prefix},1,'{operation}')")
        if result!="2":
            raise AssertionError("accounted takeover")
        received = coordinator_sink(f"SELECT * FROM writ_ledger.read_sink_successor({prefix},1,'{operation}')")
        if received!=saved or bridge(f"SELECT writ_effect_sink.activate_successor({prefix},1,'{operation}','{receipt}','{digest}')")!="t":
            raise AssertionError("successor binding")
        # Re-read after new connections established for both workers and both stores.
        for i in range(len(modes)):
            if adapter(claim(i,2))!="f" or invoke(sink,"fixture_readonly",claim(i,2))!="f":
                raise AssertionError("stale epoch")
        successor_key = "successor"
        next_permit = permits[-1]+1
        next_fp = "sha256:"+hashlib.sha256((case+"-successor").encode()).hexdigest()
        if bridge(f"SELECT writ_effect_sink.register_dispatch({prefix},2,{next_permit},'{successor_key}','{next_fp}')")!="t":
            raise AssertionError("successor dispatch binding")
        successor_claim = f"SELECT writ_effect_sink.claim({prefix},2,{next_permit},'{successor_key}','{next_fp}')"
        if adapter(successor_claim)!="f":
            raise AssertionError("stale worker identity")
        status = query(sink,"SELECT idempotency_key,outcome FROM writ_effect_sink.permit ORDER BY idempotency_key").splitlines()
        expected = [f"k{i}|"+("applied" if mode=="applied" else "failed") for i,mode in enumerate(modes)]
        if status!=expected:
            raise AssertionError("individual terminal outcomes")
        for resource in (0,1):
            actual = query(sink,f"SELECT result FROM fixture_resource WHERE id={resource}")
            operations = [i for i,mode in enumerate(modes) if i%2==resource and mode=="applied"]
            if actual not in {"".join(f"[{i}]" for i in order) for order in permutations(operations)}:
                raise AssertionError("serialized final resource")
    finally:
        query(coordinator,f"DROP DATABASE {sink} WITH (FORCE)")


def main():
    query(coordinator,"GRANT EXECUTE ON FUNCTION writ_ledger.read_sink_dispatch(text,text,text,text,bigint,text,text),"
        "writ_ledger.read_sink_successor(text,text,text,text,bigint,uuid),"
        "writ_ledger.acknowledge_sink_drain(text,text,text,text,bigint,uuid,text,uuid,text) TO fixture_observer;"
        "GRANT EXECUTE ON FUNCTION writ_ledger.request_sink_drain(text,text,text,text,bigint,uuid) TO fixture_takeover;")
    for seed in range(3):
        run_case("base"+str(seed),original)
    mutants = [
        ("identity","d.fingerprint)=(t,p,e,num,k,fp)","d.fingerprint)=(t,p,e,num,k,d.fingerprint)","per-key dispatch identity"),
        ("claim","RETURN FOUND;\nEND;\n$$;\n-- Commit","RETURN true;\nEND;\n$$;\n-- Commit","single effect claim"),
        ("drain","AND v.outcome IS NULL) THEN","AND false) THEN","unresolved drain"),
        ("epoch","v.epoch,v.adapter)\n        =(t,p,s,g,e,session_user::regrole) AND v.accepting",
            "v.epoch,v.adapter)\n        =(t,p,s,g,e,v.adapter) AND v.accepting","stale worker identity"),
        ("outcome","SET outcome=result WHERE","SET outcome='applied' WHERE","individual terminal outcomes"),
    ]
    for label,before,after,diagnosis in mutants:
        if original.count(before)!=1:
            raise AssertionError("mutation no longer matches: "+label)
        try:
            run_case(label,original.replace(before,after))
        except AssertionError as e:
            if str(e)!=diagnosis:
                raise
        else:
            raise AssertionError("undetected mutant: "+label)
    print("Independent PostgreSQL sink: generated concurrent rollback, failure, uncertainty, recovery and serialized resources; identity, claim, drain, stale worker and outcome mutants refused.")


if __name__=="__main__":
    main()
