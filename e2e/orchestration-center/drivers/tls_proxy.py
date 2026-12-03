# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS,
#    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#    See the License for the specific language governing permissions and
#    limitations under the License.

"""A one-shot TLS-terminating reverse proxy for the TLS-PROXY e2e profile.

Run with any stdlib Python::

    python tls_proxy.py --port <p> --upstream 127.0.0.1:<oc port> \
        --cert <server.cer> --key <server_key.pem>

The ``feature-configuration-006`` trusted-proxy profile terminates TLS here
and forwards to the plain-HTTP orchestration-center instance, adding the
``X-Forwarded-For`` / ``X-Forwarded-Proto: https`` headers uvicorn's
trusted-proxy middleware (``forwarded_allow_ips``) resolves, so the center
issues ``Secure`` session cookies and accepts https-terminated report
ingestion while its own listener stays plain HTTP on loopback.

One request per connection (``Connection: close`` both ways): the profile
needs login, cookie reads and report ingestion, not SSE streaming. Bodies
travel verbatim; only the two forwarding headers are appended.
``GET /__e2e/health`` and ``POST /__e2e/shutdown`` are answered locally.
"""

from __future__ import annotations

import argparse
import socket
import ssl
import threading

FORWARDED_HEADERS = (b"X-Forwarded-For: 127.0.0.1\r\n"
                     b"X-Forwarded-Proto: https\r\n"
                     b"Connection: close\r\n")
_stop = threading.Event()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TLS-terminating test proxy")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--upstream", required=True, help="host:port of the plain HTTP center")
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--key-password", default="",
                        help="the server key password (gen_certs.py material)")
    return parser.parse_args()


def _read_until_head(sock: socket.socket) -> tuple[bytes, bytes]:
    """Read through the blank line; return (raw head ending in CRLFCRLF, body start)."""
    buffer = b""
    while b"\r\n\r\n" not in buffer:
        chunk = sock.recv(65536)
        if not chunk:
            break
        buffer += chunk
    raw_head, separator, rest = buffer.partition(b"\r\n\r\n")
    return raw_head + separator, rest


def _serve_client(client: ssl.SSLSocket, args: argparse.Namespace) -> None:
    try:
        raw_head, body_start = _read_until_head(client)
        first_line = raw_head.split(b"\r\n", 1)[0].decode("latin-1")
        path = first_line.split(" ")[1] if " " in first_line else ""
        if path == "/__e2e/health":
            _reply(client, b'{"ok": true}')
            return
        if path == "/__e2e/shutdown":
            _reply(client, b'{"ok": true}')
            _stop.set()
            return

        content_length = 0
        for line in raw_head.split(b"\r\n")[1:]:
            name, _, value = line.partition(b":")
            if name.strip().lower() == b"content-length":
                try:
                    content_length = int(value.strip())
                except ValueError:
                    content_length = 0
        body = body_start
        while len(body) < content_length:
            chunk = client.recv(65536)
            if not chunk:
                break
            body += chunk
        body = body[:content_length]

        forwarded_head = (
            raw_head.rstrip(b"\r\n") + b"\r\n" + FORWARDED_HEADERS + b"\r\n"
        )
        with socket.create_connection(tuple(args.upstream.split(":")), timeout=15) as upstream:
            # No SHUT_WR half-close: it races the server's EOF handling and
            # can abort the connection before the response is delivered (the
            # relay then swallows the timeout and the client sees an empty
            # reply).  ``Connection: close`` above makes the server close
            # deterministically after the response, so read-until-EOF frames
            # it exactly.
            upstream.sendall(forwarded_head + body)
            response = []
            while True:
                chunk = upstream.recv(65536)
                if not chunk:
                    break
                response.append(chunk)
        client.sendall(b"".join(response))
    except (OSError, ssl.SSLError, ValueError):
        pass  # a probe or aborted connection never kills the proxy
    finally:
        # A clean TLS shutdown matters: uvicorn answers the half-closed
        # (SHUT_WR) relay with ``Connection: close``, so curl waits for the
        # connection end -- a plain socket close omits close_notify and
        # schannel curl fails the whole transfer with "(56) server closed
        # abruptly".  unwrap() sends the close_notify; the timeout keeps a
        # silent peer from parking the handler thread.
        try:
            client.settimeout(2)
            client.unwrap()
        except (OSError, ssl.SSLError, TimeoutError):
            pass
        try:
            client.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        client.close()


def _reply(client: ssl.SSLSocket, payload: bytes) -> None:
    client.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                   + f"Content-Length: {len(payload)}\r\n\r\n".encode() + payload)


def main() -> int:
    args = parse_args()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    if args.key_password:
        context.load_cert_chain(args.cert, args.key,
                                password=args.key_password.encode())
    else:
        context.load_cert_chain(args.cert, args.key)
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", args.port))
    server.listen(16)
    server.settimeout(0.5)
    while not _stop.is_set():
        try:
            raw, _ = server.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        try:
            client = context.wrap_socket(raw, server_side=True)
        except (OSError, ssl.SSLError):
            raw.close()  # a TLS handshake probe must not kill the proxy
            continue
        threading.Thread(target=_serve_client, args=(client, args), daemon=True).start()
    server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
