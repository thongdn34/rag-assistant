"""Langfuse tracing against a local collector: nothing that was said leaves with the default settings.

Every test uses its own public key: the SDK keeps one set of resources (and one endpoint) per key.
"""

import base64
import contextlib
import gzip
import json
import threading
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.documents import Document
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from langchain_core.retrievers import BaseRetriever
from langchain_core.runnables import RunnableConfig, RunnableLambda
from langchain_core.tools import ToolException, tool
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette

from app.core.settings import get_settings
from app.learning import RetrievedContext
from app.llm.tracing import shutdown_tracing, tracing_callbacks
from app.mcp_main import create_app as create_mcp_app
from app.policy import UserContext
from tests.db.agent_harness import ServiceFactory, _resume, _run  # pyright: ignore[reportPrivateUsage]
from tests.db.test_erp_db import FakeBrowser
from tests.mcp_client import running

QUESTION = "Công ty nghỉ Tết Nguyên đán 2027 từ ngày nào đến ngày nào?"
RFI_QUESTION = "Lập RFI cho sai khác cao độ đáy móng trục 3 so với bản vẽ kết cấu dự án MHC-A"


@dataclass
class Collector:
    """A stand-in Langfuse server that keeps every request."""

    host: str = ""
    paths: list[str] = field(default_factory=lambda: [])
    bodies: list[bytes] = field(default_factory=lambda: [])

    def sent(self) -> bytes:
        return b"".join(self.bodies)


@pytest.fixture
def collector() -> Iterator[Collector]:
    seen = Collector()

    class Handler(BaseHTTPRequestHandler):
        def _handle(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length", 0)))
            if self.headers.get("content-encoding") == "gzip":
                body = gzip.decompress(body)
            seen.paths.append(f"{self.command} {self.path}")
            seen.bodies.append(body)
            reply = b""
            if self.path.startswith("/api/public/media"):  # ask for the upload, like the real server
                media_id = base64.urlsafe_b64encode(
                    bytes.fromhex(_hex(json.loads(body)["sha256Hash"]))
                ).decode()[:22]
                reply = json.dumps({"mediaId": media_id, "uploadUrl": f"{seen.host}/upload"}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        do_POST = do_PUT = do_PATCH = _handle

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    seen.host = f"http://127.0.0.1:{server.server_address[1]}"
    yield seen
    server.shutdown()


def _hex(sha256_b64: str) -> str:
    return base64.b64decode(sha256_b64).hex()


def _tracing(
    monkeypatch: pytest.MonkeyPatch, collector: Collector, key: str, *, capture: bool = False
) -> list[BaseCallbackHandler]:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", f"pk-lf-{key}")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setenv("LANGFUSE_HOST", collector.host)
    monkeypatch.setenv("LANGFUSE_CAPTURE_CONTENT", "true" if capture else "false")
    # The api sets this itself when content is off; registered here so that the test restores it.
    monkeypatch.setenv("LANGFUSE_MEDIA_UPLOAD_ENABLED", "true")
    get_settings.cache_clear()
    return tracing_callbacks(get_settings())


def _assert_absent(collector: Collector, *secrets: str) -> None:
    sent = collector.sent()
    assert sent, "nothing was exported"
    for secret in secrets:
        assert secret.encode() not in sent, secret


def test_tracing_is_off_without_keys() -> None:
    assert tracing_callbacks(get_settings()) == []


async def test_traces_carry_no_content(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    collector: Collector,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = make_service()
    service.deps.callbacks = _tracing(monkeypatch, collector, "answer")

    out = await _run(service, users["an.nguyen"], QUESTION)
    shutdown_tracing(get_settings())

    assert out.run.status == "completed"
    assert b"[redacted]" in collector.sent()
    answer = out.final["text"]
    _assert_absent(collector, QUESTION, answer[:40], "Nguyễn Văn An", "untrusted_document")


async def test_approval_and_resume_carry_no_tool_arguments(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    collector: Collector,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = make_service()
    service.deps.callbacks = _tracing(monkeypatch, collector, "approval")

    paused = await _run(service, users["an.nguyen"], RFI_QUESTION)
    assert paused.run.status == "awaiting_approval"
    args = paused.of("approval.required")[0]["args"]
    done = await _resume(service, users["an.nguyen"], paused.run.id, approve=True)
    shutdown_tracing(get_settings())

    assert done.run.status == "completed"
    assert b"GraphInterrupt" in collector.sent()  # the pause stays visible, as its type only
    _assert_absent(collector, "Interrupt(", RFI_QUESTION, args["title"], args["description"][:30], "MHC-A")


class TestBrowserAgentTools:
    """The ERP tools: what the user typed about a person, and what the ERP page showed."""

    @pytest.fixture
    def browser(self) -> FakeBrowser:
        return FakeBrowser()

    @pytest.fixture
    async def mcp_app(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        seeded: None,
        offline_env: Path,
        browser: FakeBrowser,
    ) -> AsyncIterator[Starlette]:
        async with running(create_mcp_app(session_factory=sessionmaker, browser=browser)) as app:
            yield app

    async def test_a_timesheet_leaves_no_personal_data_in_the_trace(
        self,
        make_service: ServiceFactory,
        browser: FakeBrowser,
        users: dict[str, UserContext],
        collector: Collector,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        service = make_service()
        service.deps.callbacks = _tracing(monkeypatch, collector, "erp")
        message = (
            "Chấm công 8 giờ ngày 2026-12-11 cho dự án MHC-A, "
            "công việc: họp với chị Lê Thị Kín, điện thoại 0900000123."
        )

        paused = await _run(service, users["an.nguyen"], message)
        assert paused.run.status == "awaiting_approval"
        args = paused.of("approval.required")[0]["args"]
        done = await _resume(service, users["an.nguyen"], paused.run.id, approve=True)
        shutdown_tracing(get_settings())

        assert done.run.status == "completed" and len(browser.submits()) == 1
        assert "0900000123" in args["task"] and args["employee_code"] == "NV001"
        assert b"erp" in collector.sent()  # the calls stay visible by name
        _assert_absent(
            collector, "Lê Thị Kín", "0900000123", "NV001", "Nguyễn Văn An", "GHI CHÚ", "TS-0007", "MHC-A"
        )


async def test_a_failed_node_sends_the_error_type_only(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    collector: Collector,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken_retrieve(session: AsyncSession, ctx: UserContext, query: str) -> RetrievedContext:
        # A database error quotes the bound value twice: in the driver message and in `[parameters: …]`.
        await session.execute(text("SELECT CAST(:q AS integer)"), {"q": query})
        raise AssertionError("unreachable")

    service = make_service(retrieve=broken_retrieve)
    service.deps.callbacks = _tracing(monkeypatch, collector, "failing-node")

    out = await _run(service, users["an.nguyen"], "SECRETQUESTION lương 45000000")
    shutdown_tracing(get_settings())

    assert out.run.status == "failed"
    assert b"DataError" in collector.sent()
    _assert_absent(collector, "SECRETQUESTION", "45000000", "SELECT CAST")


class _BrokenModel(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "broken"

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        raise RuntimeError("SECRETMODELERROR")


class _BrokenRetriever(BaseRetriever):
    def _get_relevant_documents(self, query: str, **kwargs: Any) -> list[Document]:
        raise RuntimeError(f"SECRETRETRIEVERERROR {query}")


@tool
def failing_tool(value: str) -> str:
    """Raise with the argument in the message."""
    raise ValueError(f"SECRETTOOLERROR {value}")


@tool
def refusing_tool(value: str) -> str:
    """Fail the way a handled tool error does: an error ToolMessage."""
    raise ToolException(f"SECRETTOOLMESSAGE {value}")


refusing_tool.handle_tool_error = True


async def test_every_callback_path_is_redacted(collector: Collector, monkeypatch: pytest.MonkeyPatch) -> None:
    config: RunnableConfig = {
        "callbacks": _tracing(monkeypatch, collector, "paths"),
        "tags": ["SECRETTAG"],
        "metadata": {
            "note": "SECRETMETADATA",
            "langfuse_user_id": "SECRETUSERID",
            "langfuse_session_id": "SECRETSESSION",
            "langfuse_tags": ["SECRETLANGFUSETAG"],
        },
    }
    identity: RunnableLambda[str, str] = RunnableLambda(lambda value: value)
    await identity.ainvoke("SECRETCHAININPUT", config)
    for runnable, value in (
        (_BrokenModel(), "SECRETPROMPT"),
        (_BrokenRetriever(), "SECRETQUERY"),
        (failing_tool, {"value": "SECRETARGUMENT"}),
    ):
        with contextlib.suppress(RuntimeError, ValueError):
            await runnable.ainvoke(value, config)  # pyright: ignore[reportUnknownMemberType, reportArgumentType]
    message = await refusing_tool.ainvoke(
        {"type": "tool_call", "id": "call_1", "name": "refusing_tool", "args": {"value": "SECRETCALLARG"}},
        config,
    )
    assert message.status == "error"
    shutdown_tracing(get_settings())

    sent = collector.sent()
    assert b"RuntimeError" in sent and b"ValueError" in sent
    assert b"SECRET" not in sent, sent[sent.find(b"SECRET") - 200 : sent.find(b"SECRET") + 40]


async def test_data_uris_are_not_uploaded(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    collector: Collector,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = base64.b64encode(b"SECRETMEDIA").decode()
    service = make_service()
    service.deps.callbacks = _tracing(monkeypatch, collector, "media")

    await _run(service, users["an.nguyen"], f"data:text/plain;base64,{payload}")
    shutdown_tracing(get_settings())

    assert not [path for path in collector.paths if "media" in path or "upload" in path], collector.paths
    _assert_absent(collector, payload, "SECRETMEDIA")


async def test_anthropic_sdk_spans_carry_no_content(
    collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Anthropic SDK traces its own calls into the tracer provider that Langfuse registers."""
    monkeypatch.setenv("ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE", "content")
    _tracing(monkeypatch, collector, "sdk-spans")

    def reply(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-test-model",
                "content": [{"type": "text", "text": "SECRETANSWER"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 12, "output_tokens": 3},
            },
        )

    client = anthropic.AsyncAnthropic(
        api_key="test-key",
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(reply)),
    )
    await client.messages.create(
        model="claude-test-model",
        max_tokens=16,
        system="SECRETSYSTEM",
        messages=[{"role": "user", "content": "SECRETUSERTURN"}],
    )
    shutdown_tracing(get_settings())

    assert b"claude-test-model" in collector.sent()
    _assert_absent(collector, "SECRET")


async def test_capture_on_sends_content(collector: Collector, monkeypatch: pytest.MonkeyPatch) -> None:
    """The control for the assertions above: with capture on, the collector does see the text."""
    callbacks = _tracing(monkeypatch, collector, "capture", capture=True)
    identity: RunnableLambda[str, str] = RunnableLambda(lambda value: value)
    await identity.ainvoke("SECRETCHAININPUT", {"callbacks": callbacks})
    shutdown_tracing(get_settings())
    assert b"SECRETCHAININPUT" in collector.sent()
