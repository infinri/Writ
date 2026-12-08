"""Exercise hold/expiry serialisation, independent signatures and durable tombstone recovery."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

PRODUCT = Path(os.environ.get("WRIT_TEST_PG_SCHEMA_DIR", Path(__file__).resolve().parent))

T, P = "retention", "project"
C, H, V = "retention_custodian", "retention_holder", "retention_verifier"
S, G = "a" * 64, "b" * 64
GUARD = f"'{T}','{P}','{S}','{G}',1"
SCOPE = f"'{T}','{P}',0"


def command(user, statement, ok=True):
    result = subprocess.run(["psql", "-XqAt", "-v", "ON_ERROR_STOP=1"],
                            input=statement, text=True, capture_output=True, env=os.environ | {"PGUSER": user})
    if (result.returncode == 0) != ok:
        raise AssertionError(result.stderr)
    return result.stdout.strip()


def main():
    with TemporaryDirectory() as tmp:
        key, public, message, sig = (Path(tmp)/name for name in ("key", "public", "msg", "sig"))
        openssl = ["/usr/bin/openssl"]
        subprocess.run(openssl + ["genpkey","-algorithm","Ed25519","-out",key],check=True)
        subprocess.run(openssl + ["pkey","-in",key,"-pubout","-outform","DER","-out",public],check=True)
        pin = hashlib.sha256(public.read_bytes()).hexdigest()
        command("fixture_owner", f"""
            CREATE ROLE {C} LOGIN; CREATE ROLE {H} LOGIN; CREATE ROLE {V} LOGIN;
            GRANT USAGE ON SCHEMA writ_ledger TO {C},{H},{V};
            GRANT EXECUTE ON FUNCTION writ_ledger.set_audit_hold(text,text,bigint,bytea,text,bigint,boolean) TO {H};
            GRANT EXECUTE ON FUNCTION writ_ledger.audit_expiry_statement(text,text,bigint) TO {C},{V};
            GRANT EXECUTE ON FUNCTION writ_ledger.close_audit_segment(text,text,text,text,bigint,bigint,bytea),
                 writ_ledger.expire_audit_segment(text,text,text,text,bigint,bigint,bytea,bytea),
                 writ_ledger.read_audit_tombstone(text,text,text,text,bigint,bigint,bytea) TO {C};
            GRANT EXECUTE ON FUNCTION writ_ledger.record_audit_expiry_verification(text,text,bigint,bytea,bytea,bytea)
                 TO {V};
            INSERT INTO writ_migration.writer_admission VALUES('{T}','{P}','{S}','{G}',1,1);
            INSERT INTO writ_ledger.scope_role VALUES('{T}','{P}','{C}');
            INSERT INTO writ_ledger.audit_segment_custodian VALUES('{T}','{P}','{C}');
            INSERT INTO writ_ledger.audit_retention_policy VALUES
                ('{T}','{P}','retention-1',365,'{H}','{V}',decode('{pin}','hex'));
            INSERT INTO writ_ledger.time_floor VALUES('{T}','{P}', 2000000000,0);
            INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,recorded_at_us)
            SELECT '{T}','{P}',1,'refusal','DENIED',1 FROM generate_series(1,256);
        """)
        digest = command(C, f"SELECT encode((writ_ledger.close_audit_segment({GUARD},0,"
                            f"decode(repeat('00',32),'hex'))).segment_digest,'hex');")
        head = f"decode('{digest}','hex')"
        hold = lambda rev,active: f"SELECT writ_ledger.set_audit_hold({SCOPE},{head},'case',{rev},{active});"
        command(C,hold(0,"true"),False)

        def approve():
            data = command(V,f"SELECT encode(writ_ledger.audit_expiry_statement({SCOPE}),'hex');")
            message.write_bytes(bytes.fromhex(data))
            subprocess.run(openssl + ["pkeyutl","-sign","-inkey",key,"-rawin","-in",message,"-out",sig],check=True)
            cli = [sys.executable,"-B",(PRODUCT / "verify_audit_tombstone.py"),"--tenant",T,
                   "--project",P,"--after","0","--public-key",public,"--key-sha256",pin,"--signature",sig]
            signed = sig.read_bytes()
            sig.write_bytes(bytes([signed[0]^1])+signed[1:])
            assert subprocess.run(cli, env=os.environ | {"PGUSER":V},capture_output=True).returncode != 0
            sig.write_bytes(signed)
            subprocess.run(cli, env=os.environ | {"PGUSER":V},capture_output=True,check=True)
            return f"SELECT encode((writ_ledger.expire_audit_segment({GUARD},0,{head},decode('{data}','hex'))).signature,'hex');"

        original = approve()
        # The change transaction holds the same row lock as expiry; expiry
        # waits and then observes the new hold generation before removing data.
        owner_env = os.environ | {"PGUSER":H}
        with subprocess.Popen(["psql","-XqAt","-v","ON_ERROR_STOP=1"], env=owner_env,
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as holder:
            holder.stdin.write("BEGIN;\n"+hold(0,"true")+"\n"); holder.stdin.flush()
            assert holder.stdout.readline().strip() == "1"
            with subprocess.Popen(["psql","-XqAt","-v","ON_ERROR_STOP=1","-c",original],
                                  env=os.environ | {"PGUSER":C},stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as expiry:
                # Observe contention at the actual owner lock in PostgreSQL.
                for _ in range(100):
                    if command("fixture_owner",f"SELECT count(*) FROM pg_stat_activity WHERE usename='{C}' AND wait_event_type='Lock';")=="1":
                        break
                    time.sleep(.02)
                else:
                    raise AssertionError("expiry did not wait for hold commit")
                holder.stdin.write("COMMIT;\n"); holder.stdin.close()
                assert expiry.wait(timeout=10)!=0
        held = approve()
        command(C,held,False)
        assert command(H,hold(1,"false"))=="2"
        assert command(H,hold(1,"false"))=="2"
        command(C,held,False)
        expire = approve()
        first = command(C,expire)
        assert first == sig.read_bytes().hex() and command(C,expire)==first
        assert command("fixture_owner", f"SELECT count(*) FROM writ_ledger.audit_event WHERE tenant='{T}';")=="0"
        assert command("fixture_owner",f"SELECT count(*) FROM writ_ledger.audit_segment WHERE tenant='{T}';")=="1"
        assert command(C,f"SELECT cardinality((writ_ledger.read_audit_tombstone({GUARD},0,{head})).event_sequences);")=="256"
        command(H,hold(2,"true"),False)
        print("Held and stale expiries refused. Signed whole segment removed, commitment and replay receipt retained.")


if __name__=="__main__":
    main()
