"""One-shot owner-console registration for a disposable qualification ledger."""

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import selectors
import signal
import stat
import subprocess
import sys
import time

from desktop_enrollment import (
    PROGRAM, RECEIPT, enrollment_context, publish_enrollment, seed_binding, verify_enrollment_helper,
)
from desktop_fixture import bound_enrollment_device, browser_installation, guard

ORIGIN = "http://localhost:38173"
HOST = "localhost:38173"
CONFIG = Path("/etc/writ/service.json")
LEDGER = Path("/var/lib/writ/ledger/ledger.db")
UNITS = ("writ-approval.socket", "writ-admin.socket", "writ-host.socket", "writ.service")
MAX_REPLY = 32_768
CEREMONY_SECONDS = 120
PAGE = b"""<!doctype html><html lang="en"><meta charset="utf-8">
<title>Writ desktop qualification</title><h1>Register the disposable test credential</h1>
<form id="bootstrap"><label>Guest console code
<input id="code" type="password" required autocomplete="off"></label>
<button type="submit">Register</button></form><output id="result"></output>
<script src="/bootstrap.js" defer></script></html>
"""
SCRIPT = rb"""
const form = document.getElementById("bootstrap");
const result = document.getElementById("result");
const decode = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), c => c.charCodeAt(0));
const encode = (bytes) => btoa(Array.from(new Uint8Array(bytes), c => String.fromCharCode(c)).join(""))
  .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
form.addEventListener("submit", async event => {
  event.preventDefault();
  const input = document.getElementById("code");
  const authorization = input.value;
  input.value = "";
  form.hidden = true;
  result.textContent = "Waiting for the test authenticator.";
  const request = (path, body) => fetch(path, {
    method: "POST", credentials: "omit", cache: "no-store", redirect: "error",
    headers: {"X-Writ-Desktop-Bootstrap": authorization, "Content-Type": "application/json"}, body,
  });
  try {
    const begun = await request("/begin", "{}");
    if (!begun.ok) throw new Error();
    const {publicKey} = await begun.json();
    publicKey.challenge = decode(publicKey.challenge);
    publicKey.user.id = decode(publicKey.user.id);
    for (const credential of publicKey.excludeCredentials || []) credential.id = decode(credential.id);
    publicKey.authenticatorSelection = {...publicKey.authenticatorSelection, authenticatorAttachment: "cross-platform"};
    const created = await navigator.credentials.create({publicKey});
    if (!created || created.authenticatorAttachment !== "cross-platform"
        || !created.response.getTransports().includes("usb")) throw new Error();
    const credential = JSON.stringify({id: created.id, rawId: encode(created.rawId), type: created.type,
      extensions: {}, response: {
        attestationObject: encode(created.response.attestationObject),
        clientDataJSON: encode(created.response.clientDataJSON),
      }});
    const finished = await request("/finish", JSON.stringify({credential}));
    if (!finished.ok) throw new Error();
    result.textContent = "Disposable test credential enrolled.";
  } catch {
    result.textContent = "Enrollment was unverified. Check the guest operator console.";
  }
});
"""




def preflight(expected):
    guard()
    verify_enrollment_helper(expected)
    browser_installation()
    owner = pwd.getpwnam("writ")
    desktop = pwd.getpwnam("writ-human")
    if not owner.pw_uid or not desktop.pw_uid or owner.pw_uid == desktop.pw_uid:
        raise ValueError("unexpected service or desktop identity")
    fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022):
            raise ValueError("unprotected service configuration")
        raw = source.read(65_537)
    if len(raw) > 65_536:
        raise ValueError("service configuration exceeds its bound")
    config = json.loads(raw)
    if (config["contract"] != "writ-service-config/1"
            or config["service"] != {"uid": owner.pw_uid, "gid": owner.pw_gid}
            or config["identities"]["desktop_uids"] != [desktop.pw_uid]
            or config["ledger"] != str(LEDGER)
            or config["approval"] != {"port": 38173, "channel": "approval-listener", "subject_issuer": "writ-local"}):
        raise ValueError("unexpected service identity or bootstrap binding")
    ledger_meta = LEDGER.lstat()
    if (not stat.S_ISREG(ledger_meta.st_mode) or ledger_meta.st_uid != owner.pw_uid
            or ledger_meta.st_nlink != 1 or ledger_meta.st_mode & 0o077 or LEDGER.resolve(strict=True) != LEDGER):
        raise ValueError("unprotected targeted ledger")
    for unit in UNITS:
        info = subprocess.run(
            ["/usr/bin/systemctl", "show", unit, "--property=LoadState,ActiveState"],
            check=True, capture_output=True, timeout=5,
        ).stdout.splitlines()
        if sorted(info) != [b"ActiveState=inactive", b"LoadState=loaded"]:
            raise ValueError("stop all activation sockets and the Writ service before bootstrap")


def read_line(pipe, timeout):
    deadline = time.monotonic() + timeout
    data = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(pipe, selectors.EVENT_READ)
        while selector.select(max(0, deadline - time.monotonic())):
            chunk = os.read(pipe.fileno(), MAX_REPLY + 1 - len(data))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_REPLY:
                break
            if data.endswith(b"\n") and data.count(b"\n") == 1:
                return bytes(data[:-1])
            if time.monotonic() >= deadline:
                break
    raise ValueError("missing or malformed bootstrap helper output")


class BootstrapServer(HTTPServer):
    allow_reuse_address = False

    def __init__(self, address, code):
        super().__init__(address, BootstrapRequest)
        self.timeout = 0.25
        self.helper = None
        self.options = None
        self.code = code
        self.phase = "begin"

    def finish(self, raw):
        self.phase = "failed"
        try:
            payload = json.loads(raw)
            if (type(payload) is not dict or set(payload) != {"credential"}
                    or type(payload["credential"]) is not str):
                return False
            response = json.dumps(payload, separators=(",", ":")).encode("ascii") + b"\n"
            if len(response) > MAX_REPLY:
                return False
            self.helper.stdin.write(response)
            self.helper.stdin.close()
            if read_line(self.helper.stdout, 8) != b"enrolled" or self.helper.wait(timeout=5) != 0:
                return False
        except (OSError, ValueError, subprocess.SubprocessError):
            return False
        self.phase = "enrolled"
        return True

    def handle_error(self, _request, _address):
        # Never emit browser input, headers, attestation, or tracebacks in qualification output.
        pass


class BootstrapRequest(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def log_message(self, *_args):
        pass

    def reply(self, status, body=b"", kind="text/plain; charset=utf-8"):
        self.send_response_only(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; connect-src 'self'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get_all("Host") != [HOST]:
            self.reply(421)
        elif self.path == "/":
            self.reply(200, PAGE, "text/html; charset=utf-8")
        elif self.path == "/bootstrap.js":
            self.reply(200, SCRIPT, "application/javascript; charset=utf-8")
        else:
            self.reply(404)

    def do_POST(self):
        codes = self.headers.get_all("X-Writ-Desktop-Bootstrap")
        if (self.headers.get_all("Host") != [HOST] or self.headers.get_all("Origin") != [ORIGIN]
                or self.headers.get_all("Sec-Fetch-Site") != ["same-origin"]
                or codes is None or len(codes) != 1 or not codes[0].isascii()
                or not secrets.compare_digest(codes[0], self.server.code)):
            self.reply(403)
            return
        lengths = self.headers.get_all("Content-Length")
        if (self.headers.get_all("Transfer-Encoding") is not None
                or self.headers.get_all("Content-Type") != ["application/json"]
                or lengths is None or len(lengths) != 1 or re.fullmatch("[0-9]{1,5}", lengths[0]) is None
                or not 0 < int(lengths[0]) < MAX_REPLY):
            self.reply(400)
            return
        length = int(lengths[0])
        raw = self.rfile.read(length)
        if len(raw) != length:
            self.reply(400)
            return
        if self.path == "/begin" and self.server.phase == "begin" and raw == b"{}":
            self.server.phase = "finish"
            self.reply(200, self.server.options, "application/json")
        elif self.path == "/finish" and self.server.phase == "finish":
            self.reply(200 if self.server.finish(raw) else 403)
        else:
            self.reply(403)


class CeremonyExpired(BaseException):
    """Propagate past the synchronous HTTP server's per-request error handling."""


def expire_ceremony(_signum, _frame):
    raise CeremonyExpired


def serve_ceremony(browser, code):
    previous = signal.signal(signal.SIGALRM, expire_ceremony)
    try:
        signal.setitimer(signal.ITIMER_REAL, CEREMONY_SECONDS)
        print(f"Open {ORIGIN}/ in the disposable human browser. Console code: {code}", flush=True)
        while browser.phase in {"begin", "finish"}:
            browser.handle_request()
        if browser.phase != "enrolled":
            raise ValueError("synthetic desktop enrollment did not complete")
    except CeremonyExpired:
        raise ValueError("synthetic desktop enrollment expired") from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def run(expected):
    preflight(expected)
    if os.path.lexists(RECEIPT):
        raise ValueError("desktop enrollment already completed in this guest boot")
    binding = seed_binding()
    service_uid = pwd.getpwnam("writ").pw_uid
    context = enrollment_context(binding, browser_installation(), bound_enrollment_device(), service_uid)
    code = secrets.token_urlsafe(24)
    with BootstrapServer(("127.0.0.1", 38173), code) as browser, subprocess.Popen(
             ["/usr/sbin/runuser", "-u", "writ", "--", PROGRAM],
             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd="/",
             env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"}, start_new_session=True,
         ) as helper:
        try:
            options = read_line(helper.stdout, 8)
            parsed = json.loads(options)
            if type(parsed) is not dict or type(parsed.get("publicKey")) is not dict:
                raise ValueError("unexpected production verifier options")
            browser.helper = helper
            browser.options = options
            serve_ceremony(browser, code)
        finally:
            if helper.poll() is None:
                if not helper.stdin.closed:
                    helper.stdin.close()
                try:
                    helper.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(helper.pid, signal.SIGKILL)
                    helper.wait(timeout=5)
    if helper.returncode != 0:
        raise ValueError("desktop bootstrap helper did not exit successfully")
    preflight(expected)
    after = enrollment_context(seed_binding(), browser_installation(), bound_enrollment_device(), service_uid)
    if after != context:
        raise ValueError("desktop enrollment inputs changed during the ceremony")
    publish_enrollment(context, expected)
    print("Disposable desktop credential enrolled.")


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("reviewed_helper_sha256")
    digest = args.parse_args().reviewed_helper_sha256
    if not re.fullmatch(r"[a-f0-9]{64}", digest) or not sys.stdin.isatty() or not sys.stdout.isatty():
        sys.exit("run from the designated guest owner console with the reviewed binary digest")
    try:
        run(digest)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        sys.exit("desktop bootstrap unavailable or unverified. Preserve the guest and inspect the approved inputs.")
