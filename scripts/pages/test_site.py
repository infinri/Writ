"""Check the built artifact at the same project prefix used on GitHub Pages."""
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from threading import Thread
from urllib.parse import quote, urljoin
from urllib.request import urlopen

from build import ARCHIVE, HTML, NAVIGATION, render


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@contextmanager
def serve(root):
    handler = partial(QuietHandler, directory=root.parent)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/{quote(root.name)}/"
        finally:
            server.shutdown()
            thread.join()


def smoke_test(root):
    headings = HTML()
    headings.feed(render("## Usage\n\n## Usage\n\n## Usage"))
    if headings.ids != {"usage", "usage-1", "usage-2"}:
        raise ValueError("repeated headings must accept GitHub fragment links")
    with serve(root) as base:
        total = 0
        for path in root.rglob("*"):
            if path.is_file():
                with urlopen(base + quote(path.relative_to(root).as_posix())) as response:
                    if response.read() != path.read_bytes():
                        raise ValueError(f"unexpected response for {path}")
                total += 1
        for route, expected in {
            "": "Writ V2 Core documentation",
            "v1/": "Claude Code",
            "v1/docs/demo.html": 'href="../index.html#quick-start"',
            "v1/docs/architecture/knowledge-graph.html": "assets/graph-data.js",
            "v2/docs/architecture/architecture.html": "Running a declarative package",
        }.items():
            if expected not in urlopen(base + route).read().decode():
                raise ValueError(f"wrong edition or missing content at {route}")
        # Generated pages use the same brand assets from every directory depth.
        for route in ("", "v2/README.html", "v2/docs/architecture/architecture.html", "v1/contents.html"):
            parser = HTML()
            parser.feed(urlopen(base + route).read().decode())
            for asset in ("assets/site.css", "assets/chrome.css", "assets/brand/infinri-logo.webp", "assets/brand/favicon.png"):
                if not any(urljoin(base + route, url).split("?", 1)[0] == base + asset for url in parser.urls):
                    raise ValueError(f"{route} missing shared brand asset: {asset}")
        # Every published content page carries the same official logo in both
        # header and footer; compatibility redirects are intentionally excluded.
        for path in root.rglob("*.html"):
            page = HTML()
            content = path.read_text()
            page.feed(content)
            if page.redirect_target:
                continue
            route = path.relative_to(root).as_posix()
            if content.count('<header class="site-header">') != 1 or content.count('<footer class="site-footer">') != 1:
                raise ValueError(f"{route} should have exactly one shared header and footer")
            if '<header class="topbar">' in content or 'class="writ-archive-brand"' in content:
                raise ValueError(f"{route} retained the old navigation")
            if '<meta name="writ-site-revision"' not in content:
                raise ValueError(f"{route} missing deployment revision")
            if not any(urljoin(base + route, url).split("?", 1)[0] == base + "assets/chrome.css" for url in page.urls):
                raise ValueError(f"{route} missing common chrome")
            for _, links in NAVIGATION:
                for _, target in links:
                    if not any(urljoin(base + route, url) == base + target for url in page.urls):
                        raise ValueError(f"{route} missing shared navigation link {target}")
            expected_logo = base + "assets/brand/infinri-logo.webp"
            if sum(urljoin(base + route, url) == expected_logo for url in page.urls) < 2:
                raise ValueError(f"{route} missing header/footer Infinri logos")
            for asset in ("assets/brand/favicon.png",):
                if not any(urljoin(base + route, url).split("?", 1)[0] == base + asset for url in page.urls):
                    raise ValueError(f"{route} missing brand asset: {asset}")
        for route, style in (("v1/docs/demo.html", "site.css"), ("v1/docs/architecture/index.html", "archive-brand.css")):
            page = HTML()
            page.feed(urlopen(base + route).read().decode())
            if not any(urljoin(base + route, url).split("?", 1)[0] == base + "assets/" + style for url in page.urls):
                raise ValueError(f"{route} missing archive branding")
        for route in ("", "v2/README.html"):
            parser = HTML()
            parser.feed(urlopen(base + route).read().decode())
            if not any(urljoin(base + route, url) == base + "assets/brand/writ-v2-hero.webp" for url in parser.urls):
                raise ValueError(f"{route} missing Writ hero")
        for old, destination in {
            "docs/demo.html": "../v1/docs/demo.html",
            "docs/architecture/index.html": "../../v1/docs/architecture/index.html",
            "v2/docs/architecture/index.html": "architecture.html",
            "docs/install.html": "../v1/docs/install.html",
            "v2/index.html": "../index.html",
        }.items():
            parser = HTML()
            parser.feed(urlopen(base + old).read().decode())
            if parser.redirect_target != destination:
                raise ValueError(f"{old} should redirect to {destination}")
        # Both historical architecture editions exposed a skip link to #main.
        for prefix in ("docs", "v2/docs"):
            for stem in ARCHIVE:
                url = f"{base}{prefix}/architecture/{stem}.html"
                page = HTML()
                page.feed(urlopen(url).read().decode())
                if page.redirect_target:
                    target = HTML()
                    target.feed(urlopen(urljoin(url, page.redirect_target)).read().decode())
                    page = target
                if "main" not in page.ids:
                    raise ValueError(f"{url} lost its #main bookmark")
    print(f"HTTP smoke test passed for {total} files and version-specific routes")


if __name__ == "__main__":
    smoke_test(Path(sys.argv[1]).resolve())
