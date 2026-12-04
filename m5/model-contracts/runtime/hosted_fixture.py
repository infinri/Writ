"""Loopback-only HTTP/1.1 provider fixture for the Rust HTTPS tests."""

import json
import socket
import ssl
import sys


def serve(cert, key, mode):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(8)
        print(listener.getsockname()[1], flush=True)
        client, _ = listener.accept()
        with client:
            client.settimeout(5)
            if mode == "handshake":
                print("blocked", flush=True)
                while client.recv(65536):
                    pass
                return
            if mode == "rejected-certificate":
                try:
                    with context.wrap_socket(client, server_side=True) as stream:
                        assert stream.recv(1) == b"", "request reached the wrong certificate"
                except (ssl.SSLError, BrokenPipeError, ConnectionResetError):
                    return
            with context.wrap_socket(client, server_side=True) as stream:
                with stream.makefile("rb") as body:
                    assert body.readline() == b"POST /v1/chat/completions HTTP/1.1\r\n"
                    headers = {}
                    while (line := body.readline()) != b"\r\n":
                        name, value = line.split(b":", 1)
                        headers[name.lower()] = value.strip()
                    assert headers[b"authorization"] == b"Bearer dummy-fixture"
                    assert headers[b"host"].startswith(b"model.example:")
                    request = json.loads(body.read(int(headers[b"content-length"])))
                    assert request["messages"] == [
                        {"role": "user", "content": 'quoted "word"\nbackslash \\ and snow \u2603'}
                    ]
                    assert request["model"] == "fixture"
                    assert request["max_completion_tokens"] == 4
                    assert request["stream"] and request["stream_options"]["include_usage"]
                    if mode.startswith("redirect:"):
                        port = mode.split(":", 1)[1]
                        stream.sendall(
                            b"HTTP/1.1 307 Temporary Redirect\r\nLocation: "
                            + f"https://127.0.0.1:{port}/leak".encode()
                            + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                        )
                        return
                    if mode == "unavailable":
                        stream.sendall(
                            b"HTTP/1.1 503 Service Unavailable\r\n"
                            b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                        )
                        return
                    if mode == "body":
                        stream.sendall(
                            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                            b"Content-Length: 1024\r\n\r\ndata: "
                        )
                        print("blocked", flush=True)
                        try:
                            assert stream.recv(1) == b""
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                        return
                    prefix = {
                        "id": "response",
                        "object": "chat.completion.chunk",
                        "model": "fixture",
                    }
                    events = [
                        dict(
                            prefix,
                            choices=[
                                {"index": 0, "delta": {"content": "answer"}, "finish_reason": "stop"}
                            ],
                        ),
                        dict(
                            prefix,
                            choices=[],
                            usage={"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                        ),
                    ]
                    sse = b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events)
                    sse += b"data: [DONE]\n\n"
                    length = len(sse) + int(mode == "truncated")
                    stream.sendall(
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                        + f"Content-Length: {length}\r\n".encode()
                        + b"Connection: close\r\n\r\n"
                        + sse
                    )


if __name__ == "__main__":
    serve(*sys.argv[1:])
