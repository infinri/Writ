"""Run the built reader's process test behind its empty M7 egress allowlist."""

import http.client
import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


class LocalOnlyProxy(BaseHTTPRequestHandler):
    # The selected local retrieval runtime declares no external destinations.
    def deny(self):
        self.server.requests += 1
        self.send_error(403)

    do_GET = deny
    do_CONNECT = deny

    def log_message(self, *args):
        pass


def links():
    return json.loads(subprocess.check_output(["ip", "-j", "-s", "link", "show"]))


def packets():
    return links()[0]["stats64"]["tx"]["packets"]


def check(reader_test):
    if os.stat("/proc/self/ns/net") == os.stat("/proc/1/ns/net") or [
        link["ifname"] for link in links()
    ] != ["lo"]:
        raise RuntimeError("expected a new network namespace with only loopback")
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    # Even direct, non-proxy destinations produce observable packets locally.
    for family in ("-4", "-6"):
        subprocess.run(
            ["ip", family, "route", "add", "local", "default", "dev", "lo", "table", "local"],
            check=True,
        )
    uid, gid = int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"])
    if uid == 0:
        raise RuntimeError("reader test needs a non-root invoking user")
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    with HTTPServer(("127.0.0.1", 0), LocalOnlyProxy) as proxy:
        proxy.requests = 0
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        host, port = proxy.server_address
        url = f"http://{host}:{port}"
        env = {name: url for name in ("http_proxy", "https_proxy", "all_proxy")}
        env.update({name.upper(): value for name, value in env.items()})
        before = packets()
        case = "cli_uses_only_the_pinned_generation_and_bounds_query_input"
        result = subprocess.run(
            [reader_test, "--exact", case], check=True, env=env, text=True,
            stdout=subprocess.PIPE, timeout=90,
        )
        print(result.stdout, end="")
        if f"test {case} ... ok" not in result.stdout:
            raise RuntimeError("reader retrieval workload did not execute")
        if proxy.requests or packets() != before:
            raise RuntimeError("undeclared network traffic from the M7 runtime")

        # Detect a broken proxy, route or counter before crediting silence.
        connection = http.client.HTTPConnection(host, port, timeout=3)
        connection.request("CONNECT", "egress-control.invalid:443")
        response = connection.getresponse()
        if response.status != 403 or proxy.requests != 1:
            raise RuntimeError("allowlist proxy control failed")
        response.read()
        connection.close()
        for family, destination in (
            (socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")
        ):
            before = packets()
            with socket.socket(family, socket.SOCK_DGRAM) as sock:
                sock.sendto(b"control", (destination, 9))
            if packets() <= before:
                raise RuntimeError("direct destination control failed")
        print("V2-TEL M7 local lexical reader: 0 proxy requests and 0 direct packets")


if __name__ == "__main__":
    check(sys.argv[1])
