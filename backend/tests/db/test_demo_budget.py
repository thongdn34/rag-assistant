"""Daily token budget inside a run and around failed calls; the alert webhook URL stays out of the logs."""

import asyncio
import hashlib
import io
import logging
import threading
import uuid
from collections.abc import AsyncIterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium  # pyright: ignore[reportMissingTypeStubs]
import pytest
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGenerationChunk
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.applications import Starlette

from app.agent import graph
from app.api.deps import get_db
from app.audit import DAILY_BUDGET_BLOCKED, record_usage, usage_counter
from app.audit.usage import _post  # pyright: ignore[reportPrivateUsage]
from app.core.logging import configure_logging
from app.core.security import create_service_token
from app.core.settings import get_settings
from app.extraction.service import extract_acceptance_record
from app.llm import structured
from app.llm.chat import ChatModel
from app.llm.mock_chat import MockChatModel
from app.llm.structured import LLMError, StructuredRequest, StructuredResult, generate_structured
from app.main import create_app
from app.mcp_main import create_app as create_mcp_app
from app.models import AuditLog, Document, DocumentPage, LlmUsage, Message, Rfi, RunStep
from app.policy import UserContext
from tests.db.agent_harness import ServiceFactory, _auth, _resume, _run  # pyright: ignore[reportPrivateUsage]
from tests.db.conftest import user_context
from tests.mcp_client import call_tool, running, text_of

RFI_QUESTION = "Lập RFI cho sai khác cao độ đáy móng trục 3 so với bản vẽ kết cấu dự án MHC-A"


@pytest.fixture
async def budget(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """A daily budget far above what a test uses, and an empty counter."""
    monkeypatch.setenv("DAILY_TOKEN_BUDGET", "1000000")
    get_settings.cache_clear()
    await session.execute(delete(LlmUsage))
    await session.commit()
    yield
    await session.execute(delete(LlmUsage))
    await session.commit()


async def _used(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.coalesce(func.sum(LlmUsage.tokens), 0))) or 0)


async def _spend_all(session: AsyncSession) -> None:
    await record_usage(session, 1_000_000)
    await session.commit()


async def _llm_steps(session: AsyncSession, run_id: uuid.UUID) -> int:
    query = select(func.count()).where(RunStep.run_id == run_id, RunStep.kind == "llm")
    return int(await session.scalar(query) or 0)


async def _blocks(session: AsyncSession, run_id: uuid.UUID) -> int:
    query = select(func.count()).where(AuditLog.run_id == run_id, AuditLog.event == "budget_block")
    return int(await session.scalar(query) or 0)


@pytest.mark.parametrize("approve", [True, False])
async def test_a_resumed_run_stops_at_the_budget_and_reports_what_was_written(
    approve: bool,
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    session: AsyncSession,
    budget: None,
) -> None:
    service = make_service()
    paused = await _run(service, users["an.nguyen"], RFI_QUESTION)
    assert paused.run.status == "awaiting_approval"
    assert await _used(session) == paused.run.tokens_in + paused.run.tokens_out > 0
    turns = await _llm_steps(session, paused.run.id)
    rfis = await session.scalar(select(func.count()).select_from(Rfi)) or 0

    await _spend_all(session)
    out = await _resume(service, users["an.nguyen"], paused.run.id, approve=approve)

    assert out.run.status == "denied"
    assert out.of("run.failed") == [{"error": DAILY_BUDGET_BLOCKED}]
    assert await _llm_steps(session, out.run.id) == turns, "no model call after the budget is spent"
    assert await _blocks(session, out.run.id) == 1
    assert await session.scalar(select(func.count()).select_from(Rfi)) == rfis + int(approve)
    stored = (
        await session.scalars(
            select(Message.content).where(Message.run_id == out.run.id, Message.role == "assistant")
        )
    ).all()
    if approve:  # the RFI exists, so the user is told, also when the conversation is reopened
        assert "Đã tạo RFI số" in out.final["text"] and DAILY_BUDGET_BLOCKED in out.final["text"]
        assert list(stored) == [out.final["text"]]
    else:
        assert not out.of("message.final") and not stored


async def test_no_citation_repair_turn_once_the_budget_is_spent(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    session: AsyncSession,
    budget: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = iter([False, False, False])  # guard, search turn, answer turn; spent from then on

    async def spent_after_the_answer(session: AsyncSession) -> bool:
        return next(answers, True)

    monkeypatch.setattr(graph, "daily_budget_spent", spent_after_the_answer)
    out = await _run(make_service("omit_citations_first"), users["an.nguyen"], "Quy định về bê tông móng?")
    assert out.run.status == "completed", out.types
    assert out.final["text"] and await _llm_steps(session, out.run.id) == 2


class _Truncated:
    """A model whose answer is cut off: billed, then an error."""

    async def generate(self, request: StructuredRequest) -> StructuredResult:  # type: ignore[type-arg]
        raise LLMError("structured output truncated (max_tokens)", tokens=46_000)


async def test_a_failed_extraction_is_still_counted(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None, offline_env: Path, budget: None
) -> None:
    async with sessionmaker() as s:
        document = Document(
            title="Biên bản",
            filename="b.pdf",
            mime="application/pdf",
            doc_type="acceptance_record",
            acl_group="project-MHC-A",
            project_code="MHC-A",
            status="ready",
            page_count=1,
        )
        s.add(document)
        await s.flush()
        s.add(DocumentPage(document_id=document.id, page_no=1, text="Biên bản nghiệm thu"))
        await s.commit()
    async with sessionmaker() as s:
        ctx = await user_context(s, "an.nguyen")
        with pytest.raises(LLMError):
            await extract_acceptance_record(s, ctx, document.id, llm=_Truncated())
        await s.rollback()  # what the API does with a failed extraction
        assert await _used(s) == 46_000
        await s.delete(await s.get_one(Document, document.id))
        await s.commit()


class _Answer(BaseModel):
    value: str


class _Hanging:
    async def generate(self, request: StructuredRequest) -> StructuredResult:  # type: ignore[type-arg]
        await asyncio.sleep(30)
        raise AssertionError("cancelled before this")


async def test_a_timed_out_reflection_call_is_committed(
    sessionmaker: async_sessionmaker[AsyncSession], session: AsyncSession, budget: None
) -> None:
    """The reflection timeout cancels the call; the count must still reach the database."""
    call = generate_structured(
        model="light",
        system="s" * 300,
        user="u" * 600,
        schema=_Answer,
        llm=_Hanging(),
        on_usage=usage_counter(sessionmaker),
    )
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(call, timeout=0.1)
    assert await _used(session) == 300


_STALLED = asyncio.Event()


class _StallingModel(MockChatModel):
    """Streams some text, then never finishes."""

    async def _astream(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> AsyncIterator[ChatGenerationChunk]:
        yield ChatGenerationChunk(message=AIMessageChunk(content="Đang trả lời " * 20))
        _STALLED.set()
        await asyncio.sleep(30)


async def test_a_turn_cancelled_by_shutdown_is_counted(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    session: AsyncSession,
    budget: None,
) -> None:
    _STALLED.clear()
    service = make_service()
    service.deps.chat = ChatModel(model=_StallingModel(), model_id="mock")
    await service.start_run(users["an.nguyen"], "Quy định về bê tông móng?")
    await asyncio.wait_for(_STALLED.wait(), timeout=10)
    await service.aclose()
    assert await _used(session) > 0


async def test_extract_tool_refuses_when_the_budget_is_spent(
    mcp_app: Starlette, users: dict[str, UserContext], session: AsyncSession, budget: None
) -> None:
    await _spend_all(session)
    run_id = uuid.uuid4()
    token = create_service_token(users["an.nguyen"], run_id)
    result = await call_tool(
        mcp_app, token, "extract", "acceptance_record", {"document_id": str(uuid.uuid4())}
    )
    assert result.isError and text_of(result) == DAILY_BUDGET_BLOCKED
    assert await _blocks(session, run_id) == 1


async def test_alert_webhook_url_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    received: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            received.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    httpx_logger = logging.getLogger("httpx")
    previous = httpx_logger.level, httpx_logger.disabled
    # The mcp process never imports langfuse, which quiets httpx as a side effect in the api. (`disabled`
    # is left over from alembic's logging config, which earlier DB tests run in-process.)
    httpx_logger.setLevel(logging.NOTSET)
    httpx_logger.disabled = False
    try:
        configure_logging()
        with caplog.at_level(logging.INFO):
            await _post(f"http://127.0.0.1:{server.server_address[1]}/services/SECRETTOKEN", "half spent")
    finally:
        httpx_logger.setLevel(previous[0])
        httpx_logger.disabled = previous[1]
        server.shutdown()
    assert received == ["/services/SECRETTOKEN"]
    assert "SECRETTOKEN" not in caplog.text


class _SlowMock(structured.MockStructuredLLM):
    async def generate[T: BaseModel](self, request: StructuredRequest[T]) -> StructuredResult[T]:
        await asyncio.sleep(0.5)
        return await super().generate(request)


@pytest.fixture
async def pooled(database_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A real pool with two connections and no overflow, so a request that needs a second one is seen."""
    engine = create_async_engine(database_url, pool_size=2, max_overflow=0, pool_timeout=3)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _ready_scan(session: AsyncSession, data: bytes) -> uuid.UUID:
    """An already ingested acceptance record with the bytes `data` (a re-upload returns it)."""
    document = Document(
        title="Biên bản",
        filename="b.pdf",
        mime="application/pdf",
        doc_type="acceptance_record",
        acl_group="project-MHC-A",
        project_code="MHC-A",
        status="ready",
        page_count=1,
        sha256=hashlib.sha256(data).hexdigest(),
    )
    session.add(document)
    await session.flush()
    session.add(DocumentPage(document_id=document.id, page_no=1, text="Biên bản nghiệm thu"))
    await session.commit()
    return document.id


@pytest.mark.parametrize("via", ["api", "mcp"])
async def test_concurrent_extractions_hold_no_connection_during_the_model_call(
    via: str,
    client: AsyncClient,
    pooled: async_sessionmaker[AsyncSession],
    users: dict[str, UserContext],
    session: AsyncSession,
    offline_env: Path,
    budget: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(structured, "get_structured_llm", _SlowMock)
    buffer = io.BytesIO()
    pdf = pdfium.PdfDocument.new()
    pdf.new_page(200, 200 + len(via))  # distinct bytes per case
    pdf.save(buffer)
    pdf.close()
    data = buffer.getvalue()
    document_id = await _ready_scan(session, data)
    usage_before = await _used(session)

    if via == "api":
        headers = await _auth(client, "an.nguyen")

        async def _get_db() -> AsyncIterator[AsyncSession]:
            async with pooled() as s:
                yield s

        app = create_app()
        app.dependency_overrides[get_db] = _get_db
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:

            async def extract_once() -> None:
                response = await c.post(
                    "/extract/acceptance-record",
                    headers=headers,
                    data={"project_code": "MHC-A"},
                    files={"file": ("b.pdf", data, "application/pdf")},
                )
                assert response.status_code == 200, response.text

            await extract_once()
            one = await _used(session) - usage_before
            await asyncio.gather(extract_once(), extract_once())
    else:
        async with running(create_mcp_app(session_factory=pooled)) as app:

            async def extract_once() -> None:
                token = create_service_token(users["an.nguyen"], uuid.uuid4())
                args = {"document_id": str(document_id)}
                result = await call_tool(app, token, "extract", "acceptance_record", args)
                assert not result.isError, text_of(result)

            await extract_once()
            one = await _used(session) - usage_before
            await asyncio.gather(extract_once(), extract_once())

    assert one > 0
    assert await _used(session) - usage_before == 3 * one, "every model call is counted"
    await session.delete(await session.get_one(Document, document_id))
    await session.commit()
