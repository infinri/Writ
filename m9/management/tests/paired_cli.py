"""Exercise one idempotent owner call through both installed management transports."""
from contextlib import closing, contextmanager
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
import stat
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
from urllib.parse import urlencode

SOURCE = Path(__file__).resolve().parents[3]
DELIVERY = Path(os.environ.get("WRIT_TEST_NATIVE_DELIVERY", SOURCE))
spec = importlib.util.spec_from_file_location("writ_browser", DELIVERY/"m9/browser_management.py")
browser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(browser)


def capture_owner_screen(route, phase, payload):
    directory = os.environ.get("WRIT_TEST_SCREEN_DIR")
    if not directory:
        return
    routes = {"project-delete", "keys-list", "keys-rotate", "keys-revoke", "decision", "delete", "impact", "purge",
              "readback", "undo", "memory-capture", "memory-correct", "memory-graph", "memory-finalize"}
    if route not in routes or phase not in {"read", "review", "receipt"}:
        raise ValueError("unknown owner screen")
    path = Path(directory)
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("expected an absolute private capture directory")
    dirfd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(dirfd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("screen capture directory must be owned by the caller and mode 0700")
        # Chromium checks the rendered controls. Discard session-derived hidden
        # values before persisting the disposable readback page.
        payload = re.sub(rb'(<input type="hidden" name="(?:csrf|review|signature)" value=")[^"]*', rb'\1', payload)
        name = route+"-"+phase+".html"
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dirfd)
        except FileExistsError:
            return
        with os.fdopen(fd,"wb") as output:
            output.write(payload)
    finally:
        os.close(dirfd)


@contextmanager
def open_session(program, store, credential, scope, home_path="/"):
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
                           subject,scope["tenant"],scope["project"],fingerprint,issued,expires))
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
                code,home=exchange("GET",home_path)
                assert code==200
                csrf=re.search(rb'name="csrf" value="([a-f0-9]+)"',home)[1].decode()
                yield exchange, "https://"+server.authority, csrf
            finally:
                server.shutdown()
                thread.join()


OWNER_VIEWS = {
    "memory.correct":"memory-correct", "memory.finalize_delete":"memory-finalize", "memory.capture":"memory-capture",
    "memory.graph":"memory-graph", "knowledge.source.delete_impact":"impact", "knowledge.source.deletion_audit":"decision",
    "knowledge.source.schedule_delete":"delete", "knowledge.source.undo_delete":"undo",
    "knowledge.source.purge":"purge", "knowledge.source.erasure_readback":"readback",
}


def capture_view(program, store, credential, body):
    directory = os.environ.get("WRIT_TEST_SCREEN_DIR")
    route = OWNER_VIEWS.get(body["operation"])
    if not directory or not route:
        return
    phase = "review" if route in browser.CHANGES else "read"
    if (Path(directory)/(route+"-"+phase+".html")).exists():
        return
    fields = {}
    for name in browser.FORMS[route][2]:
        if name in body:
            fields[name] = json.dumps(body[name]) if name in browser.JSON_FIELDS else str(body[name])
    if route in browser.MEMORY_CHANGES:
        fields.setdefault("idempotency_key","screen-preview")
    with open_session(program,store,credential,body["scope"]) as (exchange, origin, csrf):
        status, page = exchange("POST","/view/"+route,urlencode({"csrf":csrf,**fields}),
                                {"Origin":origin,"Content-Type":"application/x-www-form-urlencoded"})
        if status == 200:
            if phase == "review" and ('action="/apply/'+route+'"').encode() not in page:
                raise AssertionError("missing actionable review for "+route)
            capture_owner_screen(route,phase,page)
        elif body.get("preview") is not False:
            raise AssertionError(f"successful owner operation {route} has no browser result ({status})")


def screen_only():
    program, family, store, credential, *options = sys.argv[2:]
    raw = sys.stdin.buffer.read()
    body = json.loads(raw)
    direct = subprocess.run([program,family,store,credential,*options],input=raw,capture_output=True,timeout=35)
    if direct.returncode == 0:
        capture_view(program,store,credential,body)
    sys.stdout.buffer.write(direct.stdout)
    sys.stderr.buffer.write(direct.stderr)
    return direct.returncode


def main():
    if sys.argv[1:2] == ["--screen"]:
        return screen_only()
    program, family, store, credential = sys.argv[1:]
    raw = sys.stdin.buffer.read()
    body = json.loads(raw)
    workload = body["operation"]
    if workload not in {"memory.correct", "memory.finalize_delete", "keys.rotate", "keys.revoke",
                        "knowledge.source.schedule_delete", "knowledge.source.purge", "knowledge.source.erasure_readback"}:
        raise ValueError("expected a targeted owner parity operation")
    cli = DELIVERY/"bin/writ" if "WRIT_TEST_NATIVE_DELIVERY" in os.environ else program
    if body.get("preview") is False and os.environ.get("WRIT_TEST_SCREEN_DIR"):
        # Capture an actual owner preview before the original mutation can consume
        # its revision. The preview performs no state change.
        capture_view(program,store,credential,body)
    direct = subprocess.run([cli,family,store,credential], input=raw, capture_output=True, timeout=35)
    if direct.returncode:
        sys.stdout.buffer.write(direct.stdout)
        return direct.returncode
    expected = json.loads(direct.stdout)
    assert expected["ok"] and body.get("preview") is not True
    with open_session(program, store, credential, body["scope"]) as (exchange, origin, csrf):
        code,remote=exchange("POST","/manage/v1/"+family,raw,{"Origin":origin,
            "Content-Type":"application/json","X-Writ-CSRF":csrf})
        assert code==200 and json.loads(remote)==expected, (workload,code)
    if body.get("preview") is not False:
        capture_view(program,store,credential,body)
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
