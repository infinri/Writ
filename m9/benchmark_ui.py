"""Run the three offline UI prototypes in local headless Chromium via WebDriver."""

from contextlib import contextmanager
from http.client import HTTPConnection
import argparse
from hashlib import sha256
from io import BytesIO
import json
from math import ceil
import os
from pathlib import Path
import platform
import socket
import statistics
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from ui_comparison import ASSETS, MODES, projection


ROOT = Path(__file__).parent
WAIT_SECONDS = 15
RSS_SAMPLE_SECONDS = 0.02
SHARED_SOURCES = ("backup_fixture.py", "check_config.py", "install_fixture.py", "operations_fixture.py",
                  "restore_preview.py", "restore_workflow.py", "ui_comparison.py")
HYBRID_SOURCES = ("check_backup.py", "durable_backup.py", "durable_restore.py", "stage_restore.py")


def request(port, method, path, payload=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=WAIT_SECONDS)
    try:
        connection.request(method, path, json.dumps(payload) if payload is not None else None,
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        body = response.read()
        if response.status >= 400:
            raise RuntimeError(f"WebDriver HTTP {response.status}: {body.decode()}")
        return json.loads(body)["value"]
    finally:
        connection.close()


def wait_for(check):
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        try:
            result = check()
            if result:
                return result
        except OSError:
            pass
        time.sleep(0.01)
    raise RuntimeError("timed out waiting for local prototype")


@contextmanager
def start_process(command, port_arg, port=None):
    if port is None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
    process = subprocess.Popen([*command, port_arg.format(port)], stdout=subprocess.DEVNULL)
    try:
        def listening():
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True

        wait_for(listening)
        yield process.pid, port
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def rss_bytes(pid):
    """Sum resident pages across a process tree, including shared pages per process."""
    try:
        root = Path(f"/proc/{pid}")
        children = (root / "task" / str(pid) / "children").read_text().split()
        resident = int((root / "statm").read_text().split()[1])
    except (FileNotFoundError, ProcessLookupError):
        return 0
    return resident * os.sysconf("SC_PAGE_SIZE") + sum(rss_bytes(child) for child in children)


def browser_tree_bytes(driver):
    # ChromeDriver can launch Chromium from a session worker thread.
    browser_roots = set()
    for path in Path(f"/proc/{driver}/task").glob("*/children"):
        try:
            browser_roots.update(path.read_text().split())
        except (FileNotFoundError, ProcessLookupError):
            continue
    return sum(rss_bytes(pid) for pid in browser_roots)


@contextmanager
def sample_peak_rss(host, driver):
    """Sample the fixture host and ChromeDriver's descendants through the timed workflow."""
    stopped = Event()
    peaks = {"fixture_bytes": 0, "browser_tree_bytes": 0, "sample_count": 0}

    def observe():
        peaks["fixture_bytes"] = max(peaks["fixture_bytes"], rss_bytes(host))
        peaks["browser_tree_bytes"] = max(peaks["browser_tree_bytes"], browser_tree_bytes(driver))
        peaks["sample_count"] += 1

    def sample():
        while not stopped.is_set():
            observe()
            stopped.wait(RSS_SAMPLE_SECONDS)

    thread = Thread(target=sample)
    thread.start()
    try:
        yield peaks
    finally:
        stopped.set()
        thread.join()
        observe()


class Browser:
    def __init__(self, driver_port, binary, profile):
        self.port = driver_port
        config = {"args": [
            "--headless", "--disable-background-networking", "--disable-component-update",
            "--disable-sync", "--no-first-run", "--no-proxy-server", f"--user-data-dir={profile}",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
        ]}
        if binary:
            config["binary"] = binary
        session = request(driver_port, "POST", "/session",
                          {"capabilities": {"alwaysMatch": {"browserName": "chrome", "goog:chromeOptions": config}}})
        self.session = session["sessionId"]
        self.version = session["capabilities"]["browserVersion"]
        self.pid = session["capabilities"]["goog:processID"]

    def call(self, path, payload=None, method="POST"):
        return request(self.port, method, f"/session/{self.session}{path}", payload)

    def script(self, script):
        return self.call("/execute/sync", {"script": script, "args": []})

    def cdp(self, command, **params):
        return self.call("/goog/cdp/execute", {"cmd": command, "params": params})

    def navigate(self, url):
        self.call("/url", {"url": url})

    def press_keys(self, *keys):
        self.call("/actions", {"actions": [{
            "type": "key", "id": "keyboard", "actions": [
                {"type": event, "value": key}
                for key in keys
                for event in ("keyDown", "keyUp")
            ],
        }]})

    def close(self):
        self.call("", method="DELETE")


def assert_view(browser, page, state):
    expected = projection(page, state)[1]
    view = wait_for(lambda: browser.script("""
        const status = document.querySelector("#result [role=status]");
        if (!status?.textContent) return null;
        return {
            status: status.textContent,
            rows: Array.from(document.querySelectorAll("#result dt"),
                item => [item.textContent, item.nextElementSibling.textContent])
        };
    """))
    if view != {key: expected[key] for key in ("status", "rows")}:
        raise RuntimeError(f"rendered {page}/{state} differs from shared CLI projection")
    if browser.script("""
        return performance.getEntriesByType('resource').some(
            entry => new URL(entry.name).origin !== location.origin
        );
    """):
        raise RuntimeError("cross-origin asset request")


def hybrid_navigation_checks(browser, origin):
    browser.navigate(f"{origin}/audit")
    assert_view(browser, "audit", "current")
    # Hold the response while activating the same control twice.
    browser.script("""
        const nativeFetch = window.fetch.bind(window);
        const link = document.querySelector('#result a');
        window.auditRequestCount = 0;
        window.priorHistoryLength = history.length;
        window.fetch = (...args) => new Promise(resolve => {
            window.auditRequestCount++;
            window.finishAuditRequest = () => resolve(nativeFetch(...args));
        });
        link.click();
        link.click();
    """)
    if not browser.script("""
        return window.auditRequestCount === 1
            && document.querySelector('#result-details').getAttribute('aria-busy') === 'true'
            && !document.querySelector('[role=status]').hasAttribute('aria-busy');
    """):
        raise RuntimeError("repeated hybrid activation duplicated the pending navigation")
    browser.script("window.finishAuditRequest()")
    wait_for(lambda: browser.script("return location.search === '?state=next'"))
    assert_view(browser, "audit", "next")
    if not browser.script("""
        return history.length === window.priorHistoryLength + 1
            && !document.querySelector('#result-details').hasAttribute('aria-busy')
            && document.activeElement.tagName === 'H1';
    """):
        raise RuntimeError("hybrid update lost its history, busy state or focus")

    browser.navigate(f"{origin}/audit")
    assert_view(browser, "audit", "current")
    browser.script("""
        const nativeFetch = window.fetch.bind(window);
        const link = document.querySelector('#result a');
        window.fetch = (...args) => new Promise(resolve => {
            window.finishAuditRequest = () => resolve(nativeFetch(...args));
        });
        link.focus();
        link.click();
        document.querySelector('nav a').focus();
        window.finishAuditRequest();
    """)
    wait_for(lambda: browser.script("return location.search === '?state=next'"))
    assert_view(browser, "audit", "next")
    if not browser.script("return document.activeElement === document.querySelector('nav a')"):
        raise RuntimeError("hybrid update moved focus after the active control changed")

    browser.navigate(f"{origin}/audit")
    assert_view(browser, "audit", "current")
    browser.script("""
        const nativeFetch = window.fetch.bind(window);
        // Simulate a response already queued to complete when Back is pressed.
        window.fetch = url => new Promise(resolve => {
            window.finishAuditRequest = () => nativeFetch(url).then(response => {
                resolve(response);
            });
        });
        history.pushState({}, '', '#main-content');
        document.querySelector('#result a').click();
        history.back();
    """)
    wait_for(lambda: browser.script("""
        return !location.hash && !document.querySelector('#result-details').hasAttribute('aria-busy');
    """))
    browser.call("/execute/async", {"script": """
        const done = arguments[arguments.length - 1];
        window.finishAuditRequest().then(() => {
            requestAnimationFrame(() => requestAnimationFrame(done));
        });
    """, "args": []})
    if browser.script("return Boolean(location.search)"):
        raise RuntimeError("hybrid response navigated after Back canceled its update")
    assert_view(browser, "audit", "current")

    browser.navigate(f"{origin}/audit")
    assert_view(browser, "audit", "current")
    browser.script("""
        window.originalDocument = document;
        window.fetch = async () => new Response(
            '<section id="result"><p role="status">Unexpected response</p>'
            + '<div id="result-details"></div></section>',
            {status: 401, headers: {'Content-Type': 'text/html'}}
        );
        document.querySelector('#result a').click();
    """)
    wait_for(lambda: browser.script("""
        return location.search === '?state=next' && document.readyState === 'complete'
            && !window.originalDocument;
    """))
    assert_view(browser, "audit", "next")


def browser_checks(browser, origin, mode):
    browser.navigate(f"{origin}/audit?state=next#main-content")
    assert_view(browser, "audit", "next")
    if not browser.script("return document.activeElement === document.querySelector('#main-content')"):
        raise RuntimeError(f"{mode} focus moved away from the requested main-content fragment")

    browser.navigate(f"{origin}/audit")
    assert_view(browser, "audit", "current")
    browser.script("window.skipStatus = document.querySelector('#result [role=status]')")
    browser.press_keys("\uE004")
    if not browser.script("""
        const link = document.querySelector('a.skip-link');
        return document.activeElement === link && link.getBoundingClientRect().width > 1
            && getComputedStyle(link).clipPath === 'none';
    """):
        raise RuntimeError(f"{mode} lacks a visible skip link on first Tab")
    browser.press_keys("\uE007")
    wait_for(lambda: browser.script("""
        return location.hash === '#main-content'
            && document.activeElement === document.querySelector('main#main-content');
    """))
    if not browser.script("return window.skipStatus === document.querySelector('#result [role=status]')"):
        raise RuntimeError(f"{mode} skip link unexpectedly reloaded the page")
    browser.press_keys("\uE004")
    if not browser.script("return document.activeElement === document.querySelector('#result a')"):
        raise RuntimeError(f"{mode} skip link did not advance tab order past navigation")

    for page, state in (("install", "conflict"), ("install", "rollback"), ("restore", "stale"),
                        ("restore", "unavailable"), ("audit", "changed")):
        browser.navigate(f"{origin}/{page}?state={state}")
        assert_view(browser, page, state)
    if browser.script("return document.activeElement.tagName") != "H1":
        raise RuntimeError("audit recovery page lacks heading focus")
    if mode == "hybrid":
        browser.script("window.originalStatus = document.querySelector('#result [role=status]')")
    browser.press_keys("\uE004", "\uE007")
    wait_for(lambda: browser.script("return location.search === '?state=restart' && "
                                    "document.querySelector('#result [role=status]')?.textContent === 'Audit snapshot'"))
    assert_view(browser, "audit", "restart")
    if browser.script("return document.activeElement.tagName") != "H1":
        raise RuntimeError("audit restart lost heading focus")
    if mode == "hybrid" and not browser.script(
            "return window.originalStatus === document.querySelector('#result [role=status]')"):
        raise RuntimeError("audit restart replaced the existing live status region")
    if mode == "hybrid":
        browser.call("/back", {})
        wait_for(lambda: browser.script("return location.search === '?state=changed' && document.readyState === 'complete'"))
        assert_view(browser, "audit", "changed")
        hybrid_navigation_checks(browser, origin)

    for width in (320, 360, 768, 1280):
        browser.cdp("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=False)
        for scheme in ("light", "dark"):
            browser.cdp("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            for page, state in (("install", "current"), ("audit", "changed"), ("restore", "unavailable")):
                browser.navigate(f"{origin}/{page}?state={state}")
                assert_view(browser, page, state)
                if browser.script("return document.documentElement.scrollWidth > innerWidth"):
                    raise RuntimeError(f"{mode}/{page} overflows at width {width} in {scheme} theme")
                nodes = [
                    node for node in browser.cdp("Accessibility.getFullAXTree")["nodes"] if not node.get("ignored")
                ]
                roles = {node.get("role", {}).get("value") for node in nodes}
                if not {"main", "navigation", "heading"} <= roles:
                    raise RuntimeError(f"{mode}/{page} is missing required accessibility tree roles")
                statuses = [node for node in nodes if node.get("role", {}).get("value") == "status"]
                if len(statuses) != 1:
                    raise RuntimeError(f"{mode}/{page} lacks one accessible status region")
                properties = {p["name"]: p["value"]["value"] for p in statuses[0]["properties"]}
                children = {node["name"]["value"] for node in nodes
                            if node["nodeId"] in statuses[0].get("childIds", ()) and "name" in node}
                if (properties.get("live") != "polite" or properties.get("atomic") is not True
                        or projection(page, state)[1]["status"] not in children):
                    raise RuntimeError(f"{mode}/{page} status is missing accessible text or live-region semantics")
                if width == 320 and browser.script("""
                    document.documentElement.style.fontSize = '200%';
                    return document.documentElement.scrollWidth > innerWidth;
                """):
                    raise RuntimeError(f"{mode}/{page} overflows after text resize in {scheme} theme")

    browser.cdp("Emulation.clearDeviceMetricsOverride")
    browser.call("/window/rect", {"width": 720, "height": 900})
    browser.navigate(f"{origin}/install")
    normal_width = browser.script("return innerWidth")
    normal_ratio = browser.script("return devicePixelRatio")
    browser.navigate("chrome://settings/appearance")
    browser.script("chrome.settingsPrivate.setDefaultZoom(2)")
    try:
        for page, state in (("install", "current"), ("audit", "changed"), ("restore", "unavailable")):
            browser.navigate(f"{origin}/{page}?state={state}")
            assert_view(browser, page, state)
            width, ratio, content = browser.script(
                "return [innerWidth, devicePixelRatio, document.documentElement.scrollWidth]"
            )
            if ratio != 2 * normal_ratio or abs(width - normal_width / 2) > 1 or content > width:
                raise RuntimeError(f"{mode}/{page} did not reflow at Chromium's 200% browser zoom")
    finally:
        browser.navigate("chrome://settings/appearance")
        browser.script("chrome.settingsPrivate.setDefaultZoom(1)")

    browser.cdp("Network.enable")
    browser.cdp("Network.setBlockedURLs", urls=[f"{origin}/api/*"])
    browser.navigate(f"{origin}/restore")
    if mode == "client":
        wait_for(lambda: browser.script("return document.querySelector('#result [role=status]')?.textContent "
                                        "=== 'Management view unavailable'"))
    else:
        assert_view(browser, "restore", "current")



def prototype_package(mode, release):
    """Build a reproducible, mode-specific fixture release for local installation."""
    sources = {name: (ROOT / name).read_bytes() for name in SHARED_SOURCES}
    if mode == "hybrid":
        sources.update({name: (ROOT / name).read_bytes() for name in HYBRID_SOURCES})
    for name in ("control-center.html", "management-help.html"):
        sources["ui_assets/" + name] = (ASSETS / name).read_bytes()
    stylesheet = (ASSETS / "common.css").read_bytes()
    sources["ui_assets/common.css"] = stylesheet + (
        f"\n:root {{ --writ-fixture-release: {release}; }}\n".encode()
    )
    sources[f"ui_assets/{mode}.js"] = (ASSETS / f"{mode}.js").read_bytes()
    payload = BytesIO()
    with ZipFile(payload, "w") as archive:
        for name, content in sorted(sources.items()):
            archive.writestr(ZipInfo(name), content, compress_type=ZIP_DEFLATED)
    return payload.getvalue()


def package_inventory(directory):
    return {str(path.relative_to(directory)): sha256(path.read_bytes()).hexdigest()
            for path in directory.rglob("*") if path.is_file()}


def activate(directory, release):
    pending = directory / "pending"
    pending.symlink_to(release, target_is_directory=True)
    pending.replace(directory / "active")


def run_package_lifecycle(browser, mode, directory):
    prior, candidate = "release-1", "release-2"
    for release in (prior, candidate):
        package = prototype_package(mode, release)
        (directory / f"{release}.zip").write_bytes(package)
    with ZipFile(directory / f"{prior}.zip") as archive:
        archive.extractall(directory / prior)
    active = directory / "active"
    prior_files = package_inventory(directory / prior)
    command = [sys.executable, "-B", str(active / "ui_comparison.py"), mode]
    port = None
    observations = []
    for release in (prior, candidate, prior):
        start = time.perf_counter()
        if release == candidate:
            with ZipFile(directory / f"{candidate}.zip") as archive:
                archive.extractall(directory / candidate)
        activate(directory, release)
        with start_process(command, "--port={}", port) as (_, port):
            browser.navigate(f"http://127.0.0.1:{port}/install")
            assert_view(browser, "install", "current")
            observed = wait_for(lambda: browser.script("""
                return getComputedStyle(document.documentElement)
                    .getPropertyValue("--writ-fixture-release").trim();
            """))
            if observed != release:
                raise RuntimeError(f"browser loaded {observed} while {release} was active")
            observations.append({"release": observed, "activation_to_view_ms":
                                 round((time.perf_counter() - start) * 1000, 2)})
    if active.resolve() != directory / prior or package_inventory(active) != prior_files:
        raise RuntimeError("rollback did not restore the original package bytes")
    return {"archive_bytes": (directory / f"{prior}.zip").stat().st_size,
            "installed_bytes": sum(path.stat().st_size for path in active.rglob("*") if path.is_file()),
            "prior_file_sha256": prior_files,
            "same_origin_same_profile_release_sequence": observations}


def run_mode(driver, binary, mode, samples):
    durations = {"fixture_startup_ms": [], "browser_startup_and_initial_render_ms": [], "audit_navigation_ms": []}
    host_rss, browser_rss = [], []
    peak_rss = []
    for sample in range(samples):
        start = time.perf_counter()
        with start_process([sys.executable, "-B", str(ROOT / "ui_comparison.py"), mode], "--port={}") as (host, port):
            durations["fixture_startup_ms"].append((time.perf_counter() - start) * 1000)
            origin = f"http://127.0.0.1:{port}"
            with (tempfile.TemporaryDirectory(prefix="writ-m9-browser-") as profile,
                  start_process([driver], "--port={}") as (driver_pid, driver_port)):
                browser = None
                try:
                    with sample_peak_rss(host, driver_pid) as peaks:
                        start = time.perf_counter()
                        browser = Browser(driver_port, binary, profile)
                        browser.navigate(origin)
                        assert_view(browser, "install", "current")
                        durations["browser_startup_and_initial_render_ms"].append((time.perf_counter() - start) * 1000)
                        browser.navigate(f"{origin}/audit")
                        assert_view(browser, "audit", "current")
                        if mode == "hybrid":
                            browser.script("window.timedAuditDocument = document")
                        start = time.perf_counter()
                        browser.script("document.querySelector('#result a').click()")
                        wait_for(lambda: browser.script("return location.search === '?state=next' && "
                                                        "document.querySelector('#result dt')?.textContent.startsWith('2')"))
                        assert_view(browser, "audit", "next")
                        durations["audit_navigation_ms"].append((time.perf_counter() - start) * 1000)
                        if mode == "hybrid" and not browser.script("return window.timedAuditDocument === document"):
                            raise RuntimeError("hybrid timing sample used full navigation")
                        host_rss.append(rss_bytes(host))
                        browser_rss.append(rss_bytes(browser.pid))
                    if not peaks["browser_tree_bytes"] or not peaks["fixture_bytes"]:
                        raise RuntimeError("peak RSS sampler did not observe both process trees")
                    peak_rss.append(peaks)
                    if sample == 0:
                        with tempfile.TemporaryDirectory(prefix="writ-m9-package-") as directory:
                            lifecycle = run_package_lifecycle(browser, mode, Path(directory))
                        browser_checks(browser, origin, mode)
                finally:
                    if browser is not None:
                        browser.close()

    return {
        "browser_version": browser.version,
        "package_lifecycle": lifecycle,
        "chromium_page_zoom_percent": 200,
        "chromium_accessible_status": True,
        "chromium_hybrid_navigation_recovery": mode == "hybrid",
        "chromium_keyboard_skip_to_main": True,
        "shared_source_bytes": sum((ROOT / name).stat().st_size for name in SHARED_SOURCES),
        "mode_asset_bytes": (ASSETS / "common.css").stat().st_size + (ASSETS / f"{mode}.js").stat().st_size,
        "fixture_rss_bytes_median": int(statistics.median(host_rss)),
        "browser_tree_rss_bytes_median": int(statistics.median(browser_rss)),
        "peak_rss": {
            "poll_interval_ms": int(RSS_SAMPLE_SECONDS * 1000),
            "samples": peak_rss,
            "fixture_bytes_max": max(sample["fixture_bytes"] for sample in peak_rss),
            "browser_tree_bytes_max": max(sample["browser_tree_bytes"] for sample in peak_rss),
        },
        "samples": {name: [round(value, 2) for value in values] for name, values in durations.items()},
        "median_ms": {name: round(statistics.median(values), 2) for name, values in durations.items()},
        "p95_ms": {name: round(sorted(values)[ceil(len(values) * 0.95) - 1], 2)
                   for name, values in durations.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--driver", default="chromedriver")
    parser.add_argument("--binary")
    parser.add_argument("--samples", type=int, default=5)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    print(json.dumps({
        "platform": platform.platform(),
        "python": platform.python_version(),
        "chromedriver": subprocess.check_output([args.driver, "--version"], text=True).strip(),
        "runner_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "modes": {mode: run_mode(args.driver, args.binary, mode, args.samples) for mode in MODES},
    }, indent=2))


if __name__ == "__main__":
    main()
