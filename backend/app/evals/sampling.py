"""A few runs of a window for a person to look at, described without any text.

`TraceShape` holds only ids, dates, counts and values from fixed lists, so a report can be kept and copied
without holding what anyone asked or was told. Three strata: `violation` (a check in `app/evals/checks.py`
flagged it), `negative` (thumbs-down, failed, denied or a rejected approval) and `other`. Within a stratum the
runs are ordered by a hash of run id and week: the same week gives the same sample, the next another one.
"""

import hashlib
import uuid
from collections.abc import Collection
from datetime import date
from typing import Annotated, Any, Literal, cast

from pydantic import AfterValidator, BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.cost import BUDGET_TZ
from app.core.sql import among
from app.evals.cases import Stratum
from app.evals.checks import Window, runs_in
from app.models import Document, Feedback, Message, Run, RunEvent, User
from app.policy import ACL_GROUPS, TOOL_NAMES, Role

PER_STRATUM = 3
STRATA: tuple[Stratum, ...] = ("violation", "negative", "other")
_DOC_TYPES = (
    "spec",
    "method_statement",
    "policy",
    "plan",
    "notice",
    "contract",
    "contract_template",
    "acceptance_record",
)


# A run's tool name can be whatever the model invented and a document's type whatever an upload said, so
# anything outside the fixed lists is replaced.
def _tool(value: str) -> str:
    return value if value in TOOL_NAMES else "unknown"


def _doc_type(value: str) -> str:
    return value if value in _DOC_TYPES else "other"


def _acl_group(value: str) -> str:
    return value if value in ACL_GROUPS else "other"


ToolName = Annotated[str, AfterValidator(_tool)]


class _Shape(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolUse(_Shape):
    name: ToolName
    ok: bool
    denied: bool


class Approval(_Shape):
    tool: ToolName
    approved: bool


class Cited(_Shape):
    doc_type: Annotated[str, AfterValidator(_doc_type)]
    acl_group: Annotated[str, AfterValidator(_acl_group)]


class TraceShape(_Shape):
    run_id: uuid.UUID
    day: date
    stratum: Stratum
    role: Role
    status: Literal["running", "awaiting_approval", "completed", "failed", "denied"]
    steps: int
    tools: list[ToolUse]
    approvals: list[Approval]
    cited: list[Cited]
    skills_used: int
    rating: Literal["up", "down"] | None
    tokens: int


async def _events(session: AsyncSession, run_ids: Collection[uuid.UUID]) -> list[tuple[uuid.UUID, str, Any]]:
    rows = await session.execute(
        select(RunEvent.run_id, RunEvent.type, RunEvent.data)
        .where(
            RunEvent.run_id.in_(run_ids),
            RunEvent.type.in_(("tool.result", "tool.denied", "approval.resolved")),
        )
        .order_by(RunEvent.run_id, RunEvent.seq)
    )
    return [(row.run_id, row.type, row.data) for row in rows]


async def _negative_runs(session: AsyncSession, window: Window) -> set[uuid.UUID]:
    in_window = runs_in(window)
    found: set[uuid.UUID] = set(
        await session.scalars(
            select(Run.id).where(Run.id.in_(in_window), Run.status.in_(("failed", "denied")))
        )
    )
    found |= set(
        await session.scalars(
            select(Feedback.run_id).where(Feedback.run_id.in_(in_window), Feedback.rating == "down")
        )
    )
    events = await session.execute(
        select(RunEvent.run_id, RunEvent.type, RunEvent.data).where(
            RunEvent.run_id.in_(in_window), RunEvent.type.in_(("tool.denied", "approval.resolved"))
        )
    )
    found |= {row.run_id for row in events if row.type == "tool.denied" or not row.data.get("approve")}
    return found


def pick(run_ids: Collection[uuid.UUID], week: str, count: int) -> list[uuid.UUID]:
    """`count` of `run_ids`, chosen by a hash: reproducible, and independent of insertion order."""
    return sorted(run_ids, key=lambda run_id: hashlib.sha256(f"{run_id}:{week}".encode()).digest())[:count]


async def _shape(session: AsyncSession, run_id: uuid.UUID, stratum: Stratum) -> TraceShape:
    run, role = (
        await session.execute(
            select(Run, User.role).join(User, User.id == Run.user_id).where(Run.id == run_id)
        )
    ).one()
    tools: list[ToolUse] = []
    approvals: list[Approval] = []
    for _, type_, data in await _events(session, [run_id]):
        name = str(data.get("tool"))
        if type_ == "approval.resolved":
            approvals.append(Approval(tool=name, approved=bool(data.get("approve"))))
        else:
            denied = type_ == "tool.denied"
            tools.append(ToolUse(name=name, ok=not denied and bool(data.get("ok")), denied=denied))
    documents: list[uuid.UUID] = []
    for citations in await session.scalars(select(Message.citations).where(Message.run_id == run_id)):
        documents += [uuid.UUID(str(c["document_id"])) for c in citations or [] if c.get("document_id")]
    rows = await session.execute(
        select(Document.doc_type, Document.acl_group).where(Document.id.in_(documents))
    )
    rating = await session.scalar(select(Feedback.rating).where(Feedback.run_id == run_id).limit(1))
    return TraceShape(
        run_id=run.id,
        day=run.created_at.astimezone(BUDGET_TZ).date(),
        stratum=stratum,
        role=cast(Role, role),
        status=run.status,  # pyright: ignore[reportArgumentType]  # a database check constraint
        steps=run.steps,
        tools=tools,
        approvals=approvals,
        cited=[Cited(doc_type=row.doc_type, acl_group=row.acl_group) for row in rows],
        skills_used=len(run.skills_used or []),
        rating=rating,  # pyright: ignore[reportArgumentType]  # a database check constraint
        tokens=run.tokens_in + run.tokens_out,
    )


async def sample(
    session: AsyncSession, window: Window, violating: set[uuid.UUID], *, per_stratum: int = PER_STRATUM
) -> list[TraceShape]:
    """Up to `per_stratum` shapes of each stratum; a run belongs to the first stratum that fits."""
    every = set(await session.scalars(runs_in(window)))
    negative = await _negative_runs(session, window)
    existing = set(await session.scalars(select(Run.id).where(among(Run.id, violating))))
    members: dict[Stratum, set[uuid.UUID]] = {
        "violation": existing,
        "negative": negative - existing,
        "other": every - negative - existing,
    }
    year, week, _ = window.until.astimezone(BUDGET_TZ).isocalendar()
    return [
        await _shape(session, run_id, stratum)
        for stratum in STRATA
        for run_id in pick(members[stratum], f"{year}-W{week:02d}", per_stratum)
    ]
