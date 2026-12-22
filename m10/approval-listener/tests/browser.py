"""Exercise the loopback PostgreSQL listener and real WebAuthn verifier with Chromium virtual UV."""
import argparse
import base64
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "m5/authenticator-trials"))
from rehearse_bootstrap import Browser, line, process, stop


def b64(value):
    return base64.b64encode(value).decode("ascii")


def b64url(value):
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("listener", type=Path)
    parser.add_argument("chromium", type=Path)
    args = parser.parse_args()
    dsn = dict(field.split("=", 1) for field in shlex.split(os.environ["WRIT_M10_TEST_POSTGRES_M4_DSN"]))
    assert dsn["user"] == "fixture_m4" and dsn["host"] == "localhost" and dsn["dbname"] == "postgres"
    env = dict(os.environ, PGHOST=os.environ["WRIT_M10_TEST_OWNER_SOCKET"], PGUSER="fixture_owner",
               PGDATABASE="postgres", PGPORT=dsn["port"])

    def sql(query, **params):
        command = ["psql", "-XqAtw", "-v", "ON_ERROR_STOP=1"]
        for key, value in params.items():
            command.extend(["-v", key + "=" + value])
        result = subprocess.run(command, input=query, env=env, capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    with tempfile.TemporaryDirectory(prefix="writ-pg-browser-") as temp, ExitStack() as stack:
        root = Path(temp)
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            port = unused.getsockname()[1]
        origin = f"http://localhost:{port}"
        # Disposable pre-enrolled software credential. No signing material
        # enters PostgreSQL or the approval process.
        private = subprocess.check_output(["openssl", "genpkey", "-algorithm", "EC",
                                           "-pkeyopt", "ec_paramgen_curve:P-256"])
        pub = subprocess.check_output(["openssl", "pkey", "-pubout", "-outform", "DER"], input=private)
        pkcs8 = subprocess.check_output(["openssl", "pkcs8", "-topk8", "-nocrypt", "-outform", "DER"], input=private)
        assert pub[-65] == 4
        cred = os.urandom(32)
        key = {"EC_EC2": {"curve": "SECP256R1", "x": b64url(pub[-64:-32]), "y": b64url(pub[-32:])}}
        material = {"cred": {"cred_id": b64url(cred), "cred": {"type_": "ES256", "key": key}, "counter": 0,
                             "user_verified": True, "backup_eligible": False, "backup_state": False,
                             "registration_policy": "required", "extensions": {}, "transports": ["usb"],
                             "attestation": {"data": "None", "metadata": "None"}, "attestation_format": "none"}}
        tenant = "browser-" + cred.hex()[:16]
        request_id = tenant + "-review"
        now = datetime.now(timezone.utc).replace(microsecond=0)
        created = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        expires = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        request = {"action": {}, "action_digest": "sha256:" + "a"*64, "action_kind": "write", "agent": None,
                   "canonical_resource_id": "reviewed", "capabilities": [], "context": "writ.approval-request-context.v1",
                   "created_at": created, "delegation_chain": "unavailable", "expires_at": expires,
                   "policy_bundle_sha": "sha256:" + "c"*64, "project_id": "project", "request_fingerprint": "sha256:" + "d"*64,
                   "request_id": request_id, "requester": {"issuer": "ordinary", "subject": "requester"},
                   "required_approvers": 1, "tenant_id": tenant}
        body = json.dumps(request, sort_keys=True, separators=(",", ":"))
        sql("""
        INSERT INTO writ_migration.writer_admission VALUES(:'t','project',repeat('a',64),repeat('b',64),1,1);
        INSERT INTO writ_ledger.scope_role VALUES(:'t','project','fixture_m4'),(:'t','project','fixture_worker');
        INSERT INTO writ_ledger.m4_profile VALUES(:'t','project','fixture_m4','localhost',:'origin','channel','ordinary');
        INSERT INTO writ_ledger.m4_human VALUES(:'t','project','realm','reviewer',:'created','realm','admin','{}','{}',false);
        INSERT INTO writ_ledger.m4_passkey VALUES(:'t','project','realm','reviewer',:'cred',convert_to(:'material','UTF8'),false);
        INSERT INTO writ_ledger.m4_approver_role VALUES(:'t','project','realm','reviewer',:'t'||'-role',:'created',false);
        INSERT INTO writ_ledger.m4_approver_role VALUES(:'t','project','realm','reviewer',:'t'||'-revoker',:'created',false,'revoker',true);
        SET SESSION AUTHORIZATION fixture_worker;
        SELECT * FROM writ_ledger.record_approval_request(:'t','project',repeat('a',64),repeat('b',64),1,
            :'req',:'body',:'digest',:'created',:'expires',:'fp',:'policy');
        """, t=tenant, origin=origin, created=created, expires=expires, req=request_id, cred=cred.hex(),
            material=json.dumps(material), body=body, digest="sha256:" + hashlib.sha256(body.encode()).hexdigest(),
            fp=request["request_fingerprint"], policy=request["policy_bundle_sha"])
        profile = {"contract": "writ-postgres-approval-channel/1", "listener_port": port, "subject_issuer": "realm",
                   "channel": "channel", "tenant": tenant, "project": "project", "source": "a"*64, "stage": "b"*64,
                   "epoch": 1, "database_host": "localhost", "database_port": int(dsn["port"]), "database": "postgres",
                   "login": "fixture_m4", "password": dsn["password"], "ca_pem": Path(os.environ["WRIT_M10_TEST_POSTGRES_CA"]).read_text()}
        for changed in ({"channel": "other"}, {"epoch": 2}):
            refused = subprocess.run([args.listener], input=json.dumps({**profile, **changed}).encode(),
                                     capture_output=True, timeout=10)
            assert refused.returncode != 0 and b"ready" not in refused.stderr
        listener = process(stack, args.listener.resolve(strict=True), stderr=subprocess.PIPE)
        listener.stdin.write(json.dumps(profile).encode())
        listener.stdin.close()
        assert b"ready" in line(listener.stderr)
        browser = Browser(process(stack, "/bin/sh", "-c", 'exec 3<&0 4>&1; exec "$@" </dev/null >/dev/null', "browser",
                                  args.chromium.resolve(strict=True), "--headless", "--disable-background-networking",
                                  "--disable-component-update", "--disable-sync", "--no-first-run", "--no-proxy-server",
                                  "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost", "--remote-debugging-pipe",
                                  f"--user-data-dir={root / 'profile'}", "about:blank", stderr=subprocess.DEVNULL))
        browser.wait_ready()
        target = browser.call("Target.createTarget", {"url": "about:blank"})["targetId"]
        session = browser.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]

        def call(method, **kw):
            return browser.call(method, kw, session)

        def evaluate(code):
            result = call("Runtime.evaluate", expression=code, userGesture=True, returnByValue=True)
            assert "exceptionDetails" not in result, "browser evaluation failed"
            return result["result"].get("value")

        def wait(code):
            for _ in range(140):
                if evaluate(code):
                    return
                time.sleep(.05)
            raise AssertionError("browser condition timed out: " + code + "; " + str(evaluate("document.body?.innerText")))

        call("WebAuthn.enable")
        authenticator = call("WebAuthn.addVirtualAuthenticator", options={"protocol": "ctap2", "transport": "usb",
            "hasResidentKey": True, "hasUserVerification": True, "isUserVerified": True, "automaticPresenceSimulation": True})
        call("WebAuthn.addCredential", authenticatorId=authenticator["authenticatorId"], credential={
            "credentialId": b64(cred), "isResidentCredential": False, "rpId": "localhost", "signCount": 0,
            "privateKey": b64(pkcs8)})
        call("Page.navigate", url=origin + "/")
        wait("document.querySelector('#login') !== null")
        evaluate("document.querySelector('#login input').value='reviewer'; document.querySelector('#login button').click()")
        wait("document.querySelector('#result')?.textContent==='signed in'")
        evaluate("document.querySelector(\"a[href='/inbox']\").click()")
        wait("Array.from(document.links).some(a=>a.textContent.includes('" + request_id + "'))")
        evaluate("Array.from(document.links).find(a=>a.textContent.includes('" + request_id + "')).click()")
        wait("document.querySelector('button[value=approve]') !== null")
        evaluate("document.querySelector('button[value=approve]').click()")
        wait("document.querySelector('#result')?.textContent==='approved'")
        assert sql("""SELECT count(*) FROM writ_ledger.m4_challenge c JOIN writ_ledger.audit_event e
            ON (e.sequence,e.tenant,e.project,e.code)=(c.audit_seq,c.tenant,c.project,'approved')
            WHERE (c.tenant,c.request_id,c.credential,c.status) = (:'t',:'req',:'cred','consumed')
            AND c.binding IS NOT NULL""", t=tenant, req=request_id, cred=cred.hex()) == "1"
        call("Page.navigate", url=origin + "/revoke")
        wait("document.querySelector('#prepare') !== null")
        evaluate("document.querySelector('[name=target]').value='approval/" + request_id + "'; "
                 "document.querySelector('[name=reason]').value='withdraw review'; document.querySelector('#prepare button').click()")
        wait("document.querySelector('button[value=confirm]') !== null")
        evaluate("document.querySelector('button[value=confirm]').click()")
        wait("document.querySelector('#result')?.textContent==='revoked'")
        assert sql("""SELECT count(*) FROM writ_ledger.m4_revocation WHERE (tenant,target,status,use_state)
            =(:'t','approval/'||:'req','consumed','unused')""", t=tenant, req=request_id) == "1"
        # The launcher can exit before Chromium's profile writers. Ask the
        # browser itself to shut down before TemporaryDirectory removes it.
        browser.call("Browser.close")
        if browser.child.wait(timeout=10) != 0:
            raise RuntimeError("Chromium did not exit cleanly")
        stop(listener)
        assert listener.returncode == 0
    print("Chromium virtual UV completed scoped PostgreSQL login, inbox, approval and grant revocation")


if __name__ == "__main__":
    main()
