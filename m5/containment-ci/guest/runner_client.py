#!/usr/bin/env python3
"""The normal peer-bound Writ host RPC for a disposable qualification guest."""
import argparse
import json
import math
import os
from pathlib import Path
import socket
import stat
import struct
import sys
import time

CONTROL = 0x01
MAX_CONTROL = 64 * 1024
HEADER = struct.Struct(">IB")
PEER_CREDENTIALS = struct.Struct("3i")
STATUSES = {None, "reserved", "dispatched", "unknown_reconcile", "observed_success", "observed_failure"}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def invalid_number(_value):
    raise ValueError("Writ control JSON requires integer numbers")


def json_object(data):
    result = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object,
                        parse_constant=invalid_number, parse_float=invalid_number)
    if type(result) is not dict:
        raise ValueError("Writ control JSON must be an object")
    return result


def read_proposal(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as proposal:
        if not stat.S_ISREG(os.fstat(proposal.fileno()).st_mode):
            raise ValueError("proposal must be a regular file")
        payload = proposal.read(MAX_CONTROL + 1)
    if len(payload) > MAX_CONTROL:
        raise ValueError("oversized proposal")
    return json_object(payload)


def frame(request):
    payload = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if not 0 < len(payload) <= MAX_CONTROL:
        raise ValueError("invalid control request length")
    return HEADER.pack(len(payload), CONTROL) + payload


def remaining(deadline):
    timeout = deadline - time.monotonic()
    if timeout <= 0:
        raise TimeoutError("runner RPC deadline elapsed")
    return timeout


def receive(sock, size, deadline):
    result = bytearray()
    while len(result) < size:
        sock.settimeout(remaining(deadline))
        part = sock.recv(size - len(result))
        if not part:
            raise EOFError("service closed before a complete reply")
        result.extend(part)
    return bytes(result)


def read_reply(sock, operation, deadline):
    length, kind = HEADER.unpack(receive(sock, HEADER.size, deadline))
    if kind != CONTROL or not 0 < length <= MAX_CONTROL:
        raise ValueError("invalid service control frame")
    reply = json_object(receive(sock, length, deadline))
    if reply.get("ok") is False:
        if set(reply) == {"ok", "error"} and isinstance(reply["error"], str) and reply["error"]:
            return reply
    elif reply.get("ok") is True:
        if operation == "effect.request" and set(reply) == {"ok", "result", "replayed"}:
            if reply["result"] in ("effect_completed", "effect_failed") and type(reply["replayed"]) is bool:
                return reply
        if operation == "status.receipt" and set(reply) == {"ok", "status"}:
            status = reply["status"]
            if (status is None or isinstance(status, str)) and status in STATUSES:
                return reply
    raise ValueError("unexpected service reply")


def exchange(address, peer_uid, request, timeout):
    payload = frame(request)
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(remaining(deadline))
        sock.connect(str(address))
        _, uid, _ = PEER_CREDENTIALS.unpack(
            sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEER_CREDENTIALS.size)
        )
        if uid != peer_uid:
            raise ValueError("unexpected host socket peer UID")
        sock.settimeout(remaining(deadline))
        sock.sendall(payload)
        return read_reply(sock, request["op"], deadline)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, default=Path("/run/writ/host.sock"))
    parser.add_argument("--peer-uid", type=int, default=0,
                        help="expected listener credential UID (root for systemd socket activation)")
    parser.add_argument("--timeout", type=float, default=90.0)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("execute").add_argument("proposal", type=Path)
    commands.add_parser("status").add_argument("idempotency_key")
    args = parser.parse_args()
    if not args.socket.is_absolute() or args.peer_uid < 0 or not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("use an absolute socket path, nonnegative peer UID and finite positive timeout")
    try:
        if args.command == "execute":
            request = {"op": "effect.request", "proposal": read_proposal(args.proposal)}
        else:
            if not 0 < len(args.idempotency_key.encode("utf-8")) <= 200:
                raise ValueError("invalid idempotency key length")
            request = {"op": "status.receipt", "idempotency_key": args.idempotency_key}
        reply = exchange(args.socket, args.peer_uid, request, args.timeout)
    except (OSError, EOFError, ValueError, OverflowError, RecursionError) as exc:
        print(f"runner RPC: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(reply, sort_keys=True, separators=(",", ":")))
    return 0 if reply["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
