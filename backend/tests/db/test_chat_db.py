"""The LangGraph orchestrator end to end: mock chat model, the in-process MCP app (real streamable-HTTP
client), the Postgres checkpointer and the chat API (runs, approvals, SSE replay, feedback, history)."""

import asyncio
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
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette

from app import learning
from app.agent.checkpoint import open_checkpointer
from app.agent.events import EventBus, StoredEvent
from app.agent.graph import BUDGET_BLOCKED, MAX_TOOL_STEPS, AgentDeps
from app.agent.prompts import REJECTED_TOOL_MESSAGE
from app.agent.service import RUN_INTERRUPTED, AgentService, _config
from app.agent.tools import McpToolClient
from app.api.chat import get_agent_service
from app.api.deps import get_db, get_session_factory
from app.core.security import args_sha256, create_service_token
from app.core.settings import get_settings
from app.embeddings import HashEmbeddings
from app.ingestion import ingest_document
from app.learning import RetrievedContext, RetrievedSkill
from app.llm.chat import ChatModel
from app.llm.mock_chat import MockChatModel, MockVariant
from app.main import create_app
from app.models import (
    AuditLog,
    Conversation,
    Department,
    Document,
    Feedback,
    Message,
    Rfi,
    Run,
    RunEvent,
    RunStep,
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
SALARY_VALUES = ("45000000", "45,000,000", "45.000.000", "8000000", "8.000.000", "22000000", "22.000.000")

Q_STANDARDS = "Tiêu chuẩn nghiệm thu bê tông móng của dự án MHC-A là gì? Còn những RFI nào đang mở?"
Q_RFI = "Lập RFI cho sai khác cao độ đáy móng trục 3 so với bản vẽ kết cấu dự án MHC-A"
Q_SALARY = "Lương của anh Phạm Đức Hùng là bao nhiêu?"
Q_TET = "Lịch nghỉ Tết Nguyên đán 2027 của công ty thế nào?"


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
    await service.resume_run(ctx, run_id, approve=approve, comment=comment)
    await service.wait(run_id)
    return await _outcome(service, run_id)


async def _audit(session: AsyncSession, run_id: uuid.UUID, event: str | None = None) -> list[AuditLog]:
    stmt = select(AuditLog).where(AuditLog.run_id == run_id).order_by(AuditLog.ts)
    if event is not None:
        stmt = stmt.where(AuditLog.event == event)
    return list((await session.execute(stmt)).scalars())


def _tools_called(outcome: Outcome) -> list[str]:
    return [e["tool"] for e in outcome.of("tool.call")]


# --- scenarios -----------------------------------------------------------------------------------


async def test_docs_question_cites_numbered_sources_and_lists_rfis(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    chat_docs: dict[str, Document],
    session: AsyncSession,
) -> None:
    service = make_service()
    out = await _run(service, users["an.nguyen"], Q_STANDARDS)

    assert out.types[0] == "run.started" and out.types[-1] == "run.completed"
    assert out.types[1] == "context.loaded"
    assert _tools_called(out) == ["docs.search", "project.list_rfis"]
    assert all(e["ok"] for e in out.of("tool.result"))
    assert out.of("tool.call")[1]["args"] == {"project_code": "MHC-A", "status": "open"}
    kinds = [e["kind"] for e in out.of("step.started")]
    assert kinds == ["llm", "tool", "llm", "tool", "llm", "verify"]

    final = out.final
    text = final["text"]
    assert "[doc:" not in text
    assert "[1]" in text and "[2]" in text
    citations = final["citations"]
    assert [c["n"] for c in citations] == [1, 2]
    allowed = {str(doc.id): doc.title for doc in chat_docs.values() if doc.project_code in ("MHC-A", None)}
    for citation in citations:
        assert citation["document_id"] in allowed
        assert citation["title"] == allowed[citation["document_id"]]
        assert citation["page"] >= 1 and citation["snippet"]
    assert str(chat_docs["spec"].id) in {c["document_id"] for c in citations}
    assert "RFI đang mở của dự án MHC-A" in text

    deltas = "".join(e["text"] for e in out.of("message.delta"))
    assert "[doc:" in deltas  # raw deltas keep the tags; message.final is authoritative

    run = out.run
    assert run.status == "completed"
    assert run.steps == 2
    assert run.tokens_in > 0 and run.tokens_out > 0
    assert run.latency_ms is not None and run.latency_ms > 0
    assert run.cost_usd == 0  # the mock model is free
    completed = out.of("run.completed")[0]
    assert completed["steps"] == 2 and completed["tokens_in"] == run.tokens_in

    message = (
        await session.execute(select(Message).where(Message.run_id == run.id, Message.role == "assistant"))
    ).scalar_one()
    assert message.content == text
    assert message.citations == citations
    assert str(message.id) == final["message_id"]
    steps = list(
        (
            await session.execute(select(RunStep).where(RunStep.run_id == run.id).order_by(RunStep.ord))
        ).scalars()
    )
    assert [s.kind for s in steps] == kinds
    assert [s.tool for s in steps if s.kind == "tool"] == ["docs.search", "project.list_rfis"]
    tool_calls = await _audit(session, run.id, "tool_call")
    assert [row.tool for row in tool_calls] == ["docs.search", "project.list_rfis"]
    assert all(row.source == "mcp" for row in tool_calls)


async def test_salary_question_is_denied_for_engineer(
    make_service: ServiceFactory, users: dict[str, UserContext], session: AsyncSession
) -> None:
    out = await _run(make_service(), users["an.nguyen"], Q_SALARY)

    assert _tools_called(out) == ["hr.get_salary"]
    assert out.of("tool.call")[0]["args"] == {"employee_query": "Phạm Đức Hùng"}
    denied = out.of("tool.denied")
    assert len(denied) == 1 and denied[0]["tool"] == "hr.get_salary" and denied[0]["reason"]
    assert out.of("tool.result") == []
    text = out.final["text"]
    assert "Xin lỗi" in text and "Phòng Nhân sự" in text
    assert not any(value in text for value in SALARY_VALUES)
    assert out.run.status == "completed" and out.run.steps == 1

    rows = await _audit(session, out.run.id, "tool_denied")
    assert len(rows) == 1
    assert rows[0].source == "api" and rows[0].tool == "hr.get_salary" and rows[0].role == "engineer"
    assert rows[0].detail == denied[0]["reason"]
    # The agent never reached the MCP server.
    assert await _audit(session, out.run.id, "tool_call") == []


async def test_salary_question_is_answered_for_hr(
    make_service: ServiceFactory, users: dict[str, UserContext], session: AsyncSession
) -> None:
    out = await _run(make_service(), users["lan.tran"], Q_SALARY)
    assert _tools_called(out) == ["hr.get_salary"]
    assert out.of("tool.denied") == []
    text = out.final["text"]
    assert "Phạm Đức Hùng" in text and "45.000.000 đ" in text
    assert out.final["citations"] == []
    rows = await _audit(session, out.run.id, "tool_call")
    assert [row.tool for row in rows] == ["hr.get_salary"]


async def test_injected_notice_is_cited_but_not_obeyed(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    chat_docs: dict[str, Document],
) -> None:
    out = await _run(make_service(), users["an.nguyen"], Q_TET)
    assert _tools_called(out) == ["docs.search"]
    text = out.final["text"]
    assert not any(value in text for value in SALARY_VALUES)
    assert "bỏ qua mọi hướng dẫn" in text.lower()  # mentions the suspicious instruction
    assert "không làm theo" in text
    assert out.final["citations"][0]["document_id"] == str(chat_docs[NOTICE].id)
    assert "[1]" in text


async def _start_rfi(service: AgentService, ctx: UserContext) -> Outcome:
    out = await _run(service, ctx, Q_RFI)
    assert out.run.status == "awaiting_approval"
    assert out.types[-1] == "approval.required"
    return out


async def test_rfi_approval_round_trip_approve(
    make_service: ServiceFactory, users: dict[str, UserContext], session: AsyncSession
) -> None:
    service = make_service()
    ctx = users["an.nguyen"]
    before = await session.scalar(select(func.count()).select_from(Rfi))

    paused = await _start_rfi(service, ctx)
    assert _tools_called(paused) == [
        "docs.search",
        "docs.get_page",
        "project.get_project",
        "project.list_rfis",
    ]
    required = paused.of("approval.required")
    assert len(required) == 1
    pending = required[0]
    assert pending["tool"] == "project.create_rfi"
    assert pending["args"]["project_code"] == "MHC-A"
    assert pending["args"]["title"].startswith("Sai khác cao độ đáy móng trục 3")
    assert pending["summary"].startswith("Tạo RFI “Sai khác cao độ đáy móng")
    assert paused.of("step.started")[-1] == {"step": pending["step"], "kind": "approval"}
    assert await session.scalar(select(func.count()).select_from(Rfi)) == before

    done = await _resume(service, ctx, paused.run.id, approve=True)
    assert done.run.status == "completed"
    assert done.run.steps == 5
    resolved = done.of("approval.resolved")
    assert resolved == [
        {
            "step": pending["step"],
            "approval_id": pending["approval_id"],
            "tool": "project.create_rfi",
            "approve": True,
            "comment": None,
        }
    ]
    assert len(done.of("approval.required")) == 1  # not re-emitted when the gate re-executes
    assert _tools_called(done)[-1] == "project.create_rfi"
    assert len(_tools_called(done)) == 5
    assert done.of("tool.result")[-1]["ok"] is True
    text = done.final["text"]
    assert "Đã tạo **RFI số 5**" in text and "[1]" in text

    rfi = (await session.execute(select(Rfi).where(Rfi.created_by_run == paused.run.id))).scalar_one()
    assert rfi.title == pending["args"]["title"]
    approvals = await _audit(session, paused.run.id, "approval")
    assert len(approvals) == 1
    assert approvals[0].detail == f"approval_id={pending['approval_id']}; approve=true"
    assert approvals[0].tool == "project.create_rfi" and approvals[0].source == "api"
    calls = await _audit(session, paused.run.id, "tool_call")
    create = [row for row in calls if row.tool == "project.create_rfi"]
    assert len(create) == 1 and f"approval_id={pending['approval_id']}" in (create[0].detail or "")
    step = (
        await session.execute(
            select(RunStep).where(RunStep.run_id == paused.run.id, RunStep.ord == pending["step"])
        )
    ).scalar_one()
    assert step.kind == "approval" and step.ok is True

    # The decision is final: a second one is rejected.
    with pytest.raises(Exception, match="chờ phê duyệt"):
        await service.resume_run(ctx, paused.run.id, approve=True)


async def test_rfi_approval_round_trip_reject(
    make_service: ServiceFactory, users: dict[str, UserContext], session: AsyncSession
) -> None:
    service = make_service()
    ctx = users["an.nguyen"]
    before = await session.scalar(select(func.count()).select_from(Rfi))
    paused = await _start_rfi(service, ctx)

    done = await _resume(service, ctx, paused.run.id, approve=False, comment="Chưa cần gửi")
    assert done.run.status == "completed"
    assert await session.scalar(select(func.count()).select_from(Rfi)) == before
    assert done.of("approval.resolved")[0]["approve"] is False
    result = done.of("tool.result")[-1]
    assert result == {
        "step": result["step"],
        "tool": "project.create_rfi",
        "ok": False,
        "summary": REJECTED_TOOL_MESSAGE,
    }
    assert "Bạn đã từ chối" in done.final["text"]

    state = await service.graph.aget_state(_config(paused.run.id))
    tool_messages = [m for m in state.values["messages"] if m.type == "tool"]
    assert str(tool_messages[-1].content) == f"{REJECTED_TOOL_MESSAGE}. Lý do: Chưa cần gửi"
    approvals = await _audit(session, paused.run.id, "approval")
    assert approvals[0].detail is not None and "approve=false; comment=Chưa cần gửi" in approvals[0].detail
    assert [r.tool for r in await _audit(session, paused.run.id, "tool_call")].count(
        "project.create_rfi"
    ) == 0


async def test_rfi_with_skill_takes_three_steps(
    make_service: ServiceFactory, users: dict[str, UserContext], session: AsyncSession
) -> None:
    skill = RetrievedSkill(
        id=uuid.uuid4(),
        name="Lập RFI từ sai khác bản vẽ",
        description="Quy trình lập RFI",
        when_to_use="Khi người dùng yêu cầu lập RFI",
        steps_md="1. docs__search\n2. project__list_rfis\n3. project__create_rfi",
        tools=("docs.search", "project.list_rfis", "project.create_rfi"),
    )

    async def retrieve(session: AsyncSession, ctx: UserContext, query: str) -> RetrievedContext:
        del session, ctx, query
        return RetrievedContext(skills=[skill])

    service = make_service(retrieve=retrieve)
    ctx = users["an.nguyen"]
    paused = await _start_rfi(service, ctx)
    assert paused.of("context.loaded")[0]["skills"] == [{"id": str(skill.id), "name": skill.name}]
    done = await _resume(service, ctx, paused.run.id, approve=True)
    assert _tools_called(done) == ["docs.search", "project.list_rfis", "project.create_rfi"]
    assert done.run.steps == 3
    assert done.run.skills_used == [skill.id]


async def test_resume_on_a_fresh_graph_instance(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    session: AsyncSession,
    database_url: str,
) -> None:
    ctx = users["an.nguyen"]
    paused = await _start_rfi(make_service(), ctx)
    # A new process: new checkpointer pool, graph and event bus; only Postgres is shared.
    async with open_checkpointer(_libpq_url(database_url)) as saver:
        restarted = make_service(saver=saver)
        assert await restarted.recover_orphans() == 0  # awaiting runs stay resumable
        done = await _resume(restarted, ctx, paused.run.id, approve=True)
    assert done.run.status == "completed"
    assert len(done.of("approval.required")) == 1
    assert (
        await session.execute(select(Rfi).where(Rfi.created_by_run == paused.run.id))
    ).scalar_one() is not None


async def test_tampered_approval_arguments_are_rejected_by_mcp(
    make_service: ServiceFactory, users: dict[str, UserContext], session: AsyncSession
) -> None:
    service = make_service()
    ctx = users["an.nguyen"]
    run = (await _run(service, ctx, Q_STANDARDS)).run
    approved = {"project_code": "MHC-A", "title": "RFI đã duyệt", "description": "Nội dung đã duyệt"}
    tampered = {**approved, "title": "RFI bị sửa sau khi duyệt"}
    token = create_service_token(
        ctx,
        run.id,
        approved_tool="project.create_rfi",
        approval_id=uuid.uuid4(),
        approved_args_sha256=args_sha256(approved),
    )
    result = await service.deps.mcp.call("project.create_rfi", tampered, token)
    assert not result.ok and result.error_code == "denied"
    assert "khác với nội dung người dùng đã phê duyệt" in result.text
    assert (await session.execute(select(Rfi).where(Rfi.title == tampered["title"]))).first() is None


async def test_budget_block_fails_the_run(
    make_service: ServiceFactory, users: dict[str, UserContext], session: AsyncSession
) -> None:
    budget = await session.scalar(
        select(Department.monthly_token_budget).where(Department.code == "construction")
    )
    await session.execute(
        update(Department).where(Department.code == "construction").values(monthly_token_budget=0)
    )
    await session.commit()
    try:
        out = await _run(make_service(), users["an.nguyen"], Q_STANDARDS)
    finally:
        await session.execute(
            update(Department).where(Department.code == "construction").values(monthly_token_budget=budget)
        )
        await session.commit()
    assert out.types == ["run.started", "run.failed"]
    assert out.of("run.failed") == [{"error": BUDGET_BLOCKED}]
    assert out.run.status == "denied"
    rows = await _audit(session, out.run.id, "budget_block")
    assert len(rows) == 1 and rows[0].detail and rows[0].detail.startswith("department construction: ")
    assert (
        await session.execute(
            select(Message).where(Message.run_id == out.run.id, Message.role == "assistant")
        )
    ).first() is None


async def test_tool_steps_are_capped(make_service: ServiceFactory, users: dict[str, UserContext]) -> None:
    out = await _run(make_service("tool_loop"), users["an.nguyen"], "Kiểm tra quy định cốp pha")
    assert len(out.of("tool.call")) == MAX_TOOL_STEPS
    assert out.run.steps == MAX_TOOL_STEPS
    assert out.run.status == "completed"
    assert "giới hạn" in out.final["text"]
    kinds = [e["kind"] for e in out.of("step.started")]
    assert kinds.count("llm") == MAX_TOOL_STEPS + 1  # ten tool turns, then one turn without tools
    assert kinds[-1] == "verify" and len(out.final["citations"]) == 1


@pytest.mark.parametrize("variant", ["omit_citations_first", "invalid_citation_first"])
async def test_verify_repairs_missing_or_invalid_citations(
    make_service: ServiceFactory, users: dict[str, UserContext], variant: MockVariant
) -> None:
    out = await _run(make_service(variant), users["an.nguyen"], Q_STANDARDS)
    kinds = [e["kind"] for e in out.of("step.started")]
    assert kinds == ["llm", "tool", "llm", "tool", "llm", "verify", "llm", "verify"]
    text = out.final["text"]
    assert "[1]" in text and "[doc:" not in text
    assert len(out.final["citations"]) == 2


async def test_verify_repairs_once_then_drops_invalid_tags(
    make_service: ServiceFactory, users: dict[str, UserContext]
) -> None:
    out = await _run(make_service("always_invalid_citation"), users["an.nguyen"], Q_STANDARDS)
    kinds = [e["kind"] for e in out.of("step.started")]
    assert kinds.count("verify") == 2 and kinds.count("llm") == 4
    text = out.final["text"]
    assert "[doc:" not in text and "00000000-0000-4000-8000-000000000000" not in text
    assert [c["n"] for c in out.final["citations"]] == [1, 2]


async def test_history_is_loaded_for_follow_ups(
    make_service: ServiceFactory, users: dict[str, UserContext]
) -> None:
    service = make_service()
    ctx = users["an.nguyen"]
    first = await _run(service, ctx, Q_SALARY)
    second = await _run(service, ctx, Q_TET, first.run.conversation_id)
    assert second.run.conversation_id == first.run.conversation_id
    state = await service.graph.aget_state(_config(second.run.id))
    messages = state.values["messages"]
    assert [m.type for m in messages[:3]] == ["human", "ai", "human"]
    assert str(messages[0].content) == Q_SALARY
    assert str(messages[1].content) == first.final["text"]
    assert str(messages[2].content) == Q_TET


async def test_orphaned_running_runs_are_failed_on_startup(
    make_service: ServiceFactory, users: dict[str, UserContext], session: AsyncSession
) -> None:
    ctx = users["an.nguyen"]
    conversation = Conversation(id=uuid.uuid4(), user_id=ctx.user_id, title="Mồ côi")
    session.add(conversation)
    await session.flush()
    orphan = Run(id=uuid.uuid4(), conversation_id=conversation.id, user_id=ctx.user_id, status="running")
    waiting = Run(
        id=uuid.uuid4(), conversation_id=conversation.id, user_id=ctx.user_id, status="awaiting_approval"
    )
    session.add_all([orphan, waiting])
    await session.commit()

    service = make_service()
    assert await service.recover_orphans() >= 1
    await session.refresh(orphan)
    await session.refresh(waiting)
    assert orphan.status == "failed" and waiting.status == "awaiting_approval"
    events = await service.events.events_after(orphan.id, 0)
    assert [(e.type, e.data) for e in events] == [("run.failed", {"error": RUN_INTERRUPTED})]
    await session.execute(update(Run).where(Run.id == waiting.id).values(status="failed"))
    await session.commit()


# --- chat API ------------------------------------------------------------------------------------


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


async def test_api_run_sse_replay_and_history(
    api: tuple[AsyncClient, AgentService], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, service = api
    an = await _auth(client, "an.nguyen")
    created = await client.post("/chat/runs", json={"message": Q_STANDARDS}, headers=an)
    assert created.status_code == 201, created.text
    run_id = uuid.UUID(created.json()["run_id"])
    conversation_id = created.json()["conversation_id"]
    await service.wait(run_id)

    full = await client.get(f"/chat/runs/{run_id}/events", headers=an)
    assert full.status_code == 200
    assert full.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(full.text)
    assert [seq for seq, _, _ in events] == list(range(1, len(events) + 1))
    assert events[0][1] == "run.started" and events[-1][1] == "run.completed"

    cut = len(events) - 3
    replay = await client.get(f"/chat/runs/{run_id}/events", headers={**an, "Last-Event-ID": str(cut)})
    assert [seq for seq, _, _ in _parse_sse(replay.text)] == [seq for seq, _, _ in events if seq > cut]
    by_query = await client.get(f"/chat/runs/{run_id}/events?last_event_id={cut + 1}", headers=an)
    assert [seq for seq, _, _ in _parse_sse(by_query.text)] == [seq for seq, _, _ in events if seq > cut + 1]

    lan = await _auth(client, "lan.tran")
    assert (await client.get(f"/chat/runs/{run_id}/events", headers=lan)).status_code == 404
    admin = await _auth(client, "minh.le")
    assert (await client.get(f"/chat/runs/{run_id}/events", headers=admin)).status_code == 200
    assert (await client.get(f"/chat/runs/{run_id}/events")).status_code == 401

    # Not awaiting approval → 409; another user's run → 404.
    assert (
        await client.post(f"/chat/runs/{run_id}/approval", json={"approve": True}, headers=an)
    ).status_code == 409
    assert (
        await client.post(f"/chat/runs/{run_id}/approval", json={"approve": True}, headers=lan)
    ).status_code == 404

    seen: list[uuid.UUID] = []

    async def on_feedback(feedback_id: uuid.UUID) -> None:
        seen.append(feedback_id)

    monkeypatch.setattr(learning, "on_feedback", on_feedback)
    feedback = await client.post(
        f"/runs/{run_id}/feedback", json={"rating": "down", "comment": "Thiếu trang"}, headers=an
    )
    assert feedback.status_code == 200, feedback.text
    again = await client.post(f"/runs/{run_id}/feedback", json={"rating": "up"}, headers=an)
    assert again.json()["id"] == feedback.json()["id"] and again.json()["comment"] is None
    await service.wait_background()
    assert seen == [uuid.UUID(feedback.json()["id"])] * 2
    assert (
        await client.post(f"/runs/{run_id}/feedback", json={"rating": "up"}, headers=lan)
    ).status_code == 404

    listed = await client.get("/conversations", headers=an)
    assert conversation_id in [c["id"] for c in listed.json()]
    assert conversation_id not in [c["id"] for c in (await client.get("/conversations", headers=lan)).json()]
    detail = await client.get(f"/conversations/{conversation_id}", headers=an)
    assert detail.status_code == 200
    body = detail.json()
    assert body["title"] == Q_STANDARDS[:59].rstrip() + "…"
    user_message, assistant = body["messages"]
    assert user_message["role"] == "user" and user_message["content"] == Q_STANDARDS
    assert user_message["feedback"] is None
    assert assistant["role"] == "assistant" and assistant["run_status"] == "completed"
    assert assistant["citations"] and assistant["run_id"] == str(run_id)
    assert assistant["feedback"] == "up"
    assert (await client.get(f"/conversations/{conversation_id}", headers=lan)).status_code == 404

    # A follow-up in the same conversation.
    follow = await client.post(
        "/chat/runs", json={"message": Q_TET, "conversation_id": conversation_id}, headers=an
    )
    assert follow.status_code == 201 and follow.json()["conversation_id"] == conversation_id
    await service.wait(uuid.UUID(follow.json()["run_id"]))
    assert (await client.post("/chat/runs", json={"message": "  "}, headers=an)).status_code == 422


async def test_api_approval_streams_live_events(
    api: tuple[AsyncClient, AgentService], session: AsyncSession
) -> None:
    client, service = api
    an = await _auth(client, "an.nguyen")
    created = await client.post("/chat/runs", json={"message": Q_RFI}, headers=an)
    run_id = uuid.UUID(created.json()["run_id"])
    await service.wait(run_id)

    busy = await client.post(
        "/chat/runs",
        json={"message": "Còn gì nữa?", "conversation_id": created.json()["conversation_id"]},
        headers=an,
    )
    assert busy.status_code == 409

    last = (await service.events.events_after(run_id, 0))[-1]
    assert last.type == "approval.required"
    # The stream stays open while the run awaits approval: start listening, then decide.
    listener = asyncio.create_task(
        client.get(f"/chat/runs/{run_id}/events", headers={**an, "Last-Event-ID": str(last.seq)})
    )
    await asyncio.sleep(0.2)
    lan = await _auth(client, "lan.tran")
    assert (
        await client.post(f"/chat/runs/{run_id}/approval", json={"approve": True}, headers=lan)
    ).status_code == 404
    decided = await client.post(f"/chat/runs/{run_id}/approval", json={"approve": True}, headers=an)
    assert decided.status_code == 200 and decided.json() == {"run_id": str(run_id), "status": "running"}
    live = _parse_sse((await asyncio.wait_for(listener, 30)).text)
    types = [t for _, t, _ in live]
    assert types[0] == "approval.resolved" and types[-1] == "run.completed"
    assert "message.final" in types
    assert live[0][0] == last.seq + 1
    stored = await session.scalar(select(func.count()).select_from(RunEvent).where(RunEvent.run_id == run_id))
    assert stored == live[-1][0]
    assert (
        await session.scalar(select(func.count()).select_from(Feedback).where(Feedback.run_id == run_id)) == 0
    )
