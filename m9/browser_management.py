"""Same-origin TLS transport for an admitted human session and installed management CLI."""
import argparse
from contextlib import ExitStack, closing, contextmanager
import hashlib
import hmac
import html
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import ssl
import subprocess
import time
from urllib.parse import parse_qs

COOKIE = "__Host-writ-session"
FAMILIES = {"audit", "knowledge", "curate", "memory", "settings", "identity", "policy"}
MAX_REQUEST = 40 * 1024
FORMS = {
    "account": ("identity", "identity.credential", (), "Current management credential"),
    "roles": ("audit", "identity.grant-history", (), "Role assignment history"),
    "audit": ("audit", "audit.search", ("action_kind",), "Audit search"),
    "search": ("knowledge", "knowledge.search", ("query",), "Search knowledge"),
    "draft": ("policy", "get", ("id", "revision"), "Inspect policy draft"),
}

def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()

class Denied(Exception):
    pass

def require(ok):
    if not ok:
        raise Denied()

def snapshot(path, app):
    require(path.is_absolute() and not path.is_symlink() and path.is_file())
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        require(db.execute("PRAGMA application_id").fetchone() == (app,))
        require(db.execute("PRAGMA user_version").fetchone() == (1,))
        require(db.execute("PRAGMA journal_mode").fetchone()[0] in {"delete", "truncate", "persist"})
        return db
    except BaseException:
        db.close()
        raise

@contextmanager
def session(config, cookie, now):
    require(re.fullmatch(r"[a-f0-9]{64}", cookie))
    with ExitStack() as stack:
        issuer = stack.enter_context(closing(snapshot(config.issuer_db, 1463964465)))
        require(issuer.execute("SELECT identity,generation FROM browser_issuer WHERE single=1").fetchone()
                == (config.issuer, config.generation))
        row = issuer.execute("""SELECT subject,tenant,project,credential_digest,expires
            FROM browser_sessions WHERE cookie_digest=? AND issued<=? AND ?<expires AND revoked=0""",
            (digest(cookie.encode()), now, now)).fetchone()
        require(row)
        subject, tenant, project, fingerprint, expires = row
        require(re.fullmatch(r"sha256:[a-f0-9]{64}", fingerprint))
        identity = stack.enter_context(closing(snapshot(config.identity_db, 1464421681)))
        # The dedicated credential expires no later than the browser lease. The
        # CLI rechecks it in the owner's transaction even during a slow command.
        credential = identity.execute("""SELECT c.expires FROM credentials c JOIN principals p USING(subject)
            WHERE c.fingerprint=? AND c.subject=? AND p.realm='management' AND p.active=1 AND c.revoked=0
            AND c.issued<=? AND ?<c.expires AND c.expires<=?""",(fingerprint,subject,now,now,expires)).fetchone()
        require(credential)
        csrf = hmac.new(bytes.fromhex(cookie), b"writ-browser-csrf/1", hashlib.sha256).hexdigest()
        yield ({"tenant":tenant, "project":project}, fingerprint, csrf, credential[0])

def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result

def overview(scope, csrf):
    forms = []
    for name, (_, _, fields, title) in FORMS.items():
        controls = "".join(f'<label>{field.replace("_"," ").title()} <input name="{field}"></label>' for field in fields)
        forms.append(f'<form method="post" action="/view/{name}"><input type="hidden" name="csrf" value="{csrf}">'
                     f'{controls}<button>{title}</button></form>')
    return ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            '<title>Control Center</title><link rel="stylesheet" href="/common.css"><main><h1>Control Center</h1>'
            f'<p>{html.escape(scope["tenant"])} / {html.escape(scope["project"])}</p>' + "".join(forms) + "</main></html>").encode()

class Management(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Paths, cookies, CSRF and management data are private.

    def one(self, name):
        values = self.headers.get_all(name, [])
        require(len(values) == 1)
        return values[0]

    def respond(self, status, data, kind, cookie=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        if cookie:
            self.send_header("Set-Cookie", f"{COOKIE}={cookie}; Path=/; Secure; HttpOnly; SameSite=Strict")
        self.end_headers()
        self.wfile.write(data)

    def dispatch(self):
        config = self.server.config
        require(self.one("Host") == self.server.authority)
        require("Transfer-Encoding" not in self.headers)
        origin = "https://" + self.server.authority
        if "Origin" in self.headers or self.command == "POST":
            require(self.one("Origin") == origin)
        if "Sec-Fetch-Site" in self.headers:
            require(self.one("Sec-Fetch-Site") in {"same-origin", "none"})
        if self.command == "GET" and self.path in {"/common.css", "/management-help.html"}:
            data = (config.assets / self.path[1:]).read_bytes()
            return self.respond(200,data,"text/css" if self.path.endswith(".css") else "text/html; charset=utf-8")
        # Refuse ambiguous cookie names and do not accept a bearer in a URL.
        matches = [v for part in self.one("Cookie").split(";") for k,sep,v in [part.strip().partition("=")] if sep and k==COOKIE]
        require(len(matches)==1)
        cookie = matches[0]
        if self.command == "POST":
            length = self.one("Content-Length")
            require(re.fullmatch(r"[0-9]{1,7}",length) and 0 < int(length) <= MAX_REQUEST)
            data = self.rfile.read(int(length))
            require(len(data)==int(length))
        with session(config, cookie, int(time.time())) as (scope, fingerprint, csrf, expires):
            if self.command == "GET":
                require(self.path == "/")
                return self.respond(200,overview(scope,csrf),"text/html; charset=utf-8",cookie)
            if self.path.startswith("/view/"):
                require(self.one("Content-Type")=="application/x-www-form-urlencoded")
                form = parse_qs(data.decode(),keep_blank_values=True,max_num_fields=5,strict_parsing=True)
                require(all(len(v)==1 for v in form.values()))
                require(hmac.compare_digest(form.pop("csrf",[""])[0],csrf))
                name=self.path.removeprefix("/view/")
                require(name in FORMS)
                family, op, fields, _ = FORMS[name]
                require(set(fields)==set(form))
                body={"version":"/manage/v1","scope":scope,"operation":op}
                params={k:v[0] for k,v in form.items() if v[0]}
                if name=="draft":
                    params={"draft":{"id":params["id"], "revision":int(params["revision"])}}
                body.update(params)
                data=json.dumps(body).encode()
                as_html=True
            else:
                require(self.path.startswith("/manage/v1/") and self.one("Content-Type")=="application/json")
                family=self.path.removeprefix("/manage/v1/")
                require(family in FAMILIES and hmac.compare_digest(self.one("X-Writ-CSRF"), csrf))
                body=json.loads(data, object_pairs_hook=unique)
                require(isinstance(body,dict) and body.get("scope")==scope)
                as_html=self.headers.get("Accept")=="text/html"
            env=os.environ.copy()
            env["WRIT_MANAGEMENT_IDENTITY_DB"]=str(config.identity_db)
            env["WRIT_BROWSER_CREDENTIAL_DIGEST"]=fingerprint
            args=[config.management,family,config.management_db,config.credentials / fingerprint[7:]]
            if as_html:
                args.append("--html")
            cmd=subprocess.run(args,input=data,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,
                               timeout=max(0.01, min(30,expires-time.time())),check=False)
            require(time.time()<expires)
            self.respond(200 if cmd.returncode==0 else 400,cmd.stdout,
                         "text/html; charset=utf-8" if as_html else "application/json")

    def do_GET(self):
        try:
            self.dispatch()
        except (Denied,ValueError,KeyError,UnicodeError,RecursionError,sqlite3.Error,OSError,subprocess.SubprocessError):
            self.respond(403,b"Management request refused.\n","text/plain")
    do_POST=do_GET

class Server(HTTPServer):
    def get_request(self):
        connection, address=super().get_request()
        connection.settimeout(5)
        try:
            return self.tls.wrap_socket(connection, server_side=True),address
        except BaseException:
            connection.close()
            raise

def server(args):
    require(all(path.is_absolute() for path in (args.cert,args.key,args.issuer_db,args.identity_db,args.management_db,
                                                args.management,args.credentials,args.assets)))
    tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version=ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(args.cert,args.key)
    http=Server(("127.0.0.1",args.port),Management)
    http.config=args
    http.authority=f"127.0.0.1:{http.server_port}"
    http.tls=tls
    return http

if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port",type=int,required=True)
    cli.add_argument("--issuer",required=True)
    cli.add_argument("--generation",required=True)
    for name in ("cert","key","issuer-db","identity-db","management-db","management","credentials","assets"):
        cli.add_argument("--"+name,type=Path,required=True)
    with server(cli.parse_args()) as http:
        http.serve_forever()
