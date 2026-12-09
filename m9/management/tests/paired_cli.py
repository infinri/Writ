"""Exercise one idempotent owner call through both installed management transports."""
from contextlib import closing
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace

SOURCE = Path(__file__).resolve().parents[3]
DELIVERY = Path(os.environ.get("WRIT_TEST_NATIVE_DELIVERY", SOURCE))
spec = importlib.util.spec_from_file_location("writ_browser", DELIVERY/"m9/browser_management.py")
browser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(browser)


def main():
    program, family, store, credential = sys.argv[1:]
    raw = sys.stdin.buffer.read()
    body = json.loads(raw)
    workload = body["operation"]
    if workload not in {"memory.correct", "memory.finalize_delete", "keys.rotate", "keys.revoke",
                        "knowledge.source.schedule_delete", "knowledge.source.purge", "knowledge.source.erasure_readback"}:
        raise ValueError("expected a targeted owner parity operation")
    cli = DELIVERY/"bin/writ" if "WRIT_TEST_NATIVE_DELIVERY" in os.environ else program
    direct = subprocess.run([cli,family,store,credential], input=raw, capture_output=True, timeout=35)
    if direct.returncode:
        sys.stdout.buffer.write(direct.stdout)
        return direct.returncode
    expected = json.loads(direct.stdout)
    assert expected["ok"] and body.get("preview") is not True
    token = Path(credential).read_bytes()
    fingerprint = browser.digest(token)
    identity = Path(os.environ["WRIT_MANAGEMENT_IDENTITY_DB"])
    with closing(sqlite3.connect(identity.as_uri()+"?mode=ro",uri=True)) as db:
        subject, issued, expires = db.execute("SELECT subject,issued,expires FROM credentials WHERE fingerprint=? AND revoked=0",
                                              (fingerprint,)).fetchone()
    with tempfile.TemporaryDirectory(prefix="writ-paired-") as temp:
        root = Path(temp)
        cookie = secrets.token_hex(32)
        with closing(sqlite3.connect(root/"issuer")) as issuer, issuer:
            issuer.executescript((DELIVERY/"m9/management/src/browser_session.sql").read_text())
            issuer.execute("INSERT INTO browser_issuer VALUES(1,'exercise','selected')")
            issuer.execute("INSERT INTO browser_sessions VALUES(?,?,?,?,?,?,?,0)",(browser.digest(cookie.encode()),
                           subject,body["scope"]["tenant"],body["scope"]["project"],fingerprint,issued,expires))
        (root/fingerprint[7:]).write_bytes(token)
        (root/fingerprint[7:]).chmod(0o600)
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1","-subj","/CN=127.0.0.1",
                        "-addext","subjectAltName=IP:127.0.0.1","-out",root/"cert","-keyout",root/"key"],
                       check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        config = SimpleNamespace(cert=root/"cert",key=root/"key",issuer_db=root/"issuer",identity_db=identity,
            issuer="exercise",generation="selected",management_db=Path(store),management=Path(program),
            credentials=root,assets=DELIVERY/"m9/ui_assets",port=0)
        with browser.server(config) as server:
            thread=threading.Thread(target=server.serve_forever,kwargs={"poll_interval":0.01})
            thread.start()
            def exchange(method,path,data=None,headers=None):
                conn=http.client.HTTPSConnection("127.0.0.1",server.server_port,context=ssl.create_default_context(cafile=config.cert),timeout=35)
                try:
                    conn.request(method,path,data,{"Cookie":browser.COOKIE+"="+cookie,**(headers or {})})
                    res=conn.getresponse()
                    return res.status,res.read()
                finally:
                    conn.close()
            try:
                code,home=exchange("GET","/")
                assert code==200
                csrf=re.search(rb'name="csrf" value="([a-f0-9]+)"',home)[1].decode()
                code,remote=exchange("POST","/manage/v1/"+family,raw,{"Origin":"https://"+server.authority,
                    "Content-Type":"application/json","X-Writ-CSRF":csrf})
                assert code==200 and json.loads(remote)==expected, (workload,code)
            finally:
                server.shutdown()
                thread.join()
    print("Installed CLI/HTTPS match " + workload,file=sys.stderr)
    if report_dir:=os.environ.get("WRIT_TEST_PARITY_RESULTS"):
        report=Path(report_dir)/workload
        with open(cli,"rb") as binary:
            digest=hashlib.file_digest(binary,"sha256").hexdigest()
        report.write_text(json.dumps({"operation":workload,"family":family,"matched":True,"cli_sha256":digest})+"\n")
    sys.stdout.buffer.write(direct.stdout)
    return 0


if __name__=="__main__":
    raise SystemExit(main())
