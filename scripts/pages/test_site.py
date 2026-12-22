"""Check the built artifact at the same project prefix used on GitHub Pages."""
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from threading import Thread
from urllib.parse import quote
from urllib.request import urlopen

from build import HTML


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
        for old, destination in {
            "docs/demo.html": "../v1/docs/demo.html",
            "docs/architecture/index.html": "../../v1/docs/architecture/index.html",
            "v2/docs/architecture/index.html": "architecture.html",
            "docs/install.html": "../v1/docs/install.html",
            "v2/index.html": "../index.html",
        }.items():
            parser = HTML()
            parser.feed(urlopen(base + old).read().decode())
            if destination not in parser.urls:
                raise ValueError(f"{old} should redirect to {destination}")
    print(f"HTTP smoke test passed for {total} files and version-specific routes")


if __name__ == "__main__":
    smoke_test(Path(sys.argv[1]).resolve())
