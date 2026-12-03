"""A stub orchestration center over the standard library, for task-dispatch-009.

Serves exactly the endpoints the SDK's registry helpers use:

* ``POST /api/v1/orchestrate/search``  -- ranked candidates for an intent
* ``GET  /api/v1/orchestrate/psop/{id}`` -- one PSOP definition
* ``POST /api/v1/execution-events`` -- execution-event ingest, in two modes:
  refusal (HTTP 503 with Retry-After) until ``ack_mode`` is set, then a valid
  acknowledgement for every batch (state-sync-010).

Binds to 127.0.0.1 on an ephemeral port; the test owns its lifecycle.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

SEARCH_PATH = "/api/v1/orchestrate/search"
PSOP_PREFIX = "/api/v1/orchestrate/psop/"
EVENTS_PATH = "/api/v1/execution-events"


class _Handler(BaseHTTPRequestHandler):
    center: "StubCenter"

    def log_message(self, format, *args):  # noqa: A002 -- silence the default stderr log
        pass

    def _send_json(self, status: int, payload: Any, headers: dict[str, str] | None = None):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith(PSOP_PREFIX):
            psop_id = self.path[len(PSOP_PREFIX):]
            definition = self.center.psops.get(psop_id)
            if definition is None:
                self._send_json(404, {"code": "PSOP_NOT_FOUND"})
            else:
                self._send_json(200, {"data": definition})
            return
        self._send_json(404, {"code": "NOT_FOUND"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b""
        if self.path == SEARCH_PATH:
            body = json.loads(raw.decode("utf-8")) if raw else {}
            self.center.search_requests.append(body)
            self._send_json(200, {"data": self.center.search_results})
            return
        if self.path == EVENTS_PATH:
            events = json.loads(raw.decode("utf-8")) if raw else []
            self.center.ingest_batches.append(events)
            if not self.center.ack_mode:
                self._send_json(503, {"code": "UNAVAILABLE"}, headers={"Retry-After": "1"})
                return
            subject = events[0]["subject"] if events else ""
            contiguous = max((int(event["seq"]) for event in events), default=0)
            self._send_json(200, {
                "execution_id": subject,
                "accepted": len(events),
                "duplicates": 0,
                "contiguous_through": contiguous,
                "missing_ranges": [],
            })
            return
        self._send_json(404, {"code": "NOT_FOUND"})


class StubCenter:
    """Owns the HTTP server thread; the test flips ``ack_mode`` for the retry case."""

    def __init__(self, *, search_results: list[dict] | None = None, psops: dict[str, dict] | None = None):
        self.search_results = search_results or []
        self.psops = psops or {}
        self.search_requests: list[dict] = []
        self.ingest_batches: list[list[dict]] = []
        self.ack_mode = True
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self))
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def clear(self) -> None:
        self.psops.clear()
        self.search_results.clear()
        self.search_requests.clear()
        self.ingest_batches.clear()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


def _make_handler(center: StubCenter) -> type[_Handler]:
    class BoundHandler(_Handler):
        pass

    BoundHandler.center = center
    return BoundHandler
