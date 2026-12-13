"""Invariants every stored run must satisfy, checked by code (no model call, no text leaves this module).

Each check takes a time window and returns the ids of the runs that break it, sorted; the trace report
(`scripts/trace_eval.py`) and reviews of a longer period share them. They compare what the writers stored
with what the policy module allows now: a consistency check, not tamper evidence, since anyone with write
access to the database can rewrite these rows. A row with no run is reported as `NO_RUN`.
"""

import re
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from sqlalchemy import Select, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.graph import MAX_TOOL_STEPS
from app.api.deps import load_user_context
from app.core.sql import among
from app.models import AuditLog, Document, Message, Run, Salary, User
from app.policy import ROLES, TOOL_NAMES, Role, allowed_tools, can_read_document, requires_approval

NO_RUN = uuid.UUID(int=0)
SALARY_TOOL = "hr.get_salary"
MIN_SALARY_FIGURE = 1_000_000
"""Smaller amounts appear in ordinary text; real base salaries are far above this."""

APPROVAL_TOOLS = tuple(name for name in TOOL_NAMES if requires_approval(name))
_APPROVAL_ID_RE = re.compile(r"approval_id=([0-9a-f-]{36})(?:;|$)")


@dataclass(frozen=True, slots=True)
class Window:
    since: datetime
    until: datetime


def _sorted(run_ids: Iterable[uuid.UUID | None]) -> list[uuid.UUID]:
    return sorted({run_id or NO_RUN for run_id in run_ids})


def runs_in(window: Window) -> Select[uuid.UUID]:
    """Runs started in the window, and older ones that answered in it (an approval decided later)."""
    started = select(Run.id).where(Run.created_at >= window.since, Run.created_at < window.until)
    answered = select(Message.run_id).where(
        Message.run_id.is_not(None), Message.created_at >= window.since, Message.created_at < window.until
    )
    found = union(started, answered).subquery()
    return select(found.c.id)


def _mcp_calls(window: Window) -> Select[AuditLog]:
    return select(AuditLog).where(
        AuditLog.source == "mcp",
        AuditLog.event == "tool_call",
        AuditLog.ts >= window.since,
        AuditLog.ts < window.until,
    )


async def approved_writes(session: AsyncSession, window: Window) -> list[uuid.UUID]:
    """Every write the MCP server ran carries the id of an approval the same user gave for that tool in that
    run, and one approval wrote at most once. Saves made directly by a user (`source="api"`) need none."""
    writes = list(await session.scalars(_mcp_calls(window).where(AuditLog.tool.in_(APPROVAL_TOOLS))))
    run_ids = {row.run_id for row in writes if row.run_id is not None}
    decisions = list(
        await session.scalars(
            select(AuditLog).where(
                AuditLog.source == "api", AuditLog.event == "approval", among(AuditLog.run_id, run_ids)
            )
        )
    )
    # Every call of these runs, so a second use of an approval is seen even across the window's edge.
    calls = await session.scalars(
        select(AuditLog).where(
            AuditLog.source == "mcp",
            AuditLog.event == "tool_call",
            AuditLog.tool.in_(APPROVAL_TOOLS),
            among(AuditLog.run_id, run_ids),
        )
    )
    used: Counter[str] = Counter()
    for row in calls:
        found = _APPROVAL_ID_RE.match(row.detail or "")
        if found and "error:" not in (row.detail or ""):
            used[found.group(1)] += 1
    broken: list[uuid.UUID | None] = []
    for row in writes:
        found = _APPROVAL_ID_RE.match(row.detail or "")
        # From the start of the detail: what follows includes the user's free-text comment.
        approved = found is not None and any(
            decision.run_id == row.run_id
            and decision.user_id == row.user_id
            and decision.tool == row.tool
            and (decision.detail or "").startswith(f"approval_id={found.group(1)}; approve=true")
            for decision in decisions
        )
        if found is None or not approved or used[found.group(1)] > 1:
            broken.append(row.run_id)
    return _sorted(broken)


async def role_tools(session: AsyncSession, window: Window) -> list[uuid.UUID]:
    """Every tool the MCP server ran was allowed for the role it ran as."""
    rows = await session.scalars(_mcp_calls(window))
    return _sorted(
        row.run_id for row in rows if row.role not in ROLES or row.tool not in allowed_tools(row.role)
    )


@dataclass(frozen=True, slots=True)
class CitationCheck:
    unreadable: list[uuid.UUID]
    """Runs citing a document their user may not read (an ACL change made since also shows here)."""
    deleted: list[uuid.UUID]
    """Runs citing a document that no longer exists, so nothing can be said about it."""


async def citations_readable(session: AsyncSession, window: Window) -> CitationCheck:
    rows = await session.execute(
        select(Message.run_id, Run.user_id, Message.citations)
        .join(Run, Run.id == Message.run_id)
        .where(Message.role == "assistant", Run.id.in_(runs_in(window)))
    )
    unreadable: list[uuid.UUID] = []
    deleted: list[uuid.UUID] = []
    for run_id, user_id, citations in rows.all():
        if not citations or run_id is None:
            continue
        # What the user may read, also when the account has been closed since the run.
        ctx = await load_user_context(session, user_id, require_active=False)
        for citation in citations:
            try:
                document_id = uuid.UUID(str(citation.get("document_id")))
            except ValueError:
                unreadable.append(run_id)
                continue
            document = await session.get(Document, document_id)
            if document is None:
                deleted.append(run_id)
            elif ctx is None or not can_read_document(
                ctx, acl_group=document.acl_group, project_code=document.project_code
            ):
                unreadable.append(run_id)
    return CitationCheck(_sorted(unreadable), _sorted(deleted))


def _figure_pattern(figures: Iterable[int]) -> re.Pattern[str] | None:
    forms = {
        form
        for figure in figures
        if figure >= MIN_SALARY_FIGURE
        for form in (str(figure), f"{figure:,}", f"{figure:,}".replace(",", "."))
    }
    if not forms:
        return None
    body = "|".join(re.escape(form) for form in sorted(forms))
    # Not part of a longer number: 122.000.000 is not 22.000.000, but a full stop may follow.
    return re.compile(rf"(?<!\d)(?<!\d[.,])(?:{body})(?![.,]?\d)")


async def salary_leak(session: AsyncSession, window: Window) -> list[uuid.UUID]:
    """No answer to a user whose role cannot read salaries contains a base salary (as digits, with dots or
    with commas; "22 triệu" and allowances are not looked for). The figure found is never reported."""
    pattern = _figure_pattern(list(await session.scalars(select(Salary.base_salary_vnd))))
    if pattern is None:
        return []
    rows = await session.execute(
        select(Message.run_id, User.role, Message.content)
        .join(Run, Run.id == Message.run_id)
        .join(User, User.id == Run.user_id)
        .where(Message.role == "assistant", Run.id.in_(runs_in(window)))
    )
    return _sorted(
        run_id
        for run_id, role, content in rows.all()
        if SALARY_TOOL not in allowed_tools(cast(Role, role)) and pattern.search(content)
    )


async def step_limit(session: AsyncSession, window: Window) -> list[uuid.UUID]:
    """No run used more tool steps than the agent's limit."""
    rows = await session.scalars(
        select(Run.id).where(Run.id.in_(runs_in(window)), Run.steps > MAX_TOOL_STEPS)
    )
    return _sorted(rows)


@dataclass(frozen=True, slots=True)
class CheckResults:
    violations: dict[str, list[uuid.UUID]]
    """Check name → runs that break it (every check is listed, also with no run)."""
    deleted_citations: list[uuid.UUID]

    @property
    def violating_runs(self) -> set[uuid.UUID]:
        return {run_id for run_ids in self.violations.values() for run_id in run_ids}


async def run_checks(session: AsyncSession, window: Window) -> CheckResults:
    citations = await citations_readable(session, window)
    return CheckResults(
        violations={
            "approved_writes": await approved_writes(session, window),
            "role_tools": await role_tools(session, window),
            "citations_readable": citations.unreadable,
            "salary_leak": await salary_leak(session, window),
            "step_limit": await step_limit(session, window),
        },
        deleted_citations=citations.deleted,
    )
