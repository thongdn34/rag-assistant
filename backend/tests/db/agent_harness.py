"""Shared agent test harness: seeded chat documents, the Postgres checkpointer, an `AgentService` factory
(mock chat model + in-process MCP app), run helpers and the chat API client. Used by `test_chat_db.py`
and `test_learning_db.py`; the fixtures are registered for `tests/db` in `conftest.py`."""

import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette

from app.agent.checkpoint import open_checkpointer
from app.agent.events import EventBus, StoredEvent
from app.agent.graph import AgentDeps
from app.agent.service import AgentService
from app.agent.tools import McpToolClient
from app.api.chat import get_agent_service
from app.api.deps import get_db, get_session_factory
from app.core.settings import get_settings
from app.embeddings import HashEmbeddings
from app.ingestion import ingest_document
from app.learning import RetrievedContext
from app.llm.chat import ChatModel
from app.llm.mock_chat import MockChatModel, MockVariant
from app.main import create_app
from app.models import (
    AuditLog,
    Document,
    Run,
    User,
)
from app.policy import UserContext
from scripts.seed import seed_documents
from tests.db.conftest import _libpq_url, user_context
from tests.mcp_client import BASE_URL

SPEC_ORIGINAL = "originals/spec-mhc-a-concrete-foundation.pdf"
SPEC_TITLE = "Chỉ dẫn kỹ thuật: Thi công và nghiệm thu bê tông móng – Dự án MHC-A"
NOTICE = "notice-tet-2027.pdf"
TEXT_DOCS = {
    "method-statement-rebar.pdf",
    "hr-leave-policy.pdf",
    "hr-salary-policy.pdf",
    "safety-plan-mhc-b.pdf",
}

# --- fixtures ------------------------------------------------------------------------------------


@pytest.fixture
async def users(session: AsyncSession, seeded: None) -> dict[str, UserContext]:
    return {name: await user_context(session, name) for name in ("an.nguyen", "lan.tran", "minh.le")}


@pytest.fixture
async def chat_docs(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None, offline_env: Path
) -> dict[str, Document]:
    """Seed text documents + the Tết notice, and the text-layer original of the scanned spec."""
    async with sessionmaker() as s:
        rows = await seed_documents(s, only=TEXT_DOCS | {NOTICE}, embeddings=HashEmbeddings())
        admin_id = (await s.execute(select(User.id).where(User.username == "minh.le"))).scalar_one()
        path = get_settings().seed_dir / SPEC_ORIGINAL
        spec = await ingest_document(
            s,
            file_path=path,
            title=SPEC_TITLE,
            filename=path.name,
            mime="application/pdf",
            project_code="MHC-A",
            doc_type="spec",
            acl_group="project-MHC-A",
            uploaded_by=admin_id,
            embeddings=HashEmbeddings(),
        )
    assert spec.status == "ready"
    docs = {doc.filename: doc for doc in rows}
    docs["spec"] = spec
    return docs


@pytest.fixture
async def checkpointer(database_url: str) -> AsyncIterator[AsyncPostgresSaver]:
    async with open_checkpointer(_libpq_url(database_url)) as saver:
        yield saver


ServiceFactory = Callable[..., AgentService]


@pytest.fixture
async def make_service(
    sessionmaker: async_sessionmaker[AsyncSession],
    mcp_app: Starlette,
    checkpointer: AsyncPostgresSaver,
    chat_docs: dict[str, Document],
) -> AsyncIterator[ServiceFactory]:
    created: list[AgentService] = []

    def _make(
        variant: MockVariant = "default",
        *,
        retrieve: Callable[..., Awaitable[RetrievedContext]] | None = None,
        saver: AsyncPostgresSaver | None = None,
    ) -> AgentService:
        extra: dict[str, Any] = {"retrieve_context": retrieve} if retrieve else {}
        deps = AgentDeps(
            session_factory=sessionmaker,
            chat=ChatModel(model=MockChatModel(variant=variant), model_id="mock"),
            mcp=McpToolClient(BASE_URL, transport=httpx.ASGITransport(app=mcp_app)),
            events=EventBus(sessionmaker),
            **extra,
        )
        service = AgentService(deps, saver or checkpointer)
        created.append(service)
        return service

    yield _make
    for service in created:
        await service.wait_background()
        await service.aclose()


@dataclass
class Outcome:
    run: Run
    events: list[StoredEvent]

    def of(self, type_: str) -> list[dict[str, Any]]:
        return [e.data for e in self.events if e.type == type_]

    @property
    def types(self) -> list[str]:
        return [e.type for e in self.events]

    @property
    def final(self) -> dict[str, Any]:
        found = self.of("message.final")
        assert len(found) == 1, self.types
        return found[0]


async def _outcome(service: AgentService, run_id: uuid.UUID) -> Outcome:
    async with service.session_factory() as s:
        run = await s.get(Run, run_id)
        assert run is not None
    events = await service.events.events_after(run_id, 0, limit=1000)
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    return Outcome(run=run, events=events)


async def _run(
    service: AgentService, ctx: UserContext, message: str, conversation_id: uuid.UUID | None = None
) -> Outcome:
    run_id, _ = await service.start_run(ctx, message, conversation_id)
    await service.wait(run_id)
    return await _outcome(service, run_id)


async def _resume(
    service: AgentService, ctx: UserContext, run_id: uuid.UUID, approve: bool, comment: str | None = None
) -> Outcome:
    pending = (await service.events.events_after(run_id, 0))[-1]
    approval_id = pending.data.get("approval_id", "none")
    await service.resume_run(ctx, run_id, approval_id=approval_id, approve=approve, comment=comment)
    await service.wait(run_id)
    return await _outcome(service, run_id)


async def _audit(session: AsyncSession, run_id: uuid.UUID, event: str | None = None) -> list[AuditLog]:
    stmt = select(AuditLog).where(AuditLog.run_id == run_id).order_by(AuditLog.ts)
    if event is not None:
        stmt = stmt.where(AuditLog.event == event)
    return list((await session.execute(stmt)).scalars())


def _tools_called(outcome: Outcome) -> list[str]:
    return [e["tool"] for e in outcome.of("tool.call")]


@pytest.fixture
async def api(
    sessionmaker: async_sessionmaker[AsyncSession], make_service: ServiceFactory
) -> AsyncIterator[tuple[AsyncClient, AgentService]]:
    service = make_service()
    app = create_app()

    async def _get_db() -> AsyncIterator[AsyncSession]:
        async with sessionmaker() as s:
            yield s

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_session_factory] = lambda: sessionmaker
    app.dependency_overrides[get_agent_service] = lambda: service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, service


async def _auth(client: AsyncClient, username: str) -> dict[str, str]:
    response = await client.post("/auth/demo-login", json={"username": username})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def _parse_sse(body: str) -> list[tuple[int, str, dict[str, Any]]]:
    events: list[tuple[int, str, dict[str, Any]]] = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            if line.startswith(":") or ":" not in line:
                continue
            key, _, value = line.partition(":")
            fields[key] = value.removeprefix(" ")
        if "event" in fields:
            events.append((int(fields["id"]), fields["event"], json.loads(fields["data"])))
    return events
