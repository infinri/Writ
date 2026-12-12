"""Check rendered TLS management responses using Chromium and pinned axe-core."""

import argparse
from contextlib import ExitStack, redirect_stdout
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import secrets
import stat
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from benchmark_ui import Browser, start_process
from check_accessibility import load_axe, scan_themes
from test_browser_management import BrowserTest, DELIVERY, browser as management


class Capture(BrowserTest):
    def observe_page(self, method, path, status, payload):
        # Keep disposable session data in memory. Store only route names and findings.
        key = f"{method} {path} ({status})"
        self.pages.setdefault(key, payload)


class Readback(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == self.server.page_path:
            content, mime = self.server.page, "text/html; charset=utf-8"
        elif self.path == "/common.css":
            content, mime = self.server.css, "text/css"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)


def expand_forms(browser):
    """Tab to each task disclosure, expand with Enter, then reach its submit button."""
    expected = browser.script("return Array.from(document.querySelectorAll('details form'), f => f.action)")
    reached = []
    # Count a full potential tab cycle including hidden fields and browser chrome.
    bound = browser.script("return document.querySelectorAll('summary,input,select,textarea,button,a').length + 10")
    for _ in range(bound):
        browser.press_keys("\ue004")
        state = browser.script("""
            const e = document.activeElement;
            return {summary: e.matches('details:not([open]) > summary') &&
                             Boolean(e.parentNode.querySelector('form')),
                    submit: e.matches('button[type=submit],button:not([type]),input[type=submit]') &&
                            e.closest('details') ? e.form.action : null};
        """)
        if state["summary"]:
            browser.press_keys("\ue007")
        if state["submit"]:
            reached.append(state["submit"])
            if sorted(reached) == sorted(expected):
                break
    if not expected or sorted(reached) != sorted(expected):
        raise ValueError("Keyboard could not reach every disclosed task's submit control")
    return len(reached)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--integrity", required=True)
    parser.add_argument("--driver", default="chromedriver")
    parser.add_argument("--binary", default="/usr/bin/chromium")
    parser.add_argument("--owner-screens", type=Path, help="private captures from the same build’s paired owner exercises")
    args = parser.parse_args()
    axe = load_axe(args.archive, args.integrity)
    case = Capture("test_issuer_identity_and_origin_order_browser_access")
    case.pages = {}
    with redirect_stdout(sys.stderr):
        result = unittest.TextTestRunner().run(case)
    if result.skipped or not result.wasSuccessful():
        raise SystemExit("TLS management exercise requires the installed management executable")
    if args.owner_screens:
        directory = args.owner_screens
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("expected private owner screen directory")
        for path in sorted(directory.glob("*.html")):
            route, phase = path.stem.rsplit("-", 1)
            info = path.lstat()
            if (route not in management.FORMS or phase not in {"read", "review", "receipt"}
                    or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 1024 * 1024):
                raise ValueError("unexpected owner screen capture")
            prefix = "apply" if phase == "receipt" else "view"
            case.pages[f"OWNER /{prefix}/{route} (200)"] = path.read_bytes()
    report = {}
    failed = False
    with ExitStack() as stack:
        tmp = Path(stack.enter_context(TemporaryDirectory()))
        _, port = stack.enter_context(start_process([args.driver], "--port={}"))
        browser = Browser(port, args.binary, str(tmp / "profile"))
        stack.callback(browser.close)
        server = stack.enter_context(HTTPServer(("127.0.0.1", 0), Readback))
        server.page_path = "/" + secrets.token_urlsafe(32)
        server.css = (DELIVERY / "m9/ui_assets/common.css").read_bytes()
        Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        for key, page in case.pages.items():
            server.page = page
            browser.navigate(f"http://127.0.0.1:{server.server_port}{server.page_path}")
            row = {}
            if key == "GET / (200)":
                offered = browser.script("return Array.from(document.querySelectorAll('form[action^=\"/view/\"]'), f => f.getAttribute('action').slice(6))")
                if set(offered) != set(management.FORMS):
                    raise ValueError("Overview and installed workflow inventory differ")
                row["keyboard_reachable_task_forms"] = expand_forms(browser)
                missing = browser.script("""
                    return Array.from(document.querySelectorAll('a[href^="#"]'), a => a.hash.slice(1))
                                .filter(id => !document.getElementById(id));
                """)
                if missing:
                    raise ValueError(f"Missing navigation targets: {missing}")
            # Include the contents of disclosures in layout and accessibility checks.
            browser.script("document.querySelectorAll('details').forEach(e => e.open = true)")
            overflow = []
            for width in (360, 768, 1280):
                browser.cdp("Emulation.setDeviceMetricsOverride", width=width, height=800,
                            deviceScaleFactor=1, mobile=False)
                if browser.script("return document.documentElement.scrollWidth > document.documentElement.clientWidth"):
                    overflow.append(width)
            themes = {}
            scan_themes(browser, axe, themes, key)
            row.update(overflow=overflow, themes={mode: {k: r[k] for k in ("violations", "incomplete")}
                                                 for mode, r in themes[key].items()})
            failed |= bool(overflow) or any(v["impact"] in ("critical","serious")
                                            for r in themes[key].values() for v in r["violations"])
            report[key] = row
        positive = {key.split(" ")[1].removeprefix("/view/") for key in report
                    if " /view/" in key and key.endswith("(200)")}
        print(json.dumps({"browser": browser.version, "axe_integrity": args.integrity,
                          "task_result_pages_without_positive_capture": sorted(management.FORMS.keys() - positive),
                          "css_sha256": sha256(server.css).hexdigest(), "screens": report}, indent=2))
    return int(failed or bool(management.FORMS.keys() - positive))


if __name__ == "__main__":
    raise SystemExit(main())
