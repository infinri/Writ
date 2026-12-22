#!/usr/bin/env python3
"""Deliver a stopped-ledger browser bundle from a private operator channel."""

import errno
import http.server
import json
import re
import secrets
import signal
import sys


MAX_RECORD_BYTES = 131072
DELIVERY_SECONDS = 120
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; base-uri 'none'; "
        "frame-ancestors 'none'; form-action 'none'"
    ),
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate member")
    return obj


def read_bundle(stream):
    line = stream.readline(MAX_RECORD_BYTES + 1)
    if len(line) > MAX_RECORD_BYTES or not line.endswith(b"\n"):
        raise ValueError("incomplete or oversized bundle")
    bundle = json.loads(line.decode("utf-8"), object_pairs_hook=unique_object)
    if (
        not isinstance(bundle, dict)
        or bundle.keys() != {"contract", "origin", "page", "script", "headers"}
        or bundle["contract"] != "writ-bootstrap-browser/1"
        or bundle["headers"] != HEADERS
    ):
        raise ValueError("unknown bundle shape")
    origin, page, script = (bundle[key] for key in ("origin", "page", "script"))
    if not all(isinstance(value, str) and value for value in (origin, page, script)):
        raise ValueError("invalid asset")
    match = re.fullmatch(r"http://localhost(?::([1-9][0-9]{0,4}))?", origin)
    if not match:
        raise ValueError("invalid approval origin")
    port = int(match[1] or 80)
    if port > 65535 or match[1] == "80":
        raise ValueError("noncanonical approval origin")
    return origin, port, page.encode("utf-8"), script.encode("utf-8")


class DeliveryServer(http.server.HTTPServer):
    """A single-connection-at-a-time loopback asset server."""

    # A closed delivery can leave HTTP connections in TIME_WAIT. The next
    # ceremony can reuse the port while an active listener still excludes it.
    allow_reuse_address = True

    def __init__(self, bundle):
        self.origin, port, self.page, self.script = bundle
        self.host = self.origin.removeprefix("http://")
        self.path = "/" + secrets.token_urlsafe(32) + "/"
        super().__init__(("127.0.0.1", port), DeliveryRequest)

    def get_request(self):
        client, address = super().get_request()
        client.settimeout(2)
        return client, address

    def handle_error(self, request, client_address):
        # Keep private navigation URLs and HTTP headers off operator logs.
        pass


class DeliveryRequest(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.asset(404, "text/plain; charset=utf-8", b"Not found\n")

    def asset(self, status, content_type, body):
        self.close_connection = True
        self.send_response_only(status)
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        fetch = self.headers.get_all("Sec-Fetch-Site", [])
        lengths = self.headers.get_all("Content-Length", [])
        if (
            hosts != [self.server.host]
            or origins not in ([], [self.server.origin])
            or lengths not in ([], ["0"])
            or "Transfer-Encoding" in self.headers
        ):
            self.send_error(404)
        elif self.path == self.server.path and fetch == ["none"]:
            self.asset(200, "text/html; charset=utf-8", self.server.page)
        elif self.path == self.server.path + "bootstrap.js" and fetch == ["same-origin"]:
            self.asset(200, "text/javascript; charset=utf-8", self.server.script)
        else:
            self.send_error(404)


def expire(_signum, _frame):
    raise SystemExit(0)


def main():
    try:
        bundle = read_bundle(sys.stdin.buffer)
    except (ValueError, OSError, RecursionError):
        print("bootstrap delivery could not read a valid browser bundle", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0

    try:
        server = DeliveryServer(bundle)
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            print("bootstrap delivery approval port is already held", file=sys.stderr)
        else:
            print("bootstrap delivery could not bind the approval port", file=sys.stderr)
        return 1

    try:
        with server:
            signal.signal(signal.SIGALRM, expire)
            signal.alarm(DELIVERY_SECONDS)
            print(server.origin + server.path, flush=True)
            server.serve_forever()
    except OSError:
        print("bootstrap delivery could not publish or serve the private URL", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        signal.alarm(0)


if __name__ == "__main__":
    sys.exit(main())
