"""Best-effort OTLP spans for the installed browser's authenticated owner calls."""
import hashlib
import json
import os
from pathlib import Path
import queue
import secrets
import socket
import stat
import threading


SOCKET = Path("/run/writ-telemetry/otlp.sock")


def _private_directory(info):
    return stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022


def _send(event):
    if not _private_directory(SOCKET.parent.lstat()) or not stat.S_ISSOCK(SOCKET.lstat().st_mode):
        return
    family, operation, tenant, project, started, duration, ok = event

    def attribute(key, value):
        return {"key": key, "value": {"stringValue": value}}

    def scope_hash(*parts):
        return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()

    span = {
        "traceId": secrets.token_hex(16), "spanId": secrets.token_hex(8),
        "name": f"management.{family}.{operation}", "kind": 3,
        "startTimeUnixNano": str(started), "endTimeUnixNano": str(started + duration),
        "status": {"code": 1 if ok else 2},
        "attributes": [attribute("tenant_id.hash", scope_hash(tenant)),
                       attribute("project_id.hash", scope_hash(tenant, project))],
    }
    data = json.dumps({"resourceSpans": [{
        "resource": {"attributes": [attribute("service.name", "writ-browser-management")]},
        "scopeSpans": [{"scope": {"name": "writ.management"}, "spans": [span]}],
    }]}, separators=(",", ":")).encode()
    header = (f"POST /v1/traces HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
              f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n").encode()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
        stream.settimeout(0.25)
        stream.connect(str(SOCKET))
        stream.sendall(header + data)


class Exporter:
    def __init__(self, allowed):
        self.allowed = frozenset(allowed)
        self.families = frozenset(family for family, _ in self.allowed)
        self.events = queue.Queue(maxsize=32)
        self.closed = threading.Event()
        self.worker = threading.Thread(target=self._run, name="writ-browser-otlp", daemon=True)
        self.worker.start()

    @classmethod
    def configured(cls, allowed):
        if os.environ.get("WRIT_OTLP_LOCAL") == "1":
            try:
                return cls(allowed)
            except RuntimeError:
                pass
        return None

    def record(self, family, operation, scope, started, duration, ok):
        # Only constant route names and bounded, issuer-derived scope IDs can enter the queue.
        if (family not in self.families
                or not all(isinstance(v, str) and 0 < len(v) <= 128 for v in
                           (scope["tenant"], scope["project"]))):
            return
        if not isinstance(operation, str) or (family, operation) not in self.allowed:
            operation = "request"
        try:
            self.events.put_nowait((family, operation, scope["tenant"], scope["project"],
                                    started, duration, ok))
        except queue.Full:
            pass

    def close(self):
        self.closed.set()
        try:
            self.events.put_nowait(None)
        except queue.Full:
            pass

    def _run(self):
        while not self.closed.is_set():
            event = self.events.get()
            if event is None:
                return
            try:
                _send(event)
            except OSError:
                pass
