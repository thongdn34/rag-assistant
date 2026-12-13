"""The forward proxy every Chromium request has to pass: the second, independent layer of the allowlist.

Playwright routes see only the first URL of a redirect chain. The browser is therefore started with this
proxy for all traffic (loopback included), and the proxy applies the same `RequestGuard` to every request
it receives, redirect hops and subresources alike. One request per connection; `CONNECT` (https, ws) is
refused because the only allowed origin is plain http.
"""

import asyncio
import contextlib
from types import TracebackType

from guard import BlockedLog, RequestGuard

MAX_HEAD = 32 * 1024
MAX_BODY = 64 * 1024
MAX_RESPONSE = 5 * 1024 * 1024
TIMEOUT_S = 15.0
_DROPPED_HEADERS = {
    "connection",
    "content-length",
    "expect",
    "host",
    "keep-alive",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


def _reply(status: str) -> bytes:
    return f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode("ascii")


class EgressProxy:
    def __init__(self, guard: RequestGuard, blocked: BlockedLog) -> None:
        self.guard = guard
        self.blocked = blocked
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"

    async def __aenter__(self) -> "EgressProxy":
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=MAX_HEAD)
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        assert self._server is not None
        self._server.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self._server.wait_closed()

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        try:
            async with asyncio.timeout(TIMEOUT_S):
                await self._serve(reader, writer)
        except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass  # a broken or cancelled browser request: nothing to forward
        finally:
            self._tasks.discard(task)
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
        method, target, _ = head[0].split(" ", 2)
        headers = [line.split(":", 1) for line in head[1:] if ":" in line]
        values = {name.strip().lower(): value.strip() for name, value in headers}
        if method == "CONNECT":
            self.blocked.add(method, f"https://{target}", "off_origin")
            writer.write(_reply("403 Forbidden"))
            return await writer.drain()
        length = int(values.get("content-length", "0"))
        if "transfer-encoding" in values or not 0 <= length <= MAX_BODY:
            self.blocked.add(method, target, "body")
            writer.write(_reply("403 Forbidden"))
            return await writer.drain()
        body = await reader.readexactly(length)
        reason = self.guard.check(method, target, body)
        if reason is not None:
            self.blocked.add(method, target, reason)
            writer.write(_reply("403 Forbidden"))
            return await writer.drain()
        await self._forward(method, target, headers, body, writer)

    async def _forward(
        self, method: str, target: str, headers: list[list[str]], body: bytes, writer: asyncio.StreamWriter
    ) -> None:
        origin = self.guard.origin
        # The guard accepted the URL, so it starts with "<scheme>://<netloc>"; keep path and query as sent.
        rest = target.split("://", 1)[1]
        slash = rest.find("/")
        path = rest[slash:] if slash >= 0 else "/"
        lines = [f"{method} {path} HTTP/1.1", f"Host: {origin.netloc}"]
        lines += [
            f"{name.strip()}: {value.strip()}"
            for name, value in headers
            if name.strip().lower() not in _DROPPED_HEADERS
        ]
        if body or method == "POST":
            lines.append(f"Content-Length: {len(body)}")
        lines.append("Connection: close")
        upstream_reader, upstream = await asyncio.open_connection(origin.host, origin.port)
        try:
            upstream.write("\r\n".join(lines).encode("latin-1") + b"\r\n\r\n" + body)
            await upstream.drain()
            relayed = 0
            while chunk := await upstream_reader.read(64 * 1024):
                relayed += len(chunk)
                if relayed > MAX_RESPONSE:
                    break
                writer.write(chunk)
                await writer.drain()
        finally:
            upstream.close()
