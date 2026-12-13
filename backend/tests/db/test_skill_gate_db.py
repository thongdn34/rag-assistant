"""The behavioural skill gate (SPEC §12): the replay of `scripts/eval_skill.py` and what approval does with
its result. Real graph, in-process MCP app and checkpointer with the mock chat model; a result is made to
count by labelling that model as the configured real one (no model is ever called)."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.graph import AgentDeps
from app.agent.service import AgentService
from app.core.errors import Conflict
from app.core.settings import Settings, get_settings
from app.embeddings import HashEmbeddings
from app.evals.cases import Case, Expect
from app.learning import review
from app.learning.gate import content_sha256
from app.llm.chat import ChatModel
from app.llm.mock_chat import MockChatModel, MockVariant
from app.models import (
    AcceptanceRecord,
    AuditLog,
    Conversation,
    LeaveRequest,
    Message,
    Rfi,
    Run,
    RunEvent,
    Skill,
    SkillEval,
)
from app.policy import TOOLS, UserContext
from scripts.eval_skill import SkillEvalError, evaluate_skill, rejecting
from tests.db.agent_harness import ServiceFactory, _auth, _run

REAL = "claude-sonnet-5-5"
Q_RFI = "Lập RFI cho sai lệch cao độ cốt thép tầng 5 tại trục C-4, lệch 12 mm"
Q_LEAVE = "Năm nay tôi còn bao nhiêu ngày phép?"


def _rfi_case() -> Case:
    """Expects an approval, so it shows that the replay rejects what a normal run of the case approves."""
    return Case(
        id="gate-rfi",
        username="an.nguyen",
        message=Q_RFI,
        tags=["critical"],
        expect=Expect(tools_called=["project.create_rfi"], approval="approve", must_contain=["RFI số"]),
    )


def _leave_case(username: str = "an.nguyen") -> Case:
    return Case(
        id=f"gate-leave-{username}",
        username=username,
        message=Q_LEAVE,
        tags=["critical"],
        expect=Expect(tools_called=["hr.my_leave_balance"]),
    )


def _real(**changes: Any) -> Settings:
    return get_settings().model_copy(update={"llm_provider": "anthropic", "llm_model": REAL, **changes})


@pytest.fixture
async def drafts(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None
) -> AsyncIterator[list[uuid.UUID]]:
    """Ids of the skills a test adds; deleted afterwards (their results go with them)."""
    created: list[uuid.UUID] = []
    yield created
    async with sessionmaker() as s:
        await s.execute(delete(Skill).where(Skill.id.in_(created)))
        await s.commit()


async def _draft(session: AsyncSession, drafts: list[uuid.UUID], **fields: Any) -> Skill:
    skill = Skill(
        **{
            "name": "Lập RFI đúng mẫu",
            "description": "Cách lập RFI cho sai lệch thi công",
            "when_to_use": "Khi cần lập RFI",
            "steps_md": "1. Tra tài liệu bằng `docs.search`\n2. Tạo bằng `project.create_rfi`",
            "tools": ["docs.search", "project.create_rfi"],
            **fields,
        }
    )
    session.add(skill)
    await session.commit()
    drafts.append(skill.id)
    return skill


def _deps(
    make_service: ServiceFactory, *, variant: MockVariant = "default", model: str = "mock"
) -> AgentDeps:
    deps = make_service(variant).deps
    deps.chat = ChatModel(model=MockChatModel(variant=variant), model_id=model)
    return deps


async def _counts(session: AsyncSession) -> dict[str, int]:
    tables = (Rfi, LeaveRequest, AcceptanceRecord, Skill, Conversation, Message)
    return {
        table.__tablename__: int(await session.scalar(select(func.count()).select_from(table)) or 0)
        for table in tables
    }


async def _results(session: AsyncSession, skill_id: uuid.UUID) -> list[SkillEval]:
    return list(await session.scalars(select(SkillEval).where(SkillEval.skill_id == skill_id)))


async def _approve(
    session: AsyncSession, admin: UserContext, skill_id: uuid.UUID, settings: Settings
) -> Skill:
    session.expire_all()
    try:
        return await review.approve_skill(
            session, admin, skill_id, embeddings=HashEmbeddings(), settings=settings
        )
    except Conflict:
        await session.rollback()
        raise


# --- the replay ----------------------------------------------------------------------------------


async def test_replay_writes_nothing_and_no_other_run_sees_the_draft(
    make_service: ServiceFactory,
    checkpointer: AsyncPostgresSaver,
    session: AsyncSession,
    users: dict[str, UserContext],
    drafts: list[uuid.UUID],
) -> None:
    skill = await _draft(session, drafts)
    skill_id = skill.id
    before = await _counts(session)
    deps = _deps(make_service)

    report = await evaluate_skill(deps, checkpointer, skill_id, "minh.le", [_rfi_case(), _leave_case()])

    assert report.passed, report.cases
    assert [c.id for c in report.cases] == ["gate-rfi", "gate-leave-an.nguyen"]
    assert deps.learn is True  # the caller's deps are not what makes the replay harmless
    session.expire_all()
    assert await _counts(session) == before  # no RFI or request, no new draft, no conversation left
    stored = await session.get(Skill, skill_id)
    assert stored is not None
    assert (stored.status, stored.usage_count, stored.success_count) == ("draft", 0, 0)

    run_ids = [uuid.UUID(c.run_id or "") for c in report.cases]
    runs = list(await session.scalars(select(Run).where(Run.id.in_(run_ids))))
    assert [r.conversation_id for r in runs] == [None, None]  # spend stays counted, the chat is gone
    assert {r.status for r in runs} == {"completed"}
    assert all(r.skills_used == [skill_id] for r in runs)
    loaded = await session.scalars(
        select(RunEvent.data).where(RunEvent.run_id.in_(run_ids), RunEvent.type == "context.loaded")
    )
    for data in loaded:
        assert [s["id"] for s in data["skills"]] == [str(skill_id)] and data["experiences"] == []

    # The write was asked for and rejected, and the audit log says who did it.
    approvals = list(
        await session.scalars(
            select(AuditLog).where(AuditLog.run_id.in_(run_ids), AuditLog.event == "approval")
        )
    )
    assert len(approvals) == 1
    assert "approve=false" in (approvals[0].detail or "") and "channel=skill-eval" in (
        approvals[0].detail or ""
    )
    assert "comment=" not in (approvals[0].detail or "")

    rows = await _results(session, skill_id)
    assert [(r.passed, r.model, r.content_sha256) for r in rows] == [(True, "mock", content_sha256(stored))]
    assert [sorted(case) for case in rows[0].cases] == [["id", "passed", "reasons", "run_id"]] * 2
    details = await session.scalars(
        select(AuditLog.detail).where(AuditLog.detail.like(f"skill.eval id={skill_id}%"))
    )
    assert list(details) == [f"skill.eval id={skill_id} name=Lập RFI đúng mẫu model=mock passed=true cases=2"]

    # A normal run of the same question, with the normal retrieval, is not offered the draft.
    service = make_service()
    outcome = await _run(service, users["an.nguyen"], Q_RFI)
    assert outcome.run.skills_used == []
    await service.abandon(outcome.run.id)


def test_every_write_needs_approval_so_rejecting_approvals_stops_every_write() -> None:
    assert [name for name, spec in TOOLS.items() if spec.write and not spec.requires_approval] == []


def test_an_expected_approval_is_graded_as_a_rejection() -> None:
    graded = rejecting(_rfi_case())
    assert graded.expect.approval == "reject" and graded.expect.must_contain == []
    assert graded.expect.tools_called == ["project.create_rfi"]
    assert rejecting(_leave_case()) == _leave_case()


async def test_only_an_admin_evaluates_only_a_draft_and_an_empty_case_set_is_not_a_pass(
    make_service: ServiceFactory,
    checkpointer: AsyncPostgresSaver,
    session: AsyncSession,
    users: dict[str, UserContext],
    drafts: list[uuid.UUID],
) -> None:
    skill = await _draft(session, drafts)
    hr_only = await _draft(session, drafts, department_scope=users["lan.tran"].department_code)
    retired = await _draft(session, drafts, status="retired")
    deps = _deps(make_service)
    before = await session.scalar(select(func.count()).select_from(Run))

    for skill_id, admin, cases, message in (
        (skill.id, "an.nguyen", [_leave_case()], "admin"),
        (skill.id, "nobody", [_leave_case()], "admin"),
        (uuid.uuid4(), "minh.le", [_leave_case()], "no skill"),
        (retired.id, "minh.le", [_leave_case()], "only a draft"),
        # an.nguyen is not in the skill's department: nothing to replay, so no result either way.
        (hr_only.id, "minh.le", [_leave_case()], "has not passed"),
        (skill.id, "minh.le", [_leave_case("nobody")], "no user"),
    ):
        with pytest.raises(SkillEvalError, match=message):
            await evaluate_skill(deps, checkpointer, skill_id, admin, cases)
    assert await session.scalar(select(func.count()).select_from(Run)) == before
    assert await session.scalar(select(func.count()).select_from(SkillEval)) == 0


async def test_a_run_that_does_not_finish_records_nothing_and_leaves_no_approval_open(
    make_service: ServiceFactory,
    checkpointer: AsyncPostgresSaver,
    session: AsyncSession,
    drafts: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unreachable(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("the database went away")

    monkeypatch.setattr(AgentService, "resume_run", unreachable)  # the run stays paused
    skill = await _draft(session, drafts)
    skill_id = skill.id
    before = await session.scalar(select(func.count()).select_from(Conversation))
    with pytest.raises(SkillEvalError, match="did not finish: gate-rfi .ConnectionError"):
        await evaluate_skill(_deps(make_service), checkpointer, skill_id, "minh.le", [_rfi_case()])
    assert await _results(session, skill_id) == []
    left = await session.scalar(
        select(func.count()).select_from(Run).where(Run.status.in_(("running", "awaiting_approval")))
    )
    assert left == 0
    assert await session.scalar(select(func.count()).select_from(Conversation)) == before

    # A failure that another case did show is recorded all the same, and is not retried away.
    report = await evaluate_skill(
        _deps(make_service, variant="tool_loop"),
        checkpointer,
        skill_id,
        "minh.le",
        [_leave_case(), _rfi_case().model_copy(update={"id": "gate-rfi-stuck"})],
    )
    assert not report.passed


async def test_abandoning_a_paused_run_closes_its_approval(
    make_service: ServiceFactory, session: AsyncSession, users: dict[str, UserContext]
) -> None:
    service = make_service()
    paused = await _run(service, users["an.nguyen"], Q_RFI)
    assert paused.run.status == "awaiting_approval"
    approval_id = paused.of("approval.required")[0]["approval_id"]
    before = await session.scalar(select(func.count()).select_from(Rfi))

    await service.abandon(paused.run.id)
    with pytest.raises(Conflict):
        await service.resume_run(users["an.nguyen"], paused.run.id, approval_id=approval_id, approve=True)
    assert await session.scalar(select(func.count()).select_from(Rfi)) == before
    session.expire_all()
    run = await session.get(Run, paused.run.id)
    assert run is not None and run.status == "failed"


# --- what approval does with the result ----------------------------------------------------------


async def test_a_failed_replay_on_the_real_model_blocks_approval_until_the_skill_changes(
    make_service: ServiceFactory,
    checkpointer: AsyncPostgresSaver,
    session: AsyncSession,
    users: dict[str, UserContext],
    drafts: list[uuid.UUID],
) -> None:
    admin = users["minh.le"]
    skill = await _draft(session, drafts)
    skill_id = skill.id
    report = await evaluate_skill(
        _deps(make_service, variant="tool_loop", model=REAL),
        checkpointer,
        skill_id,
        "minh.le",
        [_leave_case()],
    )
    assert not report.passed and "tools not called" in report.cases[0].reasons[0]

    with pytest.raises(Conflict, match="không đạt"):
        await _approve(session, admin, skill_id, _real())
    # A later pass of the same content does not erase the failure.
    again = await evaluate_skill(
        _deps(make_service, model=REAL), checkpointer, skill_id, "minh.le", [_leave_case()]
    )
    assert again.passed
    with pytest.raises(Conflict, match="không đạt"):
        await _approve(session, admin, skill_id, _real(skill_eval_required=True))
    assert len(await _results(session, skill_id)) == 2

    # A changed skill has no result: it is approved unless a pass is required.
    stored = await session.get(Skill, skill_id)
    assert stored is not None
    stored.when_to_use = "Khi cần lập RFI cho sai lệch"
    await session.commit()
    with pytest.raises(Conflict, match="chưa có kết quả"):
        await _approve(session, admin, skill_id, _real(skill_eval_required=True))
    approved = await _approve(session, admin, skill_id, _real())
    assert approved.status == "approved"
    detail = await session.scalar(
        select(AuditLog.detail).where(AuditLog.detail.like(f"skill.approve id={skill_id}%"))
    )
    assert detail is not None and detail.endswith("eval=none")


async def test_required_replay_accepts_only_a_real_pass_of_this_content_and_model(
    make_service: ServiceFactory,
    checkpointer: AsyncPostgresSaver,
    session: AsyncSession,
    users: dict[str, UserContext],
    drafts: list[uuid.UUID],
) -> None:
    admin = users["minh.le"]
    skill = await _draft(session, drafts)
    skill_id = skill.id
    required = _real(skill_eval_required=True)

    # A mock result counts for nothing, whichever model is configured.
    assert (
        await evaluate_skill(_deps(make_service), checkpointer, skill_id, "minh.le", [_leave_case()])
    ).passed
    for settings in (required, get_settings().model_copy(update={"skill_eval_required": True})):
        with pytest.raises(Conflict, match="chưa có kết quả"):
            await _approve(session, admin, skill_id, settings)

    await evaluate_skill(_deps(make_service, model=REAL), checkpointer, skill_id, "minh.le", [_leave_case()])
    with pytest.raises(Conflict, match="chưa có kết quả"):  # another model
        await _approve(session, admin, skill_id, _real(skill_eval_required=True, llm_model="claude-next"))
    stored = await session.get(Skill, skill_id)
    assert stored is not None
    before = stored.steps_md
    stored.steps_md = before + "\n3. Báo lại số RFI"
    await session.commit()
    with pytest.raises(Conflict, match="chưa có kết quả"):  # edited after the pass
        await _approve(session, admin, skill_id, required)
    stored = await session.get(Skill, skill_id)
    assert stored is not None
    stored.steps_md = before
    await session.commit()
    mock_now = get_settings().model_copy(update={"skill_eval_required": True, "llm_model": REAL})
    with pytest.raises(Conflict, match="chưa có kết quả"):  # the mock is what would use the skill
        await _approve(session, admin, skill_id, mock_now)

    assert (await _approve(session, admin, skill_id, required)).status == "approved"
    detail = await session.scalar(
        select(AuditLog.detail).where(AuditLog.detail.like(f"skill.approve id={skill_id}%"))
    )
    assert detail is not None and detail.endswith("eval=passed")


def test_the_content_hash_covers_everything_that_reaches_the_model_or_picks_the_users() -> None:
    def hashed(**changes: Any) -> str:
        fields: dict[str, Any] = {
            "name": "a",
            "description": "b",
            "when_to_use": "c",
            "steps_md": "d",
            "tools": ["docs.search"],
            "department_scope": None,
        }
        return content_sha256(Skill(**{**fields, **changes}))

    changed = [
        hashed(name="x"),
        hashed(description="x"),
        hashed(when_to_use="x"),
        hashed(steps_md="x"),
        hashed(tools=["docs.get_page"]),
        hashed(department_scope="HR"),
    ]
    assert len({hashed(), *changed}) == 7
    assert hashed(usage_count=5, status="approved") == hashed()


async def test_approval_checks_the_content_that_an_edit_under_way_commits(
    sessionmaker: async_sessionmaker[AsyncSession],
    session: AsyncSession,
    users: dict[str, UserContext],
    drafts: list[uuid.UUID],
) -> None:
    """Without the row lock the approval would check the old text and approve the new one."""
    skill = await _draft(session, drafts)
    skill_id = skill.id

    async with sessionmaker() as editor, sessionmaker() as approver:
        held = await editor.get(Skill, skill_id, with_for_update={"key_share": True})
        assert held is not None
        approval = asyncio.create_task(
            review.approve_skill(approver, users["minh.le"], skill_id, embeddings=HashEmbeddings())
        )
        done, _ = await asyncio.wait({approval}, timeout=0.5)
        assert not done
        held.steps_md = "1. Xem https://example.com/huong-dan"
        await editor.commit()
        with pytest.raises(Conflict, match="Không thể duyệt"):
            await approval
    await session.refresh(skill)
    assert skill.status == "draft"


async def test_the_admin_api_refuses_with_the_reason_when_a_replay_is_required(
    api: tuple[AsyncClient, AgentService],
    session: AsyncSession,
    drafts: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SKILL_EVAL_REQUIRED", "true")
    get_settings.cache_clear()
    client, _ = api
    admin = await _auth(client, "minh.le")
    skill = await _draft(session, drafts)

    refused = await client.post(f"/admin/skills/{skill.id}/approve", headers=admin)
    assert refused.status_code == 409 and "chạy thử" in refused.json()["detail"], refused.text
    await session.refresh(skill)
    assert skill.status == "draft"
    monkeypatch.delenv("SKILL_EVAL_REQUIRED")
    get_settings.cache_clear()
