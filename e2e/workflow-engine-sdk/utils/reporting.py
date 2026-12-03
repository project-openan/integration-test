"""Reporting doubles and helpers for the state-sync cases.

- :class:`ReporterDouble` lets a case drive the SDK's own translation: ``begin``
  returns a real ``workflow_engine.observation._Run`` bound to a fake backend,
  so the CloudEvents recorded are exactly the ones the SDK would produce.
- :class:`BrokenCredential` is a credential whose renewal always fails.
- :class:`ExplodingCapture` fails content capture for finished tasks.
- :func:`capture_warnings` records what the SDK logs while reporting degrades.
- :func:`spool_events` reads the CloudEvents a reporter persisted under a spool
  root, so cases assert on spooled files without any center.
"""

from __future__ import annotations

import json
import re
import threading
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from queue import Queue
from typing import Iterator
from uuid import UUID

from loguru import logger
from workflow_engine.observation import _Credential, _Run
from workflow_engine.observation_content import ContentCapture

SOURCE = "urn:openan:e2e:reporter-double"
DEAD_ENDPOINT = "http://127.0.0.1:9/api/v1/execution-events"


def spool_root_for(source: str, endpoint: str) -> str:
    """The per-source directory name the SDK hashes under a spool root."""
    return sha256(f"{source}\0{endpoint}".encode()).hexdigest()[:24]


class ReporterDouble:
    """A reporter whose begin() hands back the SDK's real _Run over a fake backend."""

    def __init__(self, capture: ContentCapture | None = None):
        self._source = SOURCE
        self._capture = capture if capture is not None else ContentCapture(0, ())
        self._state = threading.Condition()
        self._queue: Queue = Queue(maxsize=2048)
        self._closing = threading.Event()
        self.sessions: list[_Run] = []

    def begin(self, workflow, execution_id, *, business_ref=None, traceparent=None, tracestate=None):
        if not workflow.revision or not re.fullmatch(r"[0-9a-f]{64}", workflow.revision):
            return None
        try:
            identifier = UUID(execution_id)
        except (TypeError, ValueError, AttributeError):
            return None
        if identifier.version != 4 or str(identifier) != execution_id:
            return None
        session = _Run(self, workflow, execution_id, {})
        self.sessions.append(session)
        return session

    def _mark_delivery(self, execution_id, confirmed):  # only used when the queue overflows
        pass

    def drain(self) -> list[dict]:
        events = []
        while True:
            try:
                _run, event, _content = self._queue.get_nowait()
            except Exception:
                return events
            events.append(event)

    def close(self):
        self._closing.set()


class BrokenCredential(_Credential):
    """A credential whose renewal the center just refused."""

    def headers(self) -> dict[str, str]:
        raise RuntimeError("credential renewal refused")

    def refused(self, sent: dict[str, str]) -> bool:
        return False


class ExplodingCapture(ContentCapture):
    """Content capture that fails for every finished task (state-sync-010)."""

    def __init__(self):
        super().__init__(content_chars=200, output_keys=())

    def outputs(self, data: dict) -> dict:
        raise RuntimeError("content capture exploded")


@contextmanager
def capture_warnings() -> Iterator[list[str]]:
    """Collect the loguru records the SDK emits while reporting degrades."""
    records: list[str] = []

    def sink(message) -> None:
        records.append(str(message))

    handler = logger.add(sink, level="WARNING", catch=True)
    try:
        yield records
    finally:
        logger.remove(handler)


def spool_events(spool_root: Path, source: str, endpoint: str, execution_id: str) -> list[dict]:
    """The CloudEvents one execution persisted under a spool root, in sequence order."""
    folder = Path(spool_root) / spool_root_for(source, endpoint) / execution_id
    if not folder.is_dir():
        return []
    events = []
    for path in sorted(folder.glob("*.json")):
        events.append(json.loads(path.read_text(encoding="utf-8")))
    return events
