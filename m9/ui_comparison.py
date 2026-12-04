"""Loopback-only Control Center comparison with shared synthetic projections."""

import argparse
from functools import partial
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from backup_fixture import BackupIdentity, inventory, sha256
from check_config import check_config
from install_fixture import Checkpoint, Installation, Observation, Phase, Release, canonical, plan_install
from operations_fixture import AuditEvent, LocalConfig, Operation, Status, operations_view, page_audit
from restore_preview import project_restore_preview
from restore_workflow import Destination, preview_restore


MODES = ("server", "client", "hybrid")
PAGES = ("install", "audit", "restore")
CONFIGURATION = "configuration"
LINKS = {"install": "Install and update", "audit": "Operations audit", "restore": "Restore preview",
         CONFIGURATION: "Configuration"}
ASSETS = Path(__file__).parent / "ui_assets"


def fixtures():
    def release(character, generation, epoch, package):
        identity = BackupIdentity("private-tenant", "private-project", character * 40, generation, epoch)
        return Installation(identity, Release(identity.source_revision, generation, sha256(package), (1, 2)))

    prior = release("a", 1, 1, b"prior")
    candidate = release("b", 2, 2, b"candidate")
    streams = {"audit.jsonl": b"synthetic audit", "ledger.sqlite": b"synthetic ledger",
               "snapshots.sqlite": b"synthetic snapshot"}
    backup = inventory(prior.identity, streams)
    plan = plan_install(candidate, b"candidate", expected_release_manifest_sha256=candidate.release.manifest_sha256,
                        current=prior, backup_raw=backup, backup_files=streams,
                        expected_backup_manifest_sha256=sha256(backup))
    preview = preview_restore(backup, streams, expected_identity=prior.identity, expected_manifest_sha256=sha256(backup),
                              destination=Destination(prior.scope, "private-target", 1))
    return prior, candidate, plan, preview


PRIOR, CANDIDATE, PLAN, PREVIEW = fixtures()
CONFIG = LocalConfig("private-store", "private-backup", 7)


def audit_view(changed):
    events = tuple(AuditEvent(index, operation, Status.VERIFIED)
                   for index, operation in enumerate(Operation, start=1))
    if changed:
        events += (AuditEvent(4, Operation.RECOVERY_CHECK, Status.PLANNED),)
    return operations_view(CONFIG, audit=events)


def projection(page, state):
    if page == "install":
        checkpoint = Checkpoint(PLAN.plan_sha256, Phase.STAGED)
        active = PRIOR.release.manifest_sha256
        staged = CANDIDATE.release.manifest_sha256
        epoch = 1
        if state == "rollback":
            checkpoint = None
            staged = None
        elif state == "conflict":
            staged = None
        observed = Observation(CANDIDATE.scope, active, staged, epoch)
        recovery = (PLAN, checkpoint, observed) if checkpoint else None
        view = operations_view(CONFIG, recovery=recovery)
        status = "rolled-back" if state == "rollback" else view.api_payload()["recovery"]
        rows = [["Active", "Prior release"], ["Staged", "Candidate release" if staged else "None"]]
        return 200, {"status": status, "rows": rows, "next": None}
    if page == "audit":
        pages = {
            "current": (False, 0, "next"), "next": (False, 1, "last"), "last": (False, 2, None),
            "restart": (True, 0, "restart-next"), "restart-next": (True, 1, "restart-third"),
            "restart-third": (True, 2, "restart-last"), "restart-last": (True, 3, None),
        }
        changed, offset, next_state = pages.get(state, pages["current"])
        source = audit_view(changed)
        result = page_audit(source, limit=1)
        for _ in range(offset):
            result = page_audit(source, limit=1, cursor=result.next_cursor)
        if state == "changed":
            try:
                page_audit(audit_view(True), limit=1, cursor=result.next_cursor)
            except ValueError as error:
                if str(error) != "stale-audit-cursor":
                    raise
                return 409, {"status": "Audit changed. Restart from the first page.", "rows": [],
                             "next": ["Restart audit", "restart"]}
            raise RuntimeError("changed audit fixture accepted an obsolete cursor")
        rows = [[f'{event["sequence"]} · {event["operation"]}', event["status"]]
                for event in result.api_payload()["events"]]
        return 200, {"status": "Audit snapshot", "rows": rows,
                     "next": ["Next page", next_state] if result.next_cursor else None}

    if state == "unavailable":
        return 503, {"status": project_restore_preview(None)["status"], "rows": [], "next": None}
    current_state = (PREVIEW.binding, PREVIEW.phase) if state != "stale" else None
    view = project_restore_preview(PREVIEW, current_state=current_state)
    return (409 if state == "stale" else 200), {"status": view["status"], "rows": [list(item) for item in view["checks"].items()], "next": None}


def href(page, state=None):
    return "/" + page + ("?" + urlencode({"state": state}) if state else "")


def render_details(page, view):
    rows = "".join(f"<dt>{escape(label)}</dt><dd>{escape(value)}</dd>" for label, value in view["rows"])
    details = f"<dl>{rows}</dl>" if rows else ""
    link = view["next"]
    next_page = f'<a href="{href(page, link[1])}">{escape(link[0])}</a>' if link else ""
    return details + next_page


def document(mode, page, view, *, include_configuration=False):
    heading = LINKS[page]
    nav = "".join(f'<a href="{href(key)}"{ " aria-current=\"page\"" if key == page else ""}>{label}</a> '
                  for key, label in LINKS.items() if include_configuration or key != CONFIGURATION)
    if mode == "client":
        status = ""
        content = '<noscript><p>Enable JavaScript to view the management projection.</p></noscript>'
    else:
        status = escape(view["status"])
        content = render_details(page, view)
    script = f'<script src="/{mode}.js" defer></script>'
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width, initial-scale=1"><title>{heading} | Control Center</title>'
            f'<link rel="stylesheet" href="/common.css">{script}</head><body>'
            '<a class="skip-link" href="#main-content">Skip to main content</a>'
            f'<nav aria-label="Control Center">{nav}</nav>'
            f'<main id="main-content" tabindex="-1"><h1 tabindex="-1">{heading}</h1>'
            f'<section id="result" aria-label="{heading} status"><p role="status">{status}</p>'
            f'<div id="result-details">{content}</div></section></main></body></html>')


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, mode, config_path=None, **kwargs):
        self.mode = mode
        self.config_path = config_path if mode == "hybrid" else None
        super().__init__(*args, **kwargs)

    def log_message(self, format, *args):
        """Keep fixture request values out of logs."""

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/common.css" or url.path == f"/{self.mode}.js":
            name = url.path[1:]
            return self.respond(200, "text/css" if name.endswith(".css") else "text/javascript",
                                (ASSETS / name).read_bytes())
        route = url.path.strip("/").split("/")
        api = len(route) == 2 and route[0] == "api"
        page = route[-1] or "install"
        if (len(route) == 1 or api) and page == CONFIGURATION and self.config_path is not None:
            host, port = self.server.server_address
            allowed_hosts = {f"{host}:{port}"}
            if port == 80:
                allowed_hosts.add(host)
            supplied_hosts = self.headers.get_all("Host", [])
            if (url.scheme or url.netloc or len(supplied_hosts) != 1
                    or supplied_hosts[0] not in allowed_hosts):
                return self.respond(400, "text/plain", b"Invalid configuration request authority")
            report = check_config(self.config_path)
            if api:
                return self.respond(200, "application/json", canonical(report))
            view = {
                "status": "Configuration verified" if report["diagnostic"] is None else "Configuration unavailable",
                "rows": [["Diagnostic", report["diagnostic"]]] if report["diagnostic"] is not None else [],
                "next": ["Recheck configuration", "recheck"],
            }
            return self.respond(200, "text/html", document(
                self.mode, page, view, include_configuration=True,
            ).encode())
        if (len(route) != 1 and not api) or page not in PAGES:
            return self.respond(404, "text/plain", b"Unknown workflow")
        state = parse_qs(url.query).get("state", ["current"])[0]
        code, view = projection(page, state)
        if api:
            return self.respond(code, "application/json", canonical(view))
        return self.respond(code if self.mode != "client" else 200, "text/html",
                            document(self.mode, page, view,
                                     include_configuration=self.config_path is not None).encode())

    def respond(self, code, content_type, body):
        self.send_response(code)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--config", type=Path, help="Fixed local configuration file for the hybrid shell")
    parser.add_argument("--json", action="store_true", help="Print the shared CLI and API projection")
    parser.add_argument("--page", choices=PAGES, default="install")
    parser.add_argument("--state", default="current")
    arguments = parser.parse_args()
    if arguments.config is not None and arguments.json:
        parser.error("--config cannot be combined with --json; use check_config.py")
    if arguments.config is not None and arguments.mode != "hybrid":
        parser.error("--config requires hybrid mode")
    if arguments.json:
        print(json.dumps(projection(arguments.page, arguments.state)[1], ensure_ascii=False))
        return
    handler = partial(Handler, mode=arguments.mode, config_path=arguments.config)
    with HTTPServer(("127.0.0.1", arguments.port), handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
