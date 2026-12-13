"""Retention deletes what the periods say and nothing else (SPEC §13)."""

import asyncio
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.events import TERMINAL_EVENTS
from app.agent.service import Conflict
from app.core.settings import Settings
from app.models import (
    AuditLog,
    AuthSession,
    Base,
    Conversation,
    ErpRun,
    Feedback,
    Meeting,
    Message,
    Run,
    RunEvent,
    RunStep,
    Salary,
)
from app.operations import retention
from app.operations.retention import (
    CHECKPOINT_TABLES,
    CLOSED_APPROVAL,
    TABLE_RETENTION,
    Periods,
    apply_retention,
)
from app.policy import UserContext
from scripts import retention as retention_script
from tests.db.agent_harness import ServiceFactory, _resume, _run

pytestmark = pytest.mark.usefixtures("no_leftovers")

Q_SALARY = "Lương của anh Phạm Đức Hùng là bao nhiêu?"
Q_RFI = (
    "Tạo RFI về sai khác cao độ đáy móng trục 3 của dự án MHC-A so với chỉ dẫn kỹ thuật bê tông móng "
    "(đoạn scan)."
)
LONG_AGO = datetime.now(UTC) - timedelta(days=400)
CHATS = Periods(chat_days=365)


async def _age(session: AsyncSession, run_id: uuid.UUID, *, at: datetime = LONG_AGO) -> uuid.UUID:
    """Make a run, its conversation and its messages as old as `at`; returns the conversation."""
    conversation_id = await session.scalar(select(Run.conversation_id).where(Run.id == run_id))
    assert conversation_id is not None
    await session.execute(update(Run).where(Run.id == run_id).values(created_at=at))
    await session.execute(update(Message).where(Message.run_id == run_id).values(created_at=at))
    await session.execute(
        update(Conversation).where(Conversation.id == conversation_id).values(created_at=at)
    )
    await session.commit()
    return conversation_id


async def _checkpoints(session: AsyncSession, run_id: uuid.UUID) -> int:
    total = 0
    for table in CHECKPOINT_TABLES:
        total += int(
            await session.scalar(
                text(f"SELECT count(*) FROM langgraph.{table} WHERE thread_id = :id"), {"id": str(run_id)}
            )
            or 0
        )
    return total


async def _rows_of(session: AsyncSession, table: str, run_id: uuid.UUID) -> int:
    counted = text(f"SELECT count(*) FROM {table} WHERE run_id = :id")
    return int(await session.scalar(counted, {"id": run_id}) or 0)


async def _stored_text(session: AsyncSession, run_id: uuid.UUID) -> str:
    """Everything said in a run that the chat period covers (the audit log has its own period)."""
    parts: list[str] = []
    for statement in (
        "SELECT row_to_json(t)::text FROM messages t WHERE run_id = :id",
        "SELECT row_to_json(t)::text FROM run_events t WHERE run_id = :id",
        "SELECT row_to_json(t)::text FROM run_steps t WHERE run_id = :id",
        "SELECT row_to_json(t)::text FROM runs t WHERE id = :id",
    ):
        parts += list(await session.scalars(text(statement), {"id": run_id}))
    for statement in (
        "SELECT encode(blob, 'escape') FROM langgraph.checkpoint_writes WHERE thread_id = :id",
        "SELECT encode(blob, 'escape') FROM langgraph.checkpoint_blobs WHERE thread_id = :id",
        "SELECT checkpoint::text FROM langgraph.checkpoints WHERE thread_id = :id",
    ):
        parts += list(await session.scalars(text(statement), {"id": str(run_id)}))
    return "\n".join(part for part in parts if part)


async def _purge(
    sessionmaker: async_sessionmaker[AsyncSession], periods: Periods, data_dir: Path, *, delete: bool = True
) -> dict[str, int]:
    async with sessionmaker() as session:
        return await apply_retention(session, periods, data_dir=data_dir, delete_data=delete)


def test_every_table_is_classified() -> None:
    assert set(TABLE_RETENTION) == set(Base.metadata.tables)


def test_no_period_is_set_by_default_and_audit_has_a_floor() -> None:
    assert Periods.from_settings(Settings(_env_file=None, app_env="dev")) == Periods()  # pyright: ignore[reportCallIssue]
    with pytest.raises(ValueError, match="at least 90"):
        Settings(_env_file=None, app_env="dev", retention_audit_days=89)  # pyright: ignore[reportCallIssue]
    with pytest.raises(ValueError):
        Settings(_env_file=None, app_env="dev", retention_chat_days=-1)  # pyright: ignore[reportCallIssue]
    assert Settings(_env_file=None, app_env="dev", retention_audit_days=90).retention_audit_days == 90  # pyright: ignore[reportCallIssue]


async def test_an_old_chat_leaves_totals_and_no_text(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    session: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    offline_env: Path,
) -> None:
    service = make_service()
    out = await _run(service, users["lan.tran"], Q_SALARY)
    await service.wait_background()
    run_id = out.run.id
    salaries = await session.scalars(select(Salary.base_salary_vnd))
    figures = [f"{value:,}".replace(",", ".") for value in salaries]
    said = [figure for figure in figures if figure in out.final["text"]]
    assert said, "the answer to HR names a salary"
    session.add(Feedback(run_id=run_id, user_id=users["lan.tran"].user_id, rating="up", comment="Đúng rồi"))
    await session.execute(update(Run).where(Run.id == run_id).values(task_type="Tra lương"))
    conversation_id = await _age(session, run_id)
    assert said[0] in await _stored_text(session, run_id)
    assert await _checkpoints(session, run_id) > 0
    totals = (Run.status, Run.tokens_in, Run.tokens_out, Run.cost_usd, Run.user_id, Run.steps)
    before = (await session.execute(select(*totals).where(Run.id == run_id))).one()

    # Off by default, and a dry run changes nothing.
    assert "conversations" not in await _purge(sessionmaker, Periods(), offline_env)
    dry = await _purge(sessionmaker, CHATS, offline_env, delete=False)
    assert dry["conversations"] >= 1 and dry["messages"] >= 2
    assert said[0] in await _stored_text(session, run_id)
    assert await session.get(Conversation, conversation_id) is not None
    await session.rollback()

    counts = await _purge(sessionmaker, CHATS, offline_env)
    assert counts == dry
    assert await session.scalar(select(Conversation.id).where(Conversation.id == conversation_id)) is None
    remaining = await _stored_text(session, run_id)
    for figure in figures:
        assert figure not in remaining
    assert "Phạm Đức Hùng" not in remaining
    assert await _checkpoints(session, run_id) == 0
    for table in ("run_steps", "feedback", "messages"):
        assert await _rows_of(session, table, run_id) == 0
    # The audit log keeps who was looked up until its own period; it never held the figure.
    audit = await session.scalars(
        text("SELECT row_to_json(t)::text FROM audit_log t WHERE run_id = :id"), {"id": run_id}
    )
    audited = "\n".join(audit)
    assert "hr.get_salary" in audited
    assert not [figure for figure in figures if figure in audited]
    assert (await session.execute(select(*totals).where(Run.id == run_id))).one() == before
    assert await session.scalar(select(Run.task_type).where(Run.id == run_id)) is None
    # The one event kept is the terminal one, so a replay of the stream ends.
    events = await service.events.events_after(run_id, 0)
    assert [event.type for event in events] == ["run.completed"]
    assert events[0].type in TERMINAL_EVENTS
    purge_row = await session.scalar(
        select(AuditLog.detail)
        .where(AuditLog.event == "admin_action", AuditLog.detail.like("retention.purge %"))
        .order_by(AuditLog.ts.desc())
        .limit(1)
    )
    assert purge_row is not None and "conversations=" in purge_row
    # Nothing is left to do a second time.
    assert await _purge(sessionmaker, CHATS, offline_env) == {}


async def test_a_conversation_with_anything_recent_is_kept_whole(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    session: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    offline_env: Path,
) -> None:
    service = make_service()
    hr = users["lan.tran"]
    first = await _run(service, hr, Q_SALARY)
    conversation_id = await _age(session, first.run.id)
    second = await _run(service, hr, Q_SALARY, conversation_id)  # asked again today
    # An old run approved today: its answer is recent although the run is not.
    paused = await _run(service, users["an.nguyen"], Q_RFI)
    old_but_answered = await _age(session, paused.run.id)
    await session.execute(
        update(Message).where(Message.run_id == paused.run.id).values(created_at=datetime.now(UTC))
    )
    await session.commit()
    await service.wait_background()

    await _purge(sessionmaker, CHATS, offline_env)
    for kept in (conversation_id, old_but_answered):
        assert await session.scalar(select(Conversation.id).where(Conversation.id == kept)) == kept
    assert await _checkpoints(session, first.run.id) > 0
    assert await _checkpoints(session, second.run.id) > 0
    # Still waiting, and still approvable.
    done = await _resume(service, users["an.nguyen"], paused.run.id, approve=False)
    assert done.run.status == "completed"


async def test_an_approval_left_waiting_is_closed(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    session: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    offline_env: Path,
) -> None:
    service = make_service()
    engineer = users["an.nguyen"]
    paused = await _run(service, engineer, Q_RFI)
    pending = paused.of("approval.required")[0]
    await _age(session, paused.run.id)

    counts = await _purge(sessionmaker, CHATS, offline_env)
    assert counts["closed_approvals"] >= 1
    assert await session.scalar(select(Run.status).where(Run.id == paused.run.id)) == "failed"
    events = await service.events.events_after(paused.run.id, 0)
    assert [(e.type, e.data) for e in events] == [("run.failed", {"error": CLOSED_APPROVAL})]
    with pytest.raises(Conflict):
        await service.resume_run(engineer, paused.run.id, approval_id=pending["approval_id"], approve=True)
    assert await _checkpoints(session, paused.run.id) == 0


async def test_a_late_approval_waits_for_the_purge_and_then_finds_the_run_closed(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    session: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    offline_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rows are locked from the moment a conversation is picked: an approval sent at that moment cannot
    slip in before the run is closed and carry out the write on a conversation that is being deleted."""
    service = make_service()
    engineer = users["an.nguyen"]
    paused = await _run(service, engineer, Q_RFI)
    approval_id = paused.of("approval.required")[0]["approval_id"]
    await _age(session, paused.run.id)
    real_close = retention._close_approvals  # pyright: ignore[reportPrivateUsage]
    approval: list[asyncio.Task[None]] = []

    async def close_after_an_approval_arrives(held: AsyncSession, run_ids: Sequence[uuid.UUID]) -> int:
        approval.append(
            asyncio.create_task(
                service.resume_run(engineer, paused.run.id, approval_id=approval_id, approve=True)
            )
        )
        await asyncio.sleep(0.5)
        assert not approval[0].done(), "the approval did not wait for the lock"
        return await real_close(held, run_ids)

    monkeypatch.setattr(retention, "_close_approvals", close_after_an_approval_arrives)
    counts = await _purge(sessionmaker, CHATS, offline_env)
    assert counts["closed_approvals"] >= 1
    with pytest.raises(Conflict):
        await approval[0]
    assert await session.scalar(select(Run.status).where(Run.id == paused.run.id)) == "failed"


async def test_runs_without_a_conversation_age_too(
    users: dict[str, UserContext],
    session: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    offline_env: Path,
) -> None:
    """A skill replay deletes its conversations and leaves the runs, steps and events behind."""
    owner = users["lan.tran"].user_id
    old, recent = uuid.uuid4(), uuid.uuid4()
    for run_id, created in ((old, LONG_AGO), (recent, datetime.now(UTC))):
        session.add(Run(id=run_id, user_id=owner, status="completed", created_at=created))
        session.add(RunStep(run_id=run_id, ord=1, kind="llm", result_summary="lương 22.000.000"))
        session.add(RunEvent(run_id=run_id, seq=1, type="message.final", data={"text": "22.000.000"}))
        session.add(RunEvent(run_id=run_id, seq=2, type="run.completed", data={}))
    await session.commit()

    await _purge(sessionmaker, CHATS, offline_env)
    expected = ((old, ["run.completed"], 0), (recent, ["message.final", "run.completed"], 1))
    for run_id, events, steps in expected:
        found = await session.scalars(
            select(RunEvent.type).where(RunEvent.run_id == run_id).order_by(RunEvent.seq)
        )
        assert list(found) == events
        assert await _rows_of(session, "run_steps", run_id) == steps


async def test_checkpoints_of_ended_runs_have_their_own_period(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    session: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    offline_env: Path,
) -> None:
    service = make_service()
    ended = await _run(service, users["lan.tran"], Q_SALARY)
    waiting = await _run(service, users["an.nguyen"], Q_RFI)
    await service.wait_background()
    for run_id in (ended.run.id, waiting.run.id):
        await _age(session, run_id, at=datetime.now(UTC) - timedelta(days=3))

    await _purge(sessionmaker, Periods(checkpoint_days=1), offline_env)
    assert await _checkpoints(session, ended.run.id) == 0
    assert await _checkpoints(session, waiting.run.id) > 0  # resumable
    assert await _rows_of(session, "messages", ended.run.id) == 2


async def test_meetings_screenshots_audit_and_sessions(
    users: dict[str, UserContext],
    session: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    owner = users["minh.le"].user_id
    data_dir = tmp_path / "data"
    (data_dir / "erp").mkdir(parents=True)
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"not ours")
    old, newer = datetime.now(UTC) - timedelta(days=100), datetime.now(UTC) - timedelta(days=10)

    meetings: dict[str, uuid.UUID] = {}
    states = (("old", old, "ready"), ("busy", old, "processing"), ("new", newer, "ready"))
    for name, created, status in states:
        meetings[name] = uuid.uuid4()
        meeting = Meeting(id=meetings[name], project_code="MHC-A", title=name, meeting_date=old.date())
        meeting.filename, meeting.mime, meeting.sha256 = "a.ogg", "audio/ogg", uuid.uuid4().hex
        meeting.status, meeting.created_at = status, created
        session.add(meeting)
    screenshots: dict[str, tuple[uuid.UUID, Path]] = {}
    for name, created, stored in (
        ("old", old, None),
        ("new", newer, None),
        ("ancient", LONG_AGO, None),
        ("escaping", old, "../outside.png"),
    ):
        erp_id = uuid.uuid4()
        relative = stored or f"erp/{erp_id}.png"
        if stored is None:
            (data_dir / relative).write_bytes(b"png")
        screenshots[name] = erp_id, data_dir / relative
        session.add(
            ErpRun(
                id=erp_id, user_id=owner, kind="timesheet", action="draft", status="drafted", entry={},
                entry_sha256="x", screenshot_path=relative, created_at=created,
            )
        )  # fmt: skip
    kept_row, old_row = uuid.uuid4(), uuid.uuid4()
    for row_id, ts in ((old_row, LONG_AGO), (kept_row, old)):
        session.add(AuditLog(id=row_id, ts=ts, source="api", event="login", user_id=owner))
    for token, expires in (
        ("expired-retention", old),
        ("live-retention", datetime.now(UTC) + timedelta(hours=1)),
    ):
        session.add(AuthSession(token_hash=token, user_id=owner, expires_at=expires))
    await session.commit()

    # With every period at 0 only the dead session goes.
    assert set(await _purge(sessionmaker, Periods(), data_dir)) == {"sessions"}
    tokens = set(await session.scalars(select(AuthSession.token_hash)))
    assert "live-retention" in tokens and "expired-retention" not in tokens

    periods = Periods(meeting_days=30, erp_screenshot_days=30, audit_days=365)
    await _purge(sessionmaker, periods, data_dir)
    assert set(await session.scalars(select(Meeting.id).where(Meeting.id.in_(meetings.values())))) == {
        meetings["busy"],
        meetings["new"],
    }
    paths = {
        row_id: path
        for row_id, path in (await session.execute(select(ErpRun.id, ErpRun.screenshot_path))).all()
    }
    assert paths[screenshots["old"][0]] is None and not screenshots["old"][1].exists()
    assert paths[screenshots["new"][0]] is not None and screenshots["new"][1].exists()
    assert screenshots["ancient"][0] not in paths and not screenshots["ancient"][1].exists()
    # A stored path that leads out of DATA_DIR removes nothing.
    assert outside.exists()
    rows = set(await session.scalars(select(AuditLog.id).where(AuditLog.id.in_([old_row, kept_row]))))
    assert rows == {kept_row}


def test_the_script_is_a_dry_run_without_yes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []

    async def fake(delete_data: bool) -> None:
        calls.append(delete_data)

    monkeypatch.setattr(retention_script, "run", fake)
    retention_script.main([])
    retention_script.main(["--yes"])
    assert calls == [False, True]


def test_a_failure_names_its_type_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fail(delete_data: bool) -> None:
        raise RuntimeError("a row with a name in it")

    monkeypatch.setattr(retention_script, "run", fail)
    with pytest.raises(SystemExit) as stopped:
        retention_script.main(["--yes"])
    assert stopped.value.code == 1
    assert capsys.readouterr().err == "retention failed: RuntimeError\n"


MORE_THAN_ONE_STATEMENT_BINDS = 33_000
"""asyncpg takes at most 32767 parameters in a statement."""


async def test_a_backlog_larger_than_the_parameter_limit_is_purged_once(
    users: dict[str, UserContext],
    session: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    offline_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = users["lan.tran"].user_id
    bulk = {"owner": owner, "n": MORE_THAN_ONE_STATEMENT_BINDS, "at": LONG_AGO}
    # Old runs whose conversation is gone, each still holding a step; and as many idle conversations.
    await session.execute(
        text(
            "WITH made AS (INSERT INTO runs (id, user_id, status, created_at) "
            "SELECT gen_random_uuid(), :owner, 'completed', :at FROM generate_series(1, :n) RETURNING id) "
            "INSERT INTO run_steps (id, run_id, ord, kind, result_summary) "
            "SELECT gen_random_uuid(), id, 1, 'llm', 'kept too long' FROM made"
        ),
        bulk,
    )
    await session.execute(
        text(
            "INSERT INTO conversations (id, user_id, title, created_at) "
            "SELECT gen_random_uuid(), :owner, 'old', :at FROM generate_series(1, :n)"
        ),
        bulk,
    )
    await session.commit()

    counts = await _purge(sessionmaker, CHATS, offline_env)
    assert counts["run_steps"] >= MORE_THAN_ONE_STATEMENT_BINDS
    assert counts["conversations"] >= MORE_THAN_ONE_STATEMENT_BINDS

    # What has nothing left to delete is not collected again, so the nightly work does not keep growing.
    selected: list[int] = []
    real_close = retention._close_approvals  # pyright: ignore[reportPrivateUsage]

    async def counted(held: AsyncSession, run_ids: Sequence[uuid.UUID]) -> int:
        selected.append(len(run_ids))
        return await real_close(held, run_ids)

    monkeypatch.setattr(retention, "_close_approvals", counted)
    assert await _purge(sessionmaker, CHATS, offline_env) == {}
    assert selected == [0]


async def test_an_orphan_run_with_only_checkpoints_is_still_purged(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    session: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    offline_env: Path,
) -> None:
    """The checkpoints hold the question itself: a run with nothing else left is not skipped."""
    service = make_service()
    out = await _run(service, users["lan.tran"], Q_SALARY)
    await service.wait_background()
    run_id = out.run.id
    conversation_id = await _age(session, run_id)
    for table in ("run_steps", "feedback", "messages"):
        await session.execute(text(f"DELETE FROM {table} WHERE run_id = :id"), {"id": run_id})
    await session.execute(
        delete(RunEvent).where(RunEvent.run_id == run_id, RunEvent.type.not_in(TERMINAL_EVENTS))
    )
    await session.execute(update(Run).where(Run.id == run_id).values(task_type=None, conversation_id=None))
    await session.execute(delete(Conversation).where(Conversation.id == conversation_id))
    await session.commit()
    assert await _checkpoints(session, run_id) > 0

    await _purge(sessionmaker, CHATS, offline_env)
    assert await _checkpoints(session, run_id) == 0
