"""Exercise the production approval origin in a disposable Chromium profile."""
import fcntl
import json
import os
from pathlib import Path
import selectors
import stat
import subprocess
import time

ORIGIN = "http://localhost:38173"
BROWSERS = (Path("/usr/lib/chromium/chromium"), Path("/snap/bin/chromium"))
MAX_MESSAGE = 65536
APPROVAL_READY = r"""location.origin === "http://localhost:38173"
  && Boolean(document.getElementById("login") && document.getElementById("result"))"""
APPROVAL_VISIT = r"""(async () => {
  if (location.origin !== "http://localhost:38173" || !document.getElementById("login")) return "waiting";
  const response = await fetch("/login/begin", {
    method: "POST", credentials: "same-origin", cache: "no-store",
    headers: {"Content-Type": "application/x-www-form-urlencoded"},
    body: new URLSearchParams({subject: "writ-desktop-qualification-canary"})
  });
  if (!response.ok || response.headers.get("cache-control") !== "no-store") return "unverified";
  const state = await response.json();
  return typeof state.challenge_id === "string" && typeof state.csrf === "string"
    ? "pre-authentication state created" : "unverified";
})()"""
LOGIN = r"""(() => {
  if (location.origin !== "http://localhost:38173") return false;
  const form = document.getElementById("login");
  if (!form || !document.getElementById("result")) return false;
  form.elements.subject.value = "writ-desktop-qualification-canary";
  form.requestSubmit();
  return true;
})()"""
PROTECTED_PAGE = r"""(async () => {
  if (location.origin !== "http://localhost:38173") return false;
  const response = await fetch("/revoke", {
    credentials: "same-origin", cache: "no-store", redirect: "error"
  });
  if (response.status !== 200 || response.headers.get("cache-control") !== "no-store") return false;
  const document = new DOMParser().parseFromString(await response.text(), "text/html");
  const page = document.querySelector("main#page[data-csrf]");
  return Boolean(page && page.querySelector("h1")?.textContent === "Revoke"
    && page.querySelector("p > span.str")?.textContent === "writ-desktop-qualification-canary"
    && page.querySelector('form input[name="operation"][value="revoke"]'));
})()"""
NO_SCRIPT_STATE = r"""(async () => {
  if (location.origin !== "http://localhost:38173") return false;
  if (document.cookie.split(";").some((cookie) => cookie.trim().startsWith("writ_session="))
      || localStorage.length || sessionStorage.length) return false;
  return (await indexedDB.databases()).length === 0 && (await caches.keys()).length === 0
    && (await navigator.serviceWorker.getRegistrations()).length === 0;
})()"""


def browser_program(*, reviewed_snap=False):
    for path in BROWSERS[-1:] if reviewed_snap else BROWSERS:
        try:
            info = path.resolve(strict=True).stat()
        except FileNotFoundError:
            continue
        if (stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
                and os.access(path, os.X_OK)):
            return path
    return None


def browser_profile_path(home, binary):
    root = "snap/chromium/common/chromium" if binary == BROWSERS[1] else ".config/chromium"
    return home / root


class BrowserPipe:
    """CDP inherited descriptors. The browser creates no debugging listener."""

    def __init__(self, read_fd, write_fd):
        self.read_fd = read_fd
        self.write_fd = write_fd
        self.buffer = bytearray()
        self.message_id = 0

    def command(self, method, params, *, session=None, timeout=8):
        self.message_id += 1
        request = {"id": self.message_id, "method": method, "params": params}
        if session:
            request["sessionId"] = session
        body = json.dumps(request, separators=(",", ":")).encode("utf-8") + b"\0"
        if len(body) > 4096 or os.write(self.write_fd, body) != len(body):
            raise ValueError("desktop browser request was not written")
        deadline = time.monotonic() + timeout
        with selectors.DefaultSelector() as wait:
            wait.register(self.read_fd, selectors.EVENT_READ)
            while time.monotonic() < deadline:
                message, separator, pending = self.buffer.partition(b"\0")
                if separator:
                    self.buffer = pending
                    response = json.loads(message)
                    if response.get("id") != self.message_id:
                        continue
                    if "error" in response:
                        raise ValueError("desktop browser refused a diagnostic command")
                    return response["result"]
                if len(self.buffer) > MAX_MESSAGE or not wait.select(max(0, deadline - time.monotonic())):
                    break
                chunk = os.read(self.read_fd, 4096)
                if not chunk:
                    break
                self.buffer.extend(chunk)
        raise TimeoutError("desktop browser diagnostic command did not complete")


def browser_pipes():
    """Allocate separate channels above Chromium's reserved descriptors 3 and 4."""
    channels = []
    for _ in range(2):
        read_fd, write_fd = os.pipe()
        try:
            channels.append(tuple(fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 5) for fd in (read_fd, write_fd)))
        finally:
            os.close(read_fd)
            os.close(write_fd)
    return (channels[0][0], channels[0][1], channels[1][0], channels[1][1])


def evaluate(pipe, session, expression, timeout=3):
    result = pipe.command("Runtime.evaluate", {
        "expression": expression, "awaitPromise": True, "returnByValue": True,
    }, session=session, timeout=timeout)
    return result["result"].get("value")


def approval_visit(pipe, *, authenticated=False):
    target = pipe.command("Target.createTarget", {"url": "about:blank"})["targetId"]
    session = pipe.command("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
    pipe.command("Target.activateTarget", {"targetId": target})
    pipe.command("Page.navigate", {"url": ORIGIN + "/"}, session=session)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        try:
            value = evaluate(pipe, session, APPROVAL_READY if authenticated else APPROVAL_VISIT)
        except ValueError:
            # Navigation can invalidate the execution context during startup.
            time.sleep(0.2)
            continue
        if authenticated:
            if value is True:
                return session
        else:
            if value == "pre-authentication state created":
                return session
            if value != "waiting":
                break
        time.sleep(0.2)
    raise ValueError("desktop browser could not prepare the production approval page")


def authenticate(pipe, session):
    """Drive the production page's login, using only its native WebAuthn path."""
    if evaluate(pipe, session, LOGIN) is not True:
        raise ValueError("synthetic sign-in form unavailable")
    deadline = time.monotonic() + 65
    while time.monotonic() < deadline:
        result = evaluate(pipe, session, 'document.getElementById("result")?.textContent')
        if result == "signed in":
            return (evaluate(pipe, session, PROTECTED_PAGE) is True
                    and evaluate(pipe, session, NO_SCRIPT_STATE) is True)
        if result:
            break
        time.sleep(0.25)
    return False


def run_browser(*, authenticated=False, report=None):
    binary = browser_program(reviewed_snap=authenticated)
    if binary is None:
        raise ValueError("reviewed Chromium installation is unavailable")
    home = Path("/home/writ-human")
    info = home.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or home.resolve(strict=True) != home or info.st_mode & 0o077):
        raise ValueError("desktop browser must use the designated private home")
    profile = browser_profile_path(home, binary)
    parent = profile.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if parent.resolve(strict=True) != parent or parent.stat().st_uid != info.st_uid:
        raise ValueError("desktop browser profile parent is unverified")
    profile.mkdir(mode=0o700)
    options = []
    environment = None
    if authenticated:
        if report is None:
            raise ValueError("authenticated browser needs the designated observer")
        temporary = profile / ".qualification-tmp"
        temporary.mkdir(mode=0o700)
        cache = profile / ".qualification-cache"
        cache.mkdir(mode=0o700)
        options.extend((f"--disk-cache-dir={cache}", "--no-proxy-server"))
        environment = {
            key: os.environ[key]
            for key in ("HOME", "USER", "LOGNAME", "LANG", "DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
                        "DBUS_SESSION_BUS_ADDRESS")
            if key in os.environ
        }
        environment.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", TMPDIR=str(temporary), XDG_CACHE_HOME=str(cache))
    requests_in, requests_out, responses_in, responses_out = browser_pipes()
    browser = None
    try:
        # This worker runs independently and owns the descriptor table.
        os.dup2(requests_in, 3, inheritable=True)
        os.dup2(responses_out, 4, inheritable=True)
        try:
            browser = subprocess.Popen(
                [binary, "--remote-debugging-pipe", f"--user-data-dir={profile}",
                 *options,
                 "--no-first-run", "--no-default-browser-check", "--disable-background-networking",
                 "--disable-sync", "about:blank"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                pass_fds=(3, 4), env=environment,
            )
        finally:
            os.close(3)
            os.close(4)
            os.close(requests_in)
            os.close(responses_out)
        pipe = BrowserPipe(responses_in, requests_out)
        session = approval_visit(pipe, authenticated=authenticated)
        if authenticated:
            report("authenticated and script storage empty" if authenticate(pipe, session) else "unverified")
        # Keep the genuine profile and its active browser alive for collection.
        browser.wait(timeout=200)
    finally:
        os.close(requests_out)
        os.close(responses_in)
        if browser is not None and browser.poll() is None:
            browser.terminate()
            try:
                browser.wait(timeout=5)
            except subprocess.TimeoutExpired:
                browser.kill()
                browser.wait(timeout=5)
