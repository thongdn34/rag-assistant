"""Delete what is older than the configured periods (SPEC §13; `scripts/retention.py` runs it).

A period of 0, the default, keeps the data: deleting by a period nobody approved cannot be undone. A dry run
does the same work in the same transaction and rolls it back, so its counts are the real ones.

`runs` rows are kept (budgets and cost reports are summed from them), and so is the terminal event of each
run, without which its event stream would wait for ever. Both hold no message text.
"""

import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Delete,
    Text,
    Update,
    cast,
    column,
    delete,
    exists,
    func,
    literal,
    or_,
    select,
    table,
    text,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.checkpoint import CHECKPOINT_SCHEMA
from app.agent.events import TERMINAL_EVENTS
from app.audit import record
from app.core.settings import Settings
from app.core.sql import among
from app.models import (
    AuditLog,
    AuthSession,
    Conversation,
    ErpRun,
    Feedback,
    Meeting,
    Message,
    Run,
    RunEvent,
    RunStep,
)

TABLE_RETENTION: dict[str, str] = {
    "conversations": "deleted by RETENTION_CHAT_DAYS",
    "messages": "deleted with their conversation (RETENTION_CHAT_DAYS)",
    "runs": "kept: ids, status, tokens and cost, which budgets are summed from; task_type goes with the chat",
    "run_steps": "deleted by RETENTION_CHAT_DAYS",
    "run_events": "deleted by RETENTION_CHAT_DAYS, except the terminal event of each run",
    "feedback": "deleted by RETENTION_CHAT_DAYS",
    "meetings": "deleted by RETENTION_MEETING_DAYS",
    "erp_runs": "screenshots by RETENTION_ERP_SCREENSHOT_DAYS, records by RETENTION_AUDIT_DAYS",
    "audit_log": "deleted by RETENTION_AUDIT_DAYS",
    "auth_sessions": "expired sessions are deleted by every run",
    "llm_usage": "kept: tokens per day, no person",
    "used_approvals": "kept: an approval id, a tool name and a time, no person",
    "users": "kept: account records",
    "departments": "kept: reference data",
    "employees": "kept: business record",
    "salaries": "kept: business record",
    "leave_balances": "kept: business record",
    "leave_requests": "kept: business record",
    "projects": "kept: business record",
    "progress_items": "kept: business record",
    "rfis": "kept: business record",
    "acceptance_records": "kept: business record",
    "documents": "kept: removed by a person, never by age",
    "document_pages": "kept with their document",
    "chunks": "kept with their document",
    "skills": "kept: learned content, drafts included; an admin decides",
    "skill_evals": "kept: case ids and pass or fail of a skill replay",
    "experiences": "kept: learned content, drafts included; an admin decides",
}
"""Every table, with what happens to it (a test keeps this complete)."""

CHECKPOINT_TABLES = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")
"""LangGraph's tables (schema `langgraph`): unredacted agent state, tool results included."""
_ENDED = ("completed", "failed", "denied")
CLOSED_APPROVAL = "Yêu cầu phê duyệt đã quá thời hạn lưu giữ nên được đóng; không có gì được thực hiện."


@dataclass(frozen=True, slots=True)
class Periods:
    """Days each kind of data is kept; 0 = for ever."""

    chat_days: int = 0
    checkpoint_days: int = 0
    meeting_days: int = 0
    erp_screenshot_days: int = 0
    audit_days: int = 0

    @classmethod
    def from_settings(cls, settings: Settings) -> "Periods":
        return cls(
            chat_days=settings.retention_chat_days,
            checkpoint_days=settings.retention_checkpoint_days,
            meeting_days=settings.retention_meeting_days,
            erp_screenshot_days=settings.retention_erp_screenshot_days,
            audit_days=settings.retention_audit_days,
        )

    def describe(self) -> str:
        return " ".join(f"{name}={days or 'keep'}" for name, days in asdict(self).items())


async def _count(session: AsyncSession, statement: Delete | Update) -> int:
    result = await session.execute(statement)
    return int(getattr(result, "rowcount", 0) or 0)


async def _checkpoint_tables(session: AsyncSession) -> list[str]:
    """The LangGraph tables that exist (none before the api has started once)."""
    found = set(
        await session.scalars(
            text("SELECT table_name FROM information_schema.tables WHERE table_schema = :schema"),
            {"schema": CHECKPOINT_SCHEMA},
        )
    )
    return [table for table in CHECKPOINT_TABLES if table in found]


async def _delete_checkpoints(session: AsyncSession, run_ids: Sequence[uuid.UUID]) -> int:
    """A run's checkpoints are stored under its id as thread id."""
    if not run_ids:
        return 0
    total = 0
    for name in await _checkpoint_tables(session):
        result = await session.execute(
            text(f'DELETE FROM "{CHECKPOINT_SCHEMA}"."{name}" WHERE thread_id = ANY(:ids)'),
            {"ids": [str(run_id) for run_id in run_ids]},
        )
        total += int(getattr(result, "rowcount", 0) or 0)
    return total


async def _idle_conversations(session: AsyncSession, cutoff: datetime) -> list[uuid.UUID]:
    """Conversations with nothing since `cutoff`, locked together with their runs until the transaction ends
    (a new message or a late approval waits, then finds them gone)."""
    newer_message = exists().where(Message.conversation_id == Conversation.id, Message.created_at >= cutoff)
    active_run = exists().where(
        Run.conversation_id == Conversation.id, or_(Run.created_at >= cutoff, Run.status == "running")
    )
    idle = select(Conversation.id).where(Conversation.created_at < cutoff, ~newer_message, ~active_run)
    locked = list(await session.scalars(idle.with_for_update()))
    if not locked:
        return []
    await session.execute(select(Run.id).where(among(Run.conversation_id, locked)).with_for_update())
    # Looked at again now that both are locked: something may have arrived while they were being taken.
    return list(await session.scalars(idle.where(among(Conversation.id, locked))))


async def _still_holds_something(session: AsyncSession) -> ColumnElement[bool]:
    """A run with anything the chat period still has to delete or close. Purged run rows stay for ever, so
    without this every one of them would be collected again each night."""
    left: list[ColumnElement[bool]] = [
        Run.task_type.is_not(None),
        Run.status == "awaiting_approval",
        exists().where(RunStep.run_id == Run.id),
        exists().where(RunEvent.run_id == Run.id, RunEvent.type.not_in(TERMINAL_EVENTS)),
        exists().where(Feedback.run_id == Run.id),
    ]
    for name in await _checkpoint_tables(session):
        stored = table(name, column("thread_id"), schema=CHECKPOINT_SCHEMA)
        left.append(
            exists(select(literal(1)).select_from(stored).where(stored.c.thread_id == cast(Run.id, Text)))
        )
    return or_(*left)


async def _close_approvals(session: AsyncSession, run_ids: Sequence[uuid.UUID]) -> int:
    """Old runs still waiting for an approval are failed, with the terminal event their stream ends on."""
    closed = list(
        await session.scalars(
            update(Run)
            .where(among(Run.id, run_ids), Run.status == "awaiting_approval")
            .values(status="failed")
            .returning(Run.id)
        )
    )
    for run_id in closed:
        last = await session.scalar(select(func.max(RunEvent.seq)).where(RunEvent.run_id == run_id))
        session.add(
            RunEvent(run_id=run_id, seq=(last or 0) + 1, type="run.failed", data={"error": CLOSED_APPROVAL})
        )
    await session.flush()
    return len(closed)


async def _purge_chats(session: AsyncSession, cutoff: datetime) -> dict[str, int]:
    conversations = await _idle_conversations(session, cutoff)
    # Runs whose conversation is already gone (a skill replay deletes its conversations) age the same way.
    orphans = select(Run.id).where(
        Run.conversation_id.is_(None),
        Run.created_at < cutoff,
        Run.status != "running",
        await _still_holds_something(session),
    )
    run_ids = list(await session.scalars(select(Run.id).where(among(Run.conversation_id, conversations))))
    run_ids += list(await session.scalars(orphans.with_for_update()))
    counts = {"closed_approvals": await _close_approvals(session, run_ids)}
    counts["run_steps"] = await _count(session, delete(RunStep).where(among(RunStep.run_id, run_ids)))
    counts["run_events"] = await _count(
        session,
        delete(RunEvent).where(among(RunEvent.run_id, run_ids), RunEvent.type.not_in(TERMINAL_EVENTS)),
    )
    counts["feedback"] = await _count(session, delete(Feedback).where(among(Feedback.run_id, run_ids)))
    counts["checkpoint_rows"] = await _delete_checkpoints(session, run_ids)
    # A short label a model wrote about the question.
    await session.execute(update(Run).where(among(Run.id, run_ids)).values(task_type=None))
    counts["messages"] = await _count(
        session, delete(Message).where(among(Message.conversation_id, conversations))
    )
    counts["conversations"] = await _count(
        session, delete(Conversation).where(among(Conversation.id, conversations))
    )
    return counts


def _remove_files(data_dir: Path, paths: Sequence[str]) -> None:
    root = data_dir.resolve()
    for relative in paths:
        path = (root / relative).resolve()
        if path.is_relative_to(root):
            path.unlink(missing_ok=True)


async def apply_retention(
    session: AsyncSession, periods: Periods, *, data_dir: Path, delete_data: bool
) -> dict[str, int]:
    """Delete (or with `delete_data=False` only count) what `periods` no longer keep, in one transaction,
    which this function ends. Files are removed after the commit. Returns non-zero counts by kind."""
    now: datetime = await session.scalar(select(func.now()))  # pyright: ignore[reportAssignmentType]
    counts: dict[str, int] = {}
    screenshots: list[str] = []

    def before(days: int) -> datetime:
        return now - timedelta(days=days)

    if periods.chat_days:
        counts |= await _purge_chats(session, before(periods.chat_days))
    if periods.checkpoint_days:
        ended = select(Run.id).where(Run.status.in_(_ENDED), Run.created_at < before(periods.checkpoint_days))
        ids = list(await session.scalars(ended))
        counts["checkpoint_rows"] = counts.get("checkpoint_rows", 0) + await _delete_checkpoints(session, ids)
    if periods.meeting_days:
        counts["meetings"] = await _count(
            session,
            delete(Meeting).where(
                Meeting.created_at < before(periods.meeting_days), Meeting.status != "processing"
            ),
        )
    if periods.erp_screenshot_days:
        old = ErpRun.created_at < before(periods.erp_screenshot_days)
        taken = select(ErpRun.screenshot_path).where(old, ErpRun.screenshot_path.is_not(None))
        found = list(await session.scalars(taken))
        screenshots += [path for path in found if path]
        await session.execute(update(ErpRun).where(old).values(screenshot_path=None))
        counts["erp_screenshots"] = len(found)
    if periods.audit_days:
        cutoff = before(periods.audit_days)
        expired = ErpRun.created_at < cutoff, ErpRun.status != "running"
        found = list(await session.scalars(select(ErpRun.screenshot_path).where(*expired)))
        screenshots += [path for path in found if path]
        counts["erp_runs"] = await _count(session, delete(ErpRun).where(*expired))
        counts["audit_log"] = await _count(session, delete(AuditLog).where(AuditLog.ts < cutoff))
    counts["sessions"] = await _count(session, delete(AuthSession).where(AuthSession.expires_at <= now))

    counts = {name: number for name, number in counts.items() if number}
    if not delete_data:
        await session.rollback()
        return counts
    if counts:
        kinds = " ".join(f"{name}={number}" for name, number in sorted(counts.items()))
        await record(session, source="api", ctx=None, event="admin_action", detail=f"retention.purge {kinds}")
    await session.commit()
    _remove_files(data_dir, screenshots)
    return counts


def summary(counts: dict[str, Any]) -> str:
    return ", ".join(f"{name}={number}" for name, number in sorted(counts.items())) or "nothing"
