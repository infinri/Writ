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
OVERVIEW = "overview"
DIAGNOSTICS = "diagnostics"
CONFIGURATION = "configuration"
BACKUP = "backup"
STAGING = "staging"
LINKS = {OVERVIEW: "Operations overview", "install": "Install and update", "audit": "Operations audit", "restore": "Restore preview",
         CONFIGURATION: "Configuration", BACKUP: "Verify backup", STAGING: "Verify restore staging"}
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
    download = ('<p><a href="/api/diagnostics" download="writ-diagnostics.json">Download redacted diagnostics</a></p>'
                if page == OVERVIEW else "")
    return details + next_page + download


def document(mode, page, view, *, operational_pages=()):
    heading = LINKS[page]
    nav = "".join(f'<a href="{href(key)}"{ " aria-current=\"page\"" if key == page else ""}>{label}</a> '
                  for key, label in LINKS.items() if key in PAGES or key in operational_pages)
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


def configured_reports(config_path, backup_check, staging_check):
    reports = {}
    if config_path is not None:
        reports["Configuration"] = check_config(config_path)
    if backup_check is not None:
        reports["Backup"] = backup_check.check()
    if staging_check is not None:
        reports["Restore staging"] = staging_check()
    if not reports:
        raise ValueError("operations report requires at least one configured check")
    return reports


def diagnostics_bundle(config_path, backup_check, staging_check):
    """Export only fixed status fields emitted by the installed offline checks."""
    reports = configured_reports(config_path, backup_check, staging_check)
    checks = {}
    for name, report in reports.items():
        if name == "Restore staging":
            status = report["status"]
            if status not in ("Backup staged", "Restore status unavailable", "Staged database integrity check failed"):
                status = "Restore status unavailable"
            details = report.get("checks", {})
            checks[name] = {"status": status, "checks": {
                key: details[key] for key in ("Backup manifest integrity", "Store consistency", "Audit continuity",
                                               "SQLite integrity and foreign keys")
                if details.get(key) in ("Verified", "Pending", "Passed", "Failed")
            }}
        else:
            # These checks expose stable error codes generated by the validators.
            # Keep the export closed even if a validator later gains free-text details.
            permitted = {
                "Configuration": ("invalid-config-size", "invalid-config-json", "invalid-config-fields",
                                  "unsupported-config-contract", "overlapping-managed-directories",
                                  "invalid-backup-retention", "duplicate-config-field", "invalid-managed-directory",
                                  "config-not-regular-file", "config-unreadable"),
                "Backup": ("archive-missing", "durability-unconfirmed", "archive-conflict", "archive-unreadable"),
            }
            code = report.get("diagnostic")
            if report["status"] == "verified" and code is None:
                checks[name] = {"status": "verified"}
            else:
                checks[name] = {"status": "unavailable", "diagnostic": code if code in permitted[name] else "unavailable"}
    return {"contract": "writ-offline-diagnostics/1", "checks": checks}


def operations_overview(config_path, backup_check, staging_check):
    reports = configured_reports(config_path, backup_check, staging_check)
    checks = {name: report["status"] for name, report in reports.items()}
    passed = all(value in ("verified", "Backup staged") for value in checks.values())
    return {"contract": "writ-m9-offline-operations-overview/1",
            "status": "Configured checks passed" if passed else "Some configured checks are unavailable",
            "checks": checks}


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, mode, config_path=None, backup_check=None, staging_check=None, **kwargs):
        self.mode = mode
        self.config_path = config_path if mode == "hybrid" else None
        self.backup_check = backup_check if mode == "hybrid" else None
        self.staging_check = staging_check if mode == "hybrid" else None
        self.operational_pages = {
            page for page, enabled in (
                (CONFIGURATION, self.config_path is not None), (BACKUP, self.backup_check is not None),
                (STAGING, self.staging_check is not None),
            ) if enabled
        }
        if self.operational_pages:
            self.operational_pages.add(OVERVIEW)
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
        page = route[-1] or (OVERVIEW if self.operational_pages else "install")
        download = api and page == DIAGNOSTICS and OVERVIEW in self.operational_pages
        if download or ((len(route) == 1 or api) and page in self.operational_pages):
            host, port = self.server.server_address
            allowed_hosts = {f"{host}:{port}"}
            if port == 80:
                allowed_hosts.add(host)
            supplied_hosts = self.headers.get_all("Host", [])
            if (url.scheme or url.netloc or len(supplied_hosts) != 1
                    or supplied_hosts[0] not in allowed_hosts):
                return self.respond(400, "text/plain", f"Invalid {page} request authority".encode())
            if download:
                bundle = diagnostics_bundle(self.config_path, self.backup_check, self.staging_check)
                return self.respond(200, "application/json", canonical(bundle), attachment=True)
            if page in (OVERVIEW, STAGING):
                report = (operations_overview(self.config_path, self.backup_check, self.staging_check)
                          if page == OVERVIEW else self.staging_check())
                view = {"status": report["status"], "rows": list(report["checks"].items()),
                        "next": [f"Recheck {page}", "recheck"]}
            else:
                if page == CONFIGURATION:
                    report = check_config(self.config_path)
                    label = "Configuration"
                else:
                    report = self.backup_check.check()
                    label = "Backup"
                view = {
                    "status": f"{label} {report['status']}",
                    "rows": [["Diagnostic", report["diagnostic"]]] if report["diagnostic"] is not None else [],
                    "next": [f"Recheck {label.lower()}", "recheck"],
                }
            if api:
                return self.respond(200, "application/json", canonical(report))
            return self.respond(200, "text/html", document(
                self.mode, page, view, operational_pages=self.operational_pages,
            ).encode())
        if (len(route) != 1 and not api) or page not in PAGES:
            return self.respond(404, "text/plain", b"Unknown workflow")
        state = parse_qs(url.query).get("state", ["current"])[0]
        code, view = projection(page, state)
        if api:
            return self.respond(code, "application/json", canonical(view))
        return self.respond(code if self.mode != "client" else 200, "text/html",
                            document(self.mode, page, view,
                                     operational_pages=self.operational_pages).encode())

    def respond(self, code, content_type, body, *, attachment=False):
        self.send_response(code)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        if attachment:
            self.send_header("Content-Disposition", 'attachment; filename="writ-diagnostics.json"')
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--config", type=Path, help="Fixed local configuration file for the hybrid shell")
    parser.add_argument("--backup", type=Path, nargs=2, metavar=("ARCHIVE", "BINDING"),
                        help="Fixed private archive and independent binding for the hybrid shell")
    parser.add_argument("--staging", nargs=4, metavar=("FILE", "TENANT", "PROJECT", "TARGET"),
                        help="Verify this existing stage against --backup and an exact destination")
    parser.add_argument("--json", action="store_true", help="Print the shared CLI and API projection")
    parser.add_argument("--page", choices=(*PAGES, OVERVIEW, DIAGNOSTICS), default="install")
    parser.add_argument("--state", default="current")
    parser.add_argument("--verify-stores", action="store_true", help="Verify both bound staged SQLite images")
    arguments = parser.parse_args()
    if arguments.verify_stores and not arguments.staging:
        parser.error("--verify-stores requires --staging")
    offline_report = arguments.page in (OVERVIEW, DIAGNOSTICS)
    if arguments.page == DIAGNOSTICS and not arguments.json:
        parser.error("use --json to export diagnostics")
    if offline_report and (arguments.mode != "hybrid" or not (arguments.config or arguments.backup)):
        parser.error("offline report requires hybrid mode and configured checks")
    if arguments.config is not None and arguments.json and not offline_report:
        parser.error("--config cannot be combined with --json; use check_config.py")
    if arguments.config is not None and arguments.mode != "hybrid":
        parser.error("--config requires hybrid mode")
    if arguments.backup and arguments.json and not offline_report:
        parser.error("--backup cannot be combined with --json; use check_backup.py")
    if arguments.staging and not arguments.backup:
        parser.error("--staging requires --backup")
    if arguments.json and not offline_report:
        print(json.dumps(projection(arguments.page, arguments.state)[1], ensure_ascii=False))
        return
    staging_check = None
    backup_check = None
    if arguments.backup:
        if arguments.mode != "hybrid":
            parser.error("--backup requires hybrid mode")
        from check_backup import BackupCheck

        try:
            backup_check = BackupCheck.load(*arguments.backup)
        except (OSError, ValueError):
            parser.exit(2, "Invalid backup binding\n")
    if arguments.staging:
        from stage_restore import check_staging

        path, tenant, project, target = arguments.staging
        destination = Destination((tenant, project), target, backup_check.target_schema_epoch)
        staging_check = partial(check_staging, backup_check, destination, Path(path), verify_stores=arguments.verify_stores)
    if arguments.json:
        if arguments.page == DIAGNOSTICS:
            print(canonical(diagnostics_bundle(arguments.config, backup_check, staging_check)).decode("ascii"), end="")
            return 0
        report = operations_overview(arguments.config, backup_check, staging_check)
        print(canonical(report).decode("ascii"), end="")
        return int(report["status"] != "Configured checks passed")
    handler = partial(Handler, mode=arguments.mode, config_path=arguments.config,
                      backup_check=backup_check, staging_check=staging_check)
    with HTTPServer(("127.0.0.1", arguments.port), handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())
