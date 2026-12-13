"""Langfuse tracing against a local collector: nothing that was said leaves with the default settings."""

import gzip
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.core.settings import get_settings
from app.llm.tracing import shutdown_tracing, tracing_callbacks
from app.policy import UserContext
from tests.db.agent_harness import ServiceFactory, _run  # pyright: ignore[reportPrivateUsage]

QUESTION = "Công ty nghỉ Tết Nguyên đán 2027 từ ngày nào đến ngày nào?"


@pytest.fixture
def collector() -> Iterator[tuple[str, list[bytes]]]:
    bodies: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length", 0)))
            bodies.append(gzip.decompress(body) if self.headers.get("content-encoding") == "gzip" else body)
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", bodies
    server.shutdown()


def test_tracing_is_off_without_keys() -> None:
    assert tracing_callbacks(get_settings()) == []


async def test_traces_carry_no_content(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    collector: tuple[str, list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, bodies = collector
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setenv("LANGFUSE_HOST", host)
    get_settings.cache_clear()
    service = make_service()
    service.deps.callbacks = tracing_callbacks(get_settings())

    out = await _run(service, users["an.nguyen"], QUESTION)
    shutdown_tracing(get_settings())

    sent = b"".join(bodies)
    assert out.run.status == "completed"
    assert b"[redacted]" in sent
    answer = out.final["text"]
    for secret in (QUESTION, answer[:40], "Nguyễn Văn An", "untrusted_document"):
        assert secret.encode() not in sent, secret
