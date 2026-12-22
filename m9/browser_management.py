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
import sys
import sqlite3
import ssl
import subprocess
import time
from urllib.parse import parse_qs, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))
import browser_presentation as presentation
import browser_upload
import browser_telemetry
COOKIE = "__Host-writ-session"
FAMILIES = {"evaluators", "waivers", "packs", "keys", "integrations", "administration", "approvals", "audit", "knowledge", "curate", "memory", "settings", "identity", "policy", "contracts","search","operations"}
ADMIN_READS = {"restore-drill":("admin.recovery.inspect",(),"Inspect verified restore drill"),
               "migration-preview":("admin.migration.inspect",(),"Inspect pending migrations and rollback image"),
               "project-deletion-impact":("admin.project.deletion_impact",(),"Review project deletion eligibility"),
               "project-inspect":("admin.project.inspect",(),"Inspect project"),
               "account-inspect":("admin.account.inspect",("subject",),"Inspect local account"),
               "admin-history":("admin.change.history",("after",),"Administration change history")}
ADMIN_CHANGES = {
    "project-delete":("admin.project.delete",(),"Delete eligible archived project"),
    "project-create":("admin.project.create",("display_name",),"Create project"),
    "project-rename":("admin.project.rename",("display_name",),"Rename project"),
    "project-archive":("admin.project.archive",(),"Archive project"),
    "account-add":("admin.account.add",("subject",),"Add existing account to project"),
    "account-create":("admin.account.create",("subject",),"Create local account"),
    "account-disable":("admin.account.disable",("subject",),"Disable scoped account"),
    "account-enable":("admin.account.enable",("subject",),"Enable scoped account"),
    "role-grant":("admin.role.grant",("subject","role"),"Assign scoped role"),
    "role-revoke":("admin.role.revoke",("subject","role"),"Revoke scoped role"),
}
MAX_REQUEST = 40 * 1024
FORMS = {
    "pack-inspect": ("packs", "packs.inspect", ("pack_id", "pack_version"), "Inspect an installed pack"),
    "pack-history": ("packs", "packs.history", ("pack_id",), "Pack installation history"),
    "support-bundle": ("operations", "control.diagnostics", (), "Redacted component diagnostics"),
    "adapter-coverage": ("operations", "integration.coverage", ("adapter","after","snapshot"), "Show adapter coverage"),
    "audit-export": ("audit", "audit.export", ("after","through","query","event_type","action_kind","principal_id","status","policy_version","trace_id","request_id","since","until"), "Export scoped audit range"),
    "audit-verify": ("audit","audit.verify",("commitment","archive"),"Verify a scoped audit export"),
    "keys-list": ("keys","keys.list",("installation","after"),"Browse key metadata"),
    "keys-rotate": ("keys","keys.rotate",("installation","key_id","successor_key_id","idempotency_key"),"Rotate a provisioned key"),
    "keys-revoke": ("keys","keys.revoke",("installation","key_id","idempotency_key"),"Revoke a key"),
    "integration-inspect": ("integrations", "integration.inspect", ("installation", "name"), "Inspect integration configuration"),
    "integration-select": ("integrations", "integration.select", ("installation", "name", "digest", "expected_revision", "idempotency_key"), "Install reviewed configuration"),
    "approvals": ("approvals","approval.channel",(),"Open approval channel"),
    "posture": ("operations", "control.posture", ("installation","offset","snapshot"), "Security posture"),
    "metrics": ("operations", "control.metrics", ("window",), "Operational metrics"),
    "warnings": ("operations", "control.warnings", ("class","after","snapshot"), "Warnings and pending approvals"),
    "components": ("operations","control.health",(),"Component health"),
    "global": ("search","control.search",("query","limit"),"Search Control Center"),
    "account": ("identity", "identity.credential", (), "Current management credential"),
    "roles": ("audit", "identity.grant-history", (), "Role assignment history"),
    "audit": ("audit", "audit.search", ("query","event_type","action_kind","principal_id","status","policy_version","trace_id","request_id","since","until","after","limit"), "Audit search"),
    "search": ("knowledge", "knowledge.search", ("query",), "Search knowledge"),
    "draft": ("policy", "get", ("id", "revision"), "Inspect policy draft"),
    "draft-history": ("policy", "history", ("id","after","limit"), "Draft version history"),
    "validate": ("policy", "validate", ("id","revision"), "Validate policy draft"),
    "draft-create": ("policy","create",("id","expected_revision","idempotency_key","candidate"),"Create a policy draft"),
    "draft-edit": ("policy","edit",("id","expected_revision","idempotency_key","candidate"),"Edit a policy draft"),
    "draft-clone": ("policy","clone",("id","expected_revision","idempotency_key","source_id","source_revision"),"Clone a policy draft"),
    "timeline": ("audit","audit.timeline",("trace_id","request_id","after","limit"),"Trace or request timeline"),
    "transition-attempt": ("audit","audit.transition_attempt",("sequence",),"Inspect a recorded transition attempt"),
    "transition": ("audit","audit.transition",("sequence",),"Inspect a recorded workflow transition"),
    "explain": ("audit","audit.explain",("event_id",),"Explain a recorded event"),
    "simulate": ("policy","simulate",("id","revision","corpus"),"Simulate a draft"),
    "compare": ("policy","compare",("id","revision","source_id","source_revision","corpus"),"Compare two draft versions"),
    "contracts": ("contracts","contracts.browse",(),"Browse release contracts"),
    "contract-draft": ("contracts","contracts.create",("contract_id","contract_version","schema","expected_revision","idempotency_key"),"Register a scoped contract draft"),
    "contract-review": ("contracts","contracts.preview",("change","contract_id","contract_version","expected_revision","replacement_version","end_date"),"Review contract publication or retirement"),
    "contract-receipt": ("contracts","contracts.recover",("idempotency_key",),"Recover contract receipt"),
    "schema": ("contracts","contracts.inspect",("contract_id",),"Inspect release schema"),
    "example": ("contracts","contracts.validate-example",("contract_id","contract_version","example"),"Validate an example against the release schema"),
    "validate-schema": ("contracts","contracts.validate-schema",("schema",),"Validate a custom schema"),
    "source": ("curate","knowledge.source.inspect",("source_ref",),"Inspect source"),
    "conflict-open": ("curate","knowledge.conflict.open",("left_digest","right_digest","reason","expected_revision","idempotency_key"),"Record conflicting chunks"),
    "conflict-resolve": ("curate","knowledge.conflict.resolve",("left_digest","right_digest","reason","expected_revision","idempotency_key"),"Resolve a recorded conflict"),
    "import-cancel": ("curate","knowledge.import.cancel",("job","expected_revision","idempotency_key"),"Cancel a document or repository import"),
    "refresh-cancel": ("curate","knowledge.refresh.cancel",("job","expected_revision","idempotency_key"),"Cancel a source refresh"),
    "health": ("curate","knowledge.health",("class","digest","offset","selection_digest","limit"),"Knowledge health"),
    "browse": ("knowledge","knowledge.browse",("limit","after","selection_digest"),"Browse knowledge"),
    "provenance": ("knowledge","knowledge.provenance",("digest","limit","offset","selection_digest"),"Inspect chunk provenance"),
    "retrieval": ("knowledge","knowledge.inspect",("query","limit","after","selection_digest"),"Inspect retrieval ranking and filter decisions"),
    "metadata": ("curate","knowledge.metadata.inspect",("source",),"Inspect source metadata"),
    "metadata-edit": ("curate","knowledge.metadata.edit",("source","policy_digest","expected_revision","title","tags","authority_level","owner","idempotency_key"),"Edit source metadata"),
    "source-archive": ("curate","knowledge.source.archive",("source_ref","policy_digest","expected_revision","idempotency_key"),"Archive a knowledge source"),
    "source-restore": ("curate","knowledge.source.restore",("source_ref","policy_digest","expected_revision","idempotency_key"),"Restore an archived knowledge source"),
    "source-reindex": ("curate","knowledge.source.reindex",("source_ref","policy_digest","expected_revision","idempotency_key"),"Queue source reindex"),
    "reindex-status": ("curate","knowledge.reindex.status",("job",),"Inspect reindex job"),
    "reindex-run": ("curate","knowledge.reindex.run",("job","expected_revision","idempotency_key"),"Run reindex job"),
    "reindex-cancel": ("curate","knowledge.reindex.cancel",("job","expected_revision","idempotency_key"),"Cancel reindex job"),
    "memory-graph": ("memory","memory.graph",("memory_id","depth","limit"),"Explore a memory neighborhood"),
    "import-job": ("curate","knowledge.import.status",("job",),"Inspect import progress"),
    "refresh-job": ("curate","knowledge.refresh.status",("job",),"Inspect refresh progress"),
    "impact": ("curate","knowledge.source.delete_impact",("source_ref",),"Inspect deletion impact"),
    "delete": ("curate","knowledge.source.schedule_delete",("source_ref","expected_deletion_revision","idempotency_key"),"Schedule source deletion"),
    "undo": ("curate","knowledge.source.undo_delete",("source_ref","expected_deletion_revision","idempotency_key"),"Undo scheduled deletion"),
    "purge": ("curate","knowledge.source.purge",("source","source_kind","deletion_revision","receipt_digest","purge_id"),"Review post-grace source erasure"),
    "decision": ("curate","knowledge.source.deletion_audit",("source","source_kind","deletion_revision","receipt_digest"),"Verify deletion decision"),
    "readback": ("curate","knowledge.source.erasure_readback",("source","source_kind","deletion_revision","receipt_digest","purge_id"),"Verify source erasure"),
    "memory-list": ("memory","memory.list",("limit","after","expected_revision"),"Browse memories"),
    "memory": ("memory","memory.inspect",("memory_id",),"Inspect a memory"),
    "logging": ("settings","admin.logging.inspect",("installation","component"),"Inspect component logging"),
    "logging-change": ("settings","admin.logging.configure",("installation","component","level","sink","expected_revision","idempotency_key"),"Change component logging"),
}

MEMORY_CHANGES = {"memory-archive":("archive","archive"),"memory-restore":("restore","restore"),
                  "memory-delete":("delete","delete"),"memory-undo":("undo_delete","undo delete"),
                  "memory-finalize":("finalize_delete","permanently delete"),"memory-correct":("correct","correct"),
                  "memory-capture":("capture","capture")}
for name, (operation, verb) in MEMORY_CHANGES.items():
    extra = ("admission_id","successor") if operation=="correct" else ("admission_id","record") if operation=="capture" else ()
    FORMS[name] = ("memory","memory."+operation,("memory_id",*extra,"idempotency_key"),verb.capitalize()+" memory")

def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()

class Denied(Exception):
    pass

def require(ok):
    if not ok:
        raise Denied()

for code,(operation,fields,title) in ADMIN_READS.items():
    FORMS[code]=("administration",operation,("installation",*fields),title)
for code,(operation,fields,title) in ADMIN_CHANGES.items():
    FORMS[code]=("administration",operation,("installation",*fields,"expected_revision","idempotency_key"),title)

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
def session(config, cookie, now, identity_owner=False, admin_home=False):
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
        if not identity_owner and identity.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='local_admin_installation'").fetchone():
            require(not identity.execute("SELECT 1 FROM local_projects WHERE tenant=? AND project=? AND archived=1",(tenant,project)).fetchone())
            require(not identity.execute("SELECT 1 FROM local_project_accounts WHERE tenant=? AND project=? AND subject=? AND active=0",
                                         (tenant,project,subject)).fetchone())
        # The issuing session stays pinned. The independent credential owner repeats the live
        # credential and role check in its own write transaction on this same identity catalog.
        if admin_home:
            require(identity.execute("""SELECT 1 FROM installation_admins a JOIN local_admin_installation i
                ON (a.tenant,a.installation)=(i.tenant,i.installation)
                WHERE a.subject=? AND a.tenant=? AND a.project=? AND NOT EXISTS(
                    SELECT 1 FROM local_project_accounts l WHERE l.subject=a.subject AND l.tenant=a.tenant
                    AND l.project=a.project AND l.active=0)""", (subject, tenant, project)).fetchone())
        if identity_owner:
            identity.close()
        csrf = hmac.new(bytes.fromhex(cookie), b"writ-browser-csrf/1", hashlib.sha256).hexdigest()
        yield ({"tenant":tenant, "project":project}, fingerprint, csrf, credential[0], subject)

def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result

JSON_FIELDS = {"archive","candidate","example","schema","successor","record","corpus","tags"}
NUMBERS = {"sequence","through","depth","offset","after","limit","revision","expected_revision","source_revision","expected_deletion_revision","deletion_revision"}
TEXT_CURSORS = {"keys-list","warnings","retrieval","browse","memory-list"}
CHANGES = {"contract-draft","conflict-open","conflict-resolve","import-cancel","refresh-cancel"} | set(MEMORY_CHANGES) | {"metadata-edit","source-archive","source-restore","source-reindex","reindex-run","reindex-cancel"} | set(ADMIN_CHANGES) | {"draft-create","draft-edit","draft-clone","logging-change","delete","undo","purge"}
CHANGES.update({"integration-select", "keys-rotate", "keys-revoke"})
SOURCE_CHANGES = {"delete","undo","purge"}
# Schema/example validator submissions may contain private documents. Entity
# and filtered observation URLs contain only their exact scoped selectors.
LINKS = FORMS.keys() - CHANGES - {"example", "validate-schema","simulate","compare","audit-verify"}

def decoded_form(text):
    values=parse_qs(text,keep_blank_values=True,max_num_fields=24,strict_parsing=True)
    require(all(len(v)==1 for v in values.values()))
    return {k:v[0] for k,v in values.items()}

def permalink(name,scope,form):
    return "/view/"+name+"?"+urlencode({**scope,**form})

def navigation(page,name,scope,form):
    stable=permalink(name,scope,form)
    controls=(f'<nav aria-label="Breadcrumb"><a href="/">Control Center</a> / '
              f'<a href="/#area-{FORMS[name][0]}">{html.escape(AREA_TITLES[FORMS[name][0]])}</a> / '
              f'<a aria-current="page" href="{html.escape(stable,quote=True)}">{html.escape(FORMS[name][3])}</a></nav>')
    return re.sub(rb"<main(?=[ >])", lambda _: controls.encode()+b"<main", page, count=1)


def document(scope,title,content):
    scope_text = (f'<p>{html.escape(scope["tenant"])} / {html.escape(scope["project"])}</p>'
                  if scope else "")
    return ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            '<title>'+html.escape(title)+'</title><link rel="stylesheet" href="/common.css"><body>'
            '<a class="skip-link" href="#main-content">Skip to main content</a><main id="main-content" tabindex="-1">'
            f'<h1>{html.escape(title)}</h1>{scope_text}'
            +content+'</main></body></html>').encode()

def control(field, name=None):
    label = field.replace("_"," ").capitalize()
    if field in JSON_FIELDS:
        return f'<label>{label} (JSON)<textarea name="{field}" required></textarea></label>'
    options = {"window":("1h","24h","7d"),"component":("knowledge","recall","access-review","settings"),"level":("info","error"),
               "sink":("stderr","local-journal"),"source_kind":("legacy","import")}.get(field)
    if options:
        choices = "".join(f"<option>{item}</option>" for item in options)
        return f'<label>{label} <select name="{field}">{choices}</select></label>'
    kind = ' type="number" min="0"' if field in NUMBERS and not (name in TEXT_CURSORS and field=="after") else ''
    return f'<label>{label} <input name="{field}"{kind}></label>'

def hidden(name,value):
    return f'<input type="hidden" name="{name}" value="{html.escape(value, quote=True)}">'

AREA_TITLES = {"keys":"Keys","integrations":"Integrations","administration":"Projects and accounts","approvals":"Approvals","operations":"Operations","search":"Search","identity":"Account","audit":"Audit","knowledge":"Knowledge retrieval","policy":"Policies",
            "contracts":"Contracts","packs":"Capability Packs","curate":"Knowledge administration","memory":"Memory","settings":"Installation settings"}

def overview(scope,csrf,admin_only=False,advanced=False,health=""):
    groups={}
    for name,(family,_,fields,title) in FORMS.items():
        if admin_only and family != "administration":
            continue
        action="Review" if name in CHANGES else "Open"
        groups.setdefault(family,[]).append(f'<details><summary id="task-{name}">{title}</summary><form method="post" action="/view/{name}">'
            +hidden("csrf",csrf)+"".join(control(field, name) for field in fields)+f'<button>{action}</button></form></details>')
    if not admin_only:
        for kind in ("document","repository"):
            groups["curate"].append(f'<details><summary id="task-upload-{kind}">Import or refresh {kind}</summary>' +browser_upload.form(kind,csrf)+"</details>")
    areas = (
        ("overview", "Overview", ("operations", "search")),
        ("activity", "Activity &amp; Audit", ("audit", "approvals")),
        ("rules", "Rules &amp; Policies", ("policy", "contracts")),
        ("knowledge-memory", "Knowledge &amp; Memory", ("knowledge", "curate", "memory")),
        ("hosts", "Integrations", ("integrations", "packs")),
        ("admin", "Administration", ("administration", "identity", "keys", "settings")),
    )
    links, sections = [], []
    for anchor, title, families in areas:
        visible = [family for family in families if family in groups]
        if not visible:
            continue
        links.append(f'<a href="#section-{anchor}">{title}</a>')
        topics = "".join(f'<h3 id="area-{family}" tabindex="-1">{AREA_TITLES[family]}</h3>'
                         + "".join(groups[family]) for family in visible)
        summary = health if anchor == "overview" else ""
        sections.append(f'<section><h2 id="section-{anchor}" tabindex="-1">{title}</h2>{summary}{topics}</section>')
    guides = "" if admin_only else presentation.guided_workflows()
    return document(scope, "Control Center", presentation.chooser(csrf, advanced)
                    + '<nav aria-label="Management areas">' + "".join(links) + '</nav>'
                    + guides + "".join(sections))


def form_body(name,scope,form):
    _,op,fields,_=FORMS[name]
    require(set(form)<=set(fields))
    values={}
    for k in fields:
        raw=form.get(k,"")
        if raw:
            values[k]=json.loads(raw,object_pairs_hook=unique) if k in JSON_FIELDS else int(raw) if k in NUMBERS and not (name in TEXT_CURSORS and k=="after") else raw
    if name in {"draft-history", "admin-history"}:
        values.setdefault("after", 0)
    if name == "draft-history":
        values.setdefault("limit", 50)
    if name in {"draft","validate"}:
        values={"draft":{"id":values["id"],"revision":values["revision"]}}
    if name in {"simulate","compare"}:
        target={"id":values.pop("id"),"revision":values.pop("revision")}
        if name=="simulate":
            values["draft"]=target
        else:
            values["before"]={"id":values.pop("source_id"),"revision":values.pop("source_revision")}
            values["after"]=target
    if name in MEMORY_CHANGES:
        values.pop("idempotency_key")
    if name=="draft-clone":
        values["source"]={"id":values.pop("source_id"),"revision":values.pop("source_revision")}
    if name in CHANGES:
        values["preview"]=True
    if name=="logging-change":
        values.pop("idempotency_key")
    return {"version":"/manage/v1","scope":scope,"operation":op,**values}

def review_signature(cookie,name,review):
    return hmac.new(bytes.fromhex(cookie),("writ-browser-review/1\0"+name+"\0"+review).encode(),hashlib.sha256).hexdigest()

def destructive_target(name, body):
    if name == "project-delete":
        return "delete " + body["scope"]["tenant"] + "/" + body["scope"]["project"]
    if name == "project-archive":
        return body["scope"]["project"]
    field = {"account-disable":"subject", "role-revoke":"subject", "keys-revoke":"key_id",
             "import-cancel":"job", "refresh-cancel":"job", "reindex-cancel":"job"}.get(name)
    return body[field] if field else None


def review_page(name,body,form,result,scope,csrf,cookie,expires,advanced=False):
    reviewed=body|{"preview":False}
    if name in ADMIN_CHANGES or name in {"integration-select","keys-rotate","keys-revoke"}:
        reviewed["confirmation"]=result["preview_digest"]
    if name in MEMORY_CHANGES:
        reviewed.update({k:result[k] for k in ("expected_revision","head_revision","evidence_sha256")})
        reviewed["idempotency_key"]=form["idempotency_key"]
    if name=="logging-change":
        reviewed.update(preview_digest=result["preview_digest"],idempotency_key=form["idempotency_key"])
    if name in SOURCE_CHANGES:
        reviewed["statement"]=result["statement"]
    expiry=min(int(time.time())+300,expires)
    review=json.dumps({"body":reviewed,"expiry":expiry},separators=(",",":"))
    title=FORMS[name][3]
    summary=presentation.json_result(result, advanced)
    inputs=hidden("csrf",csrf)+hidden("review",review)+hidden("signature",review_signature(cookie,name,review))
    if (target := destructive_target(name, body)) is not None:
        target = html.escape(target)
        inputs += f'<label>Type {target} <input name="typed_confirmation" required></label>'
    if name in MEMORY_CHANGES or name in {"source-archive","source-restore"}:
        phrase=MEMORY_CHANGES[name][1]+" "+body["memory_id"] if name in MEMORY_CHANGES else result["confirmation"]
        inputs+=f'<label>Type {html.escape(phrase)} <input name="confirmation" required></label>'
    if name in SOURCE_CHANGES:
        inputs+=f'<label>Type {html.escape(result["confirmation"])} <input name="confirmation" required></label>'
        if name!="undo":
            inputs+='<label>Fresh step-up proof ID <input name="proof_id" required></label>'
    return document(scope,title,summary+f'<form method="post" action="/apply/{name}">{inputs}<button>Confirm change</button></form>')

def receipt_link(name, body, result, scope):
    if name in {"draft-create", "draft-edit", "draft-clone"} and type(result.get("audit_id")) is int:
        path = permalink("explain", scope, {"event_id": "draft-" + str(result["audit_id"])})
    elif name in ADMIN_CHANGES and type(result.get("revision")) is int and result["revision"] > 0:
        path = permalink("admin-history", scope, {"installation": body["installation"], "after": result["revision"] - 1})
    elif name == "contract-draft":
        path = permalink("contract-receipt", scope, {"idempotency_key": body["idempotency_key"]})
    else:
        return ""
    return f'<p><a href="{html.escape(path, quote=True)}">View the recorded change</a></p>'


class Management(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Paths, cookies, CSRF and management data are private.

    def one(self, name):
        values = self.headers.get_all(name, [])
        require(len(values) == 1)
        return values[0]

    def respond(self, status, data, kind, cookie=None, streaming=False):
        if status != 403 and kind.startswith("text/html") and self.path != "/management-help.html":
            name = self.path.partition("?")[0].rsplit("/", 1)[-1]
            family = FORMS[name][0] if name in FORMS else "curate" if self.path.startswith("/upload/") else name
            topic = presentation.help_topic(family).encode()
            data = data.replace(b"</main>", topic + b"</main>", 1) if not streaming else data + topic
        self.send_response(status)
        self.send_header("Content-Type", kind)
        if streaming:
            self.send_header("Connection","close")
            self.close_connection=True
        else:
            self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        if getattr(self, "preference", None):
            self.send_header("Set-Cookie", self.preference + "; Path=/; Secure; HttpOnly; SameSite=Strict")
        if cookie:
            self.send_header("Set-Cookie", f"{COOKIE}={cookie}; Path=/; Secure; HttpOnly; SameSite=Strict")
        self.end_headers()
        self.wfile.write(data)

    def owner_call(self, family, operation, scope, *args, **kwargs):
        exporter = self.server.telemetry
        if exporter is None:
            return subprocess.run(*args, **kwargs)
        started = time.time_ns()
        monotonic = time.monotonic_ns()
        ok = False
        try:
            result = subprocess.run(*args, **kwargs)
            ok = result.returncode == 0
            return result
        finally:
            exporter.record(family, operation, scope, started, time.monotonic_ns() - monotonic, ok)

    def health_summary(self, config, scope, fingerprint, expires):
        request = {"version":"/manage/v1", "scope":scope, "operation":"control.health"}
        try:
            response = self.owner_call("operations", "control.health", scope,
                [config.management, "operations", config.management_db, config.credentials / fingerprint[7:]],
                input=json.dumps(request).encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=os.environ | {"WRIT_MANAGEMENT_IDENTITY_DB":str(config.identity_db),
                                  "WRIT_BROWSER_CREDENTIAL_DIGEST":fingerprint},
                timeout=max(0.01, min(2.0, expires-time.time())), check=True)
            rows = json.loads(response.stdout)["result"]["components"]
            entries = []
            for row in rows:
                component, status = row["component"], row["status"]
                checked = row["checked_at"]
                if checked is None:
                    when = "No observation"
                else:
                    when = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(checked))
                entries.append(f"<dt>{html.escape(component.capitalize())}</dt><dd>{html.escape(status)} · {when}</dd>")
            content = "<dl>" + "".join(entries) + "</dl>"
        except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError, OverflowError):
            content = "<p>Component observations unavailable. Check the observation source and your scoped access.</p>"
        require(time.time() < expires)
        return "<h3>Component health</h3>" + content

    def upload(self, config, cookie):
        match=re.fullmatch(r"/upload/(confirm-)?(document|repository)",self.path)
        require(self.command=="POST" and match)
        with session(config,cookie,int(time.time())) as (scope,fingerprint,csrf,expiry,_):
            pass
        content_type=self.one("Content-Type")
        length=self.one("Content-Length")
        require(re.fullmatch(r"[1-9][0-9]{0,7}",length) and int(length)<=browser_upload.MAX_POST)
        self.connection.settimeout(max(0.01,min(30,expiry-time.time())))
        raw=self.rfile.read(int(length))
        require(len(raw)==int(length) and time.time()<expiry)
        def send(operation,fields):
            # Each chunk is separately authorized. No issuer lock spans the entire transfer.
            with session(config,cookie,int(time.time())) as (current,fp,_,until,_):
                require(current==scope and fp==fingerprint)
                body=json.dumps({"version":"/manage/v1","scope":scope,"operation":operation,**fields},
                                ensure_ascii=False,separators=(",",":")).encode()
                require(len(body)<=MAX_REQUEST)
                env=os.environ|{"WRIT_MANAGEMENT_IDENTITY_DB":str(config.identity_db),"WRIT_BROWSER_CREDENTIAL_DIGEST":fp}
                cmd=self.owner_call("curate",operation,scope,[config.management,"curate",config.management_db,config.credentials/fp[7:]],
                                   input=body,capture_output=True,env=env,timeout=max(0.01,min(30,until-time.time())))
                require(time.time()<until)
                result=json.loads(cmd.stdout,object_pairs_hook=unique)
                if cmd.returncode or result.get("ok") is not True:
                    raise ValueError("knowledge owner refused")
                return result["result"]
        streaming=False
        def progress(message):
            nonlocal streaming
            if not streaming:
                prefix=document(scope,"Knowledge import","").split(b"</main>",1)[0]
                self.respond(200,prefix,"text/html; charset=utf-8",streaming=True)
                streaming=True
            self.wfile.write(("<p>"+html.escape(message)+"</p>").encode())
            self.wfile.flush()
        try:
            page=browser_upload.handle(match[2],bool(match[1]),content_type,raw,scope,csrf,cookie,expiry,send,progress)
            with session(config,cookie,int(time.time())) as (current,fp,_,_,_):
                require(current==scope and fp==fingerprint)
        except (ValueError,Denied,subprocess.SubprocessError):
            page="<p>The reviewed upload or source owner refused this request. Check the selected files, scope and current job.</p>"
            if not streaming:
                return self.respond(400,document(scope,"Knowledge import",page),"text/html; charset=utf-8")
        if streaming:
            self.wfile.write((page+"</main></html>").encode())
            return
        return self.respond(200,document(scope,"Knowledge import",page),"text/html; charset=utf-8")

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
        if self.path.startswith("/upload/"):
            return self.upload(config,cookie)
        if self.command == "POST":
            length = self.one("Content-Length")
            require(re.fullmatch(r"[0-9]{1,7}",length) and 0 < int(length) <= MAX_REQUEST)
            data = self.rfile.read(int(length))
            require(len(data)==int(length))
        route = self.path.partition("?")[0]
        admin_home = self.command == "GET" and self.path == "/administration"
        identity_owner = (admin_home or route == "/manage/v1/administration"
                          or route.removeprefix("/apply/") in ADMIN_CHANGES
                          or route.removeprefix("/view/") in ADMIN_CHANGES.keys() | ADMIN_READS.keys())
        with session(config, cookie, int(time.time()), identity_owner, admin_home) as (scope, fingerprint, csrf, expires, subject):
            principal = json.dumps([config.issuer,scope["tenant"],subject],separators=(",",":")).encode()
            pref = "__Host-writ-view-" + hashlib.sha256(principal).hexdigest()
            modes = [v for part in self.one("Cookie").split(";") for k,sep,v in [part.strip().partition("=")] if sep and k==pref]
            advanced = modes == ["advanced"]
            if self.command == "POST" and self.path == "/appearance":
                require(self.one("Content-Type") == "application/x-www-form-urlencoded")
                form = decoded_form(data.decode())
                require(form.keys() == {"csrf","mode"} and hmac.compare_digest(form["csrf"],csrf) and form["mode"] in {"basic","advanced"})
                self.preference = pref + "=" + form["mode"]
                return self.respond(200, overview(scope,csrf,advanced=form["mode"]=="advanced",
                                                   health=self.health_summary(config,scope,fingerprint,expires)), "text/html; charset=utf-8")
            if admin_home:
                return self.respond(200, overview(scope, csrf, admin_only=True, advanced=advanced), "text/html; charset=utf-8", cookie)
            if self.command == "GET" and self.path=="/":
                return self.respond(200,overview(scope,csrf,advanced=advanced,
                                               health=self.health_summary(config,scope,fingerprint,expires)),"text/html; charset=utf-8",cookie)
            name=None
            apply=False
            if self.path.startswith(("/view/","/apply/")):
                path,separator,query=self.path.partition("?")
                _,phase,name=path.split("/")
                if self.command=="GET":
                    require(phase=="view" and name in LINKS and separator and len(query)<=8192)
                    form=decoded_form(query)
                    require({k:form.pop(k) for k in ("tenant","project")}==scope)
                else:
                    require(not separator and self.one("Content-Type")=="application/x-www-form-urlencoded")
                    form=decoded_form(data.decode())
                    require(hmac.compare_digest(form.pop("csrf",""),csrf))
                require(name in FORMS)
                family=FORMS[name][0]
                apply=phase=="apply"
                if apply:
                    require(name in CHANGES)
                    review=form.pop("review")
                    require(hmac.compare_digest(form.pop("signature"),review_signature(cookie,name,review)))
                    approved=json.loads(review,object_pairs_hook=unique)
                    require(time.time()<approved["expiry"]<=expires)
                    body=approved["body"]
                    require(body.get("scope")==scope and body.get("operation")==FORMS[name][1] and body.get("preview") is False)
                    extra={"confirmation","proof_id"} if name in {"delete","purge"} else {"confirmation"} if name in MEMORY_CHANGES or name in {"undo","source-archive","source-restore"} else set()
                    if (target := destructive_target(name, body)) is not None:
                        require(form.pop("typed_confirmation", None) == target)
                        if name == "project-delete":
                            body["typed_confirmation"] = target
                    require(set(form)==extra)
                    body.update(form)
                else:
                    body=form_body(name,scope,form)
                data=json.dumps(body).encode()
                require(len(data)<=MAX_REQUEST)
                as_html=name not in CHANGES
            else:
                require(self.command=="POST" and self.path.startswith("/manage/v1/") and self.one("Content-Type")=="application/json")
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
            cmd=self.owner_call(family,body.get("operation"),scope,args,input=data,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,
                               timeout=max(0.01, min(30,expires-time.time())),check=False)
            require(time.time()<expires)
            if name in CHANGES:
                report=json.loads(cmd.stdout,object_pairs_hook=unique)
                if cmd.returncode==0 and report.get("ok") and not apply:
                    page=review_page(name,body,form,report["result"],scope,csrf,cookie,expires,advanced)
                else:
                    result=report.get("result",report.get("error",report))
                    record = receipt_link(name, body, result, scope) if apply and cmd.returncode == 0 else ""
                    page=document(scope,FORMS[name][3],presentation.json_result(result,advanced)+record+'<a href="/">Control Center</a>')
                return self.respond(200 if cmd.returncode==0 else 400,page,"text/html; charset=utf-8")
            content=cmd.stdout
            if as_html and cmd.returncode==0 and name != "approvals":
                content=presentation.read_result(content,advanced)
            if cmd.returncode==0 and name in LINKS:
                content=navigation(content,name,scope,form)
            self.respond(200 if cmd.returncode==0 else 400,content,
                         "text/html; charset=utf-8" if as_html else "application/json")

    def do_GET(self):
        try:
            self.dispatch()
        except (Denied,ValueError,KeyError,UnicodeError,RecursionError,sqlite3.Error,OSError,subprocess.SubprocessError):
            if self.path.partition("?")[0].startswith(("/view/", "/apply/")):
                # Identical response for inaccessible and nonexistent entities.
                page = document(None, "Management request refused",
                                '<p>Open the Control Center with a current session and select the task in your authorized project.</p>'
                                '<p><a href="/">Control Center</a> · <a href="/management-help.html#UNAUTHORIZED">Access help</a></p>')
                self.respond(403, page, "text/html; charset=utf-8")
            else:
                self.respond(403,b"Management request refused.\n","text/plain")
    do_POST=do_GET

class Server(HTTPServer):
    telemetry = None

    def server_close(self):
        if self.telemetry is not None:
            self.telemetry.close()
        super().server_close()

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
    allowed = {(family, operation) for family, operation, _, _ in FORMS.values()}
    allowed.update(("curate", f"knowledge.{kind}.{action}")
                   for kind in ("import", "refresh") for action in ("start", "upload", "finish"))
    http.telemetry = browser_telemetry.Exporter.configured(allowed)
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
