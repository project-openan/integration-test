"""Source CSV: docs/plans/26-winter/testcases-workflow-engine-sdk.csv

Rendezvous barrier in front of the mockagent gateway. Each incoming request
is held (not forwarded) until the group has observed ``group_size`` requests
or ``timeout`` elapsed; the buffered batch is then forwarded and the replies
copied back. A serial dispatch therefore trips the barrier deterministically
instead of hanging, and the arrival log records the interleaving.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import httpx

_HOP_BY_HOP = {"connection", "keep-alive", "transfer-encoding", "content-length"}


@dataclass
class _Held:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes
    writer: asyncio.StreamWriter
    done: asyncio.Event = field(default_factory=asyncio.Event)


class RendezvousProxy:
    def __init__(self, target_base: str, *, group_size: int = 2, timeout: float = 5.0):
        self.target_base = target_base.rstrip("/")
        self.group_size = group_size
        self.timeout = timeout
        self.arrivals: list[str] = []
        self.releases: int = 0
        self.release_log: list[int] = []
        self._server: asyncio.Server | None = None
        self._port: int | None = None
        self._client: httpx.AsyncClient | None = None
        self._cond = asyncio.Condition()
        self._held: list[_Held] = []
        self._flushing = asyncio.Event()
        self._drainer: asyncio.Task | None = None

    @property
    def base_url(self) -> str:
        assert self._port is not None, "proxy is not started"
        return f"http://127.0.0.1:{self._port}"

    async def start(self) -> None:
        self._client = httpx.AsyncClient(timeout=self.timeout * 4)
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self._port = self._server.sockets[0].getsockname()[1]
        self._drainer = asyncio.create_task(self._drain())

    async def stop(self) -> None:
        if self._drainer is not None:
            self._drainer.cancel()
            try:
                await self._drainer
            except asyncio.CancelledError:
                pass
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        for item in list(self._held):
            item.done.set()
        self._held.clear()

    def abort(self) -> None:
        if self._server is not None:
            try:
                self._server.close()
            except Exception:
                pass
        if self._client is not None:
            try:
                asyncio.run(self._client.aclose())
            except Exception:
                pass
            self._client = None

    async def flush(self) -> None:
        """Release every held request now, without waiting for the group."""
        self._flushing.set()
        async with self._cond:
            self._cond.notify_all()
        while self._held:
            await asyncio.sleep(0.01)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            request_line = (await reader.readline()).decode("latin-1").strip()
            if not request_line:
                return
            method, path, _ = request_line.split(" ", 2)
            headers: dict[str, str] = {}
            while True:
                line = (await reader.readline()).decode("latin-1").strip()
                if not line:
                    break
                name, _, value = line.partition(":")
                headers[name.strip().lower()] = value.strip()
            body = b""
            length = int(headers.get("content-length", "0") or 0)
            if length:
                body = await reader.readexactly(length)
            item = _Held(method, path, headers, body, writer)
            self.arrivals.append(path)
            async with self._cond:
                self._held.append(item)
                self._cond.notify_all()
            await item.done.wait()
        except (asyncio.CancelledError, ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _drain(self) -> None:
        while True:
            async with self._cond:
                try:
                    await asyncio.wait_for(
                        self._cond.wait_for(
                            lambda: len(self._held) >= self.group_size or self._flushing.is_set()
                        ),
                        timeout=self.timeout,
                    )
                except TimeoutError:
                    pass
                if not self._held and not self._flushing.is_set():
                    continue
                batch, self._held = self._held, []
                self._flushing.clear()
            self.releases += 1
            self.release_log.append(len(batch))
            await asyncio.gather(*(self._forward(item) for item in batch))

    async def _forward(self, item: _Held) -> None:
        assert self._client is not None
        try:
            response = await self._client.request(
                item.method,
                f"{self.target_base}{item.path}",
                headers={k: v for k, v in item.headers.items() if k not in {"host", "content-length"}},
                content=item.body,
            )
            body = response.content
            status_line = f"HTTP/1.1 {response.status_code} {response.reason_phrase}\r\n"
            headers = "".join(
                f"{name}: {value}\r\n"
                for name, value in response.headers.multi_items()
                if name.lower() not in _HOP_BY_HOP
            )
            payload = (
                f"{status_line}{headers}content-length: {len(body)}\r\n"
                f"connection: close\r\n\r\n"
            ).encode("latin-1") + body
            item.writer.write(payload)
            await item.writer.drain()
        except Exception:
            try:
                item.writer.write(b"HTTP/1.1 502 Bad Gateway\r\ncontent-length: 0\r\n\r\n")
                await item.writer.drain()
            except Exception:
                pass
        finally:
            item.done.set()
