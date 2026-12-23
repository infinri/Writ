"""Verify that GitHub Pages actually serves the just-deployed documentation."""
from hashlib import sha256
from html.parser import HTMLParser
import re
import sys
import time
from urllib.parse import urljoin, urlsplit, parse_qs
from urllib.request import Request, urlopen


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.revision = None
        self.styles = []
        self.redirect = None
        self.headers = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and attrs.get("name") == "writ-site-revision":
            self.revision = attrs.get("content")
        if tag == "meta" and attrs.get("http-equiv", "").lower() == "refresh":
            self.redirect = attrs.get("content", "").partition(";url=")[2]
        if tag == "header" and attrs.get("class") == "site-header":
            self.headers += 1
        if tag == "link" and attrs.get("rel") == "stylesheet":
            self.styles.append(attrs.get("href", ""))


def fetch(url):
    with urlopen(Request(url, headers={"Cache-Control": "no-cache", "User-Agent": "Writ-pages-smoke-test"}), timeout=15) as response:
        return response.read()


def verify(base, revision):
    seen_styles = set()
    for route in ("", "v1/index.html", "v1/docs/demo.html",
                  "v1/docs/architecture/index.html", "v2/docs/architecture/architecture.html"):
        url = urljoin(base, route)
        page = Page()
        page.feed(fetch(url + "?revision=" + revision).decode())
        if page.revision != revision or page.headers != 1:
            raise ValueError(f"{route or '/'}: expected revision {revision}, found {page.revision}")
        if not any(urlsplit(style).path.endswith("/chrome.css") for style in page.styles):
            raise ValueError(f"{route}: missing shared chrome")
        for style in page.styles:
            expected = parse_qs(urlsplit(style).query).get("v", [])
            if not expected:
                continue
            asset = urljoin(url, style)
            if asset not in seen_styles:
                if sha256(fetch(asset)).hexdigest()[:12] != expected[0]:
                    raise ValueError(f"{asset} did not match its version fingerprint")
                seen_styles.add(asset)
    old = Page()
    old.feed(fetch(urljoin(base, "docs/architecture/index.html") + "?revision=" + revision).decode())
    if old.redirect != "../../v1/docs/architecture/index.html":
        raise ValueError("legacy architecture redirect is missing or stale")


if __name__ == "__main__":
    base, revision = sys.argv[1:]
    base = base.rstrip("/") + "/"
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Expected a full deployment commit SHA")
    for attempt in range(8):
        try:
            verify(base, revision)
            print("Live Pages revision, navigation, CSS fingerprints and legacy redirect verified")
            break
        except (OSError, ValueError) as exc:
            print(f"Pages not yet verified (attempt {attempt + 1}/8): {exc}", flush=True)
            if attempt == 7:
                raise
            time.sleep(15)
