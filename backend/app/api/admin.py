"""Admin API (SPEC §7, `admin` role only): runs, audit log, skill/experience review, costs, metrics.

Date filters (`from`, `to`, inclusive days) and months are calendar dates in Vietnam time (UTC+7), like
department budgets. Review actions (edit/approve/reject) are audited as `admin_action`.
"""

import uuid
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, Select, Text, and_, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import DbSession, require_role
from app.api.inputs import QueryText, RequestBody
from app.audit.cost import BUDGET_TZ, current_month, month_bounds
from app.core.errors import Conflict, DomainError, InvalidInput, NotFound
from app.ingestion.pipeline import resolve_data_path
from app.learning import review
from app.models import (
    AuditLog,
    Conversation,
    Department,
    ErpRun,
    Experience,
    Run,
    RunEvent,
    RunStep,
    Skill,
    User,
)
from app.policy import UserContext

_require_admin = require_role("admin")
router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(_require_admin)])
Admin = Annotated[UserContext, Depends(_require_admin)]

ReviewStatus = Literal["draft", "approved", "rejected", "retired"]
RunStatus = Literal["running", "awaiting_approval", "completed", "failed", "denied"]
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"
LOCAL_TZ: ColumnElement[str] = literal_column("'Asia/Ho_Chi_Minh'", Text())
"""Inlined (not a bind parameter) so the same expression can appear in SELECT and GROUP BY."""

Page = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)]
DateFrom = Annotated[date | None, Query(alias="from")]
DateTo = Annotated[date | None, Query(alias="to")]
Month = Annotated[str | None, Query(pattern=MONTH_PATTERN, description="YYYY-MM (Vietnam time)")]


def _http(exc: DomainError) -> HTTPException:
    if isinstance(exc, NotFound):
        code = status.HTTP_404_NOT_FOUND
    elif isinstance(exc, Conflict):
        code = status.HTTP_409_CONFLICT
    elif isinstance(exc, InvalidInput):
        code = status.HTTP_422_UNPROCESSABLE_CONTENT
    else:
        code = status.HTTP_400_BAD_REQUEST
    return HTTPException(code, exc.message)


def _day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=BUDGET_TZ)


def _date_filters(column: Any, date_from: date | None, date_to: date | None) -> list[ColumnElement[bool]]:
    filters: list[ColumnElement[bool]] = []
    if date_from is not None:
        filters.append(column >= _day_start(date_from))
    if date_to is not None:
        filters.append(column < _day_start(date_to + timedelta(days=1)))
    return filters


def _month(value: str | None) -> date:
    if value is None:
        return current_month()
    year, month = value.split("-")
    return date(int(year), int(month), 1)


async def _count(session: AsyncSession, stmt: Any) -> int:
    return int(await session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0)


# --- response models -----------------------------------------------------------------------------


class SkillRef(BaseModel):
    id: uuid.UUID
    name: str
    version: int
    status: str


class RunOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    username: str
    user_full_name: str
    conversation_id: uuid.UUID | None
    conversation_title: str | None
    status: str
    steps: int
    tokens_in: int
    tokens_out: int
    cost_usd: float
    latency_ms: int | None
    skills_used: list[SkillRef]
    task_type: str | None
    created_at: datetime


class RunsPage(BaseModel):
    items: list[RunOut]
    total: int
    page: int
    page_size: int


class StepOut(BaseModel):
    ord: int
    kind: str
    tool: str | None
    args: dict[str, Any] | None
    result_summary: str | None
    ok: bool | None
    tokens_in: int
    tokens_out: int
    ms: int | None


class EventOut(BaseModel):
    seq: int
    type: str
    data: dict[str, Any]
    created_at: datetime


class RunDetail(RunOut):
    run_steps: list[StepOut]
    events: list[EventOut]


class AuditOut(BaseModel):
    id: uuid.UUID
    ts: datetime
    source: str
    user_id: uuid.UUID | None
    username: str | None
    role: str | None
    run_id: uuid.UUID | None
    event: str
    tool: str | None
    args_redacted: Any
    result_hash: str | None
    detail: str | None


class AuditPage(BaseModel):
    items: list[AuditOut]
    total: int
    page: int
    page_size: int


class ErpRunOut(BaseModel):
    id: uuid.UUID
    run_id: uuid.UUID | None
    username: str | None
    user_full_name: str | None
    kind: str
    action: str
    status: str
    entry: dict[str, Any]
    reference: str | None
    error: str | None
    steps: list[dict[str, Any]]
    blocked: list[dict[str, Any]]
    approval_id: uuid.UUID | None
    has_screenshot: bool
    created_at: datetime
    finished_at: datetime | None


class ErpRunsPage(BaseModel):
    items: list[ErpRunOut]
    total: int
    page: int
    page_size: int


class SkillOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    when_to_use: str
    steps_md: str
    tools: list[str]
    department_scope: str | None
    status: str
    version: int
    parent: SkillRef | None
    diff: str | None
    """Unified diff of `steps_md` against the parent (versions only)."""
    usage_count: int
    success_count: int
    created_from_run: uuid.UUID | None
    approved_by: uuid.UUID | None
    created_at: datetime


class SkillPatch(RequestBody):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, min_length=1, max_length=2000)
    when_to_use: str | None = Field(default=None, min_length=1, max_length=2000)
    steps_md: str | None = Field(default=None, min_length=1, max_length=8000)
    tools: list[str] | None = None
    department_scope: str | None = None
    """`null` makes the skill available to every department."""


class ExperienceOut(BaseModel):
    id: uuid.UUID
    trigger: str
    lesson: str
    polarity: str
    status: str
    source_run: uuid.UUID | None
    created_at: datetime


class ExperiencePatch(RequestBody):
    trigger: str | None = Field(default=None, min_length=1, max_length=1000)
    lesson: str | None = Field(default=None, min_length=1, max_length=2000)
    polarity: Literal["do", "avoid"] | None = None


class CostRow(BaseModel):
    key: str
    """Department code or ISO day."""
    label: str
    runs: int
    tokens_in: int
    tokens_out: int
    tokens: int
    cost_usd: float
    budget_tokens: int | None = None
    budget_used_pct: float | None = None


class CostsOut(BaseModel):
    month: str
    group_by: Literal["department", "day"]
    rows: list[CostRow]
    total_runs: int
    total_tokens: int
    total_cost_usd: float


class TaskTypeMetrics(BaseModel):
    task_type: str
    runs_with_skill: int
    avg_steps_with_skill: float | None
    avg_cost_usd_with_skill: float | None
    runs_without_skill: int
    avg_steps_without_skill: float | None
    avg_cost_usd_without_skill: float | None


class MetricsOut(BaseModel):
    month: str | None
    runs: int
    completed_runs: int
    avg_steps: float | None
    avg_cost_usd: float | None
    avg_latency_ms: float | None
    approvals_approved: int
    approvals_rejected: int
    approval_rate: float | None
    skills: dict[str, int]
    experiences: dict[str, int]
    task_types: list[TaskTypeMetrics]


# --- runs ----------------------------------------------------------------------------------------


def _runs_query() -> Select[Run, str, str, str | None]:
    return (
        select(Run, User.username, User.full_name, Conversation.title)
        .join(User, User.id == Run.user_id)
        .outerjoin(Conversation, Conversation.id == Run.conversation_id)
    )


async def _skill_refs(session: AsyncSession, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, SkillRef]:
    if not ids:
        return {}
    rows = await session.execute(select(Skill).where(Skill.id.in_(set(ids))))
    return {
        skill.id: SkillRef(id=skill.id, name=skill.name, version=skill.version, status=skill.status)
        for skill in rows.scalars()
    }


def _run_out(
    run: Run, username: str, full_name: str, title: str | None, refs: dict[uuid.UUID, SkillRef]
) -> dict[str, Any]:
    return {
        "id": run.id,
        "user_id": run.user_id,
        "username": username,
        "user_full_name": full_name,
        "conversation_id": run.conversation_id,
        "conversation_title": title,
        "status": run.status,
        "steps": run.steps,
        "tokens_in": run.tokens_in,
        "tokens_out": run.tokens_out,
        "cost_usd": float(run.cost_usd or 0),
        "latency_ms": run.latency_ms,
        "skills_used": [refs[i] for i in (run.skills_used or []) if i in refs],
        "task_type": run.task_type,
        "created_at": run.created_at,
    }


@router.get("/runs")
async def list_runs(
    session: DbSession,
    user: QueryText = None,
    status_: Annotated[RunStatus | None, Query(alias="status")] = None,
    date_from: DateFrom = None,
    date_to: DateTo = None,
    page: Page = 1,
    page_size: PageSize = DEFAULT_PAGE_SIZE,
) -> RunsPage:
    """Runs, newest first. `user` = username."""
    stmt = _runs_query()
    if user:
        stmt = stmt.where(User.username == user)
    if status_:
        stmt = stmt.where(Run.status == status_)
    for condition in _date_filters(Run.created_at, date_from, date_to):
        stmt = stmt.where(condition)
    total = await _count(session, stmt)
    rows = (
        await session.execute(
            stmt.order_by(Run.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
        )
    ).all()
    refs = await _skill_refs(session, [i for row in rows for i in (row[0].skills_used or [])])
    items = [RunOut.model_validate(_run_out(run, name, full, title, refs)) for run, name, full, title in rows]
    return RunsPage(items=items, total=total, page=page, page_size=page_size)


@router.get("/runs/{run_id}")
async def get_run(run_id: uuid.UUID, session: DbSession, include_deltas: bool = False) -> RunDetail:
    """One run with its steps and SSE events (`message.delta` only with `include_deltas=true`)."""
    found = (await session.execute(_runs_query().where(Run.id == run_id))).one_or_none()
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy lượt chạy.")
    run, username, full_name, title = found
    refs = await _skill_refs(session, list(run.skills_used or []))
    steps = (
        await session.execute(select(RunStep).where(RunStep.run_id == run_id).order_by(RunStep.ord))
    ).scalars()
    events_stmt = select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.seq)
    if not include_deltas:
        events_stmt = events_stmt.where(RunEvent.type != "message.delta")
    events = (await session.execute(events_stmt)).scalars()
    return RunDetail.model_validate(
        {
            **_run_out(run, username, full_name, title, refs),
            "run_steps": [
                StepOut(
                    ord=s.ord,
                    kind=s.kind,
                    tool=s.tool,
                    args=s.args,
                    result_summary=s.result_summary,
                    ok=s.ok,
                    tokens_in=s.tokens_in,
                    tokens_out=s.tokens_out,
                    ms=s.ms,
                )
                for s in steps
            ],
            "events": [
                EventOut(seq=e.seq, type=e.type, data=e.data, created_at=e.created_at) for e in events
            ],
        }
    )


# --- audit ---------------------------------------------------------------------------------------


@router.get("/audit")
async def list_audit(
    session: DbSession,
    event: QueryText = None,
    user: QueryText = None,
    tool: QueryText = None,
    date_from: DateFrom = None,
    date_to: DateTo = None,
    page: Page = 1,
    page_size: PageSize = DEFAULT_PAGE_SIZE,
) -> AuditPage:
    """Audit rows, newest first. `user` = username."""
    stmt = select(AuditLog, User.username).outerjoin(User, User.id == AuditLog.user_id)
    if event:
        stmt = stmt.where(AuditLog.event == event)
    if user:
        stmt = stmt.where(User.username == user)
    if tool:
        stmt = stmt.where(AuditLog.tool == tool)
    for condition in _date_filters(AuditLog.ts, date_from, date_to):
        stmt = stmt.where(condition)
    total = await _count(session, stmt)
    rows = (
        await session.execute(
            stmt.order_by(AuditLog.ts.desc(), AuditLog.id).offset((page - 1) * page_size).limit(page_size)
        )
    ).all()
    items = [
        AuditOut(
            id=row.id,
            ts=row.ts,
            source=row.source,
            user_id=row.user_id,
            username=username,
            role=row.role,
            run_id=row.run_id,
            event=row.event,
            tool=row.tool,
            args_redacted=row.args_redacted,
            result_hash=row.result_hash,
            detail=row.detail,
        )
        for row, username in rows
    ]
    return AuditPage(items=items, total=total, page=page, page_size=page_size)


# --- browser agent runs --------------------------------------------------------------------------


@router.get("/erp-runs")
async def list_erp_runs(
    session: DbSession, page: Page = 1, page_size: PageSize = DEFAULT_PAGE_SIZE
) -> ErpRunsPage:
    """Every run of the browser agent on the ERP, newest first."""
    stmt = select(ErpRun, User.username, User.full_name).outerjoin(User, User.id == ErpRun.user_id)
    total = await _count(session, stmt)
    rows = (
        await session.execute(
            stmt.order_by(ErpRun.created_at.desc(), ErpRun.id).offset((page - 1) * page_size).limit(page_size)
        )
    ).all()
    items = [
        ErpRunOut(
            id=row.id,
            run_id=row.run_id,
            username=username,
            user_full_name=full_name,
            kind=row.kind,
            action=row.action,
            status=row.status,
            entry=row.entry,
            reference=row.reference,
            error=row.error,
            steps=row.steps,
            blocked=row.blocked,
            approval_id=row.approval_id,
            has_screenshot=row.screenshot_path is not None,
            created_at=row.created_at,
            finished_at=row.finished_at,
        )
        for row, username, full_name in rows
    ]
    return ErpRunsPage(items=items, total=total, page=page, page_size=page_size)


@router.get("/erp-runs/{erp_run_id}/screenshot", response_class=FileResponse)
async def erp_run_screenshot(erp_run_id: uuid.UUID, session: DbSession) -> FileResponse:
    row = await session.get(ErpRun, erp_run_id)
    path = resolve_data_path(row.screenshot_path) if row and row.screenshot_path else None
    if path is None or not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Không có ảnh chụp cho lượt này.")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, no-store"})


# --- skills --------------------------------------------------------------------------------------


async def _skill_out(session: AsyncSession, skill: Skill) -> SkillOut:
    parent = await session.get(Skill, skill.parent_id) if skill.parent_id else None
    return SkillOut(
        id=skill.id,
        name=skill.name,
        description=skill.description,
        when_to_use=skill.when_to_use,
        steps_md=skill.steps_md,
        tools=list(skill.tools or []),
        department_scope=skill.department_scope,
        status=skill.status,
        version=skill.version,
        parent=SkillRef(id=parent.id, name=parent.name, version=parent.version, status=parent.status)
        if parent
        else None,
        diff=review.steps_diff(parent, skill) if parent else None,
        usage_count=skill.usage_count,
        success_count=skill.success_count,
        created_from_run=skill.created_from_run,
        approved_by=skill.approved_by,
        created_at=skill.created_at,
    )


@router.get("/skills")
async def list_skills(
    session: DbSession, status_: Annotated[ReviewStatus | None, Query(alias="status")] = None
) -> list[SkillOut]:
    stmt = select(Skill).order_by(Skill.created_at.desc())
    if status_:
        stmt = stmt.where(Skill.status == status_)
    skills = list((await session.execute(stmt)).scalars())
    return [await _skill_out(session, skill) for skill in skills]


@router.patch("/skills/{skill_id}")
async def patch_skill(skill_id: uuid.UUID, body: SkillPatch, ctx: Admin, session: DbSession) -> SkillOut:
    changes = {name: getattr(body, name) for name in body.model_fields_set}
    try:
        skill = await review.edit_skill(session, ctx, skill_id, changes)
    except DomainError as exc:
        raise _http(exc) from exc
    return await _skill_out(session, skill)


@router.post("/skills/{skill_id}/approve")
async def approve_skill(skill_id: uuid.UUID, ctx: Admin, session: DbSession) -> SkillOut:
    try:
        skill = await review.approve_skill(session, ctx, skill_id)
    except DomainError as exc:
        raise _http(exc) from exc
    return await _skill_out(session, skill)


@router.post("/skills/{skill_id}/reject")
async def reject_skill(skill_id: uuid.UUID, ctx: Admin, session: DbSession) -> SkillOut:
    try:
        skill = await review.reject_skill(session, ctx, skill_id)
    except DomainError as exc:
        raise _http(exc) from exc
    return await _skill_out(session, skill)


# --- experiences ---------------------------------------------------------------------------------


def _experience_out(experience: Experience) -> ExperienceOut:
    return ExperienceOut(
        id=experience.id,
        trigger=experience.trigger,
        lesson=experience.lesson,
        polarity=experience.polarity,
        status=experience.status,
        source_run=experience.source_run,
        created_at=experience.created_at,
    )


@router.get("/experiences")
async def list_experiences(
    session: DbSession, status_: Annotated[ReviewStatus | None, Query(alias="status")] = None
) -> list[ExperienceOut]:
    stmt = select(Experience).order_by(Experience.created_at.desc())
    if status_:
        stmt = stmt.where(Experience.status == status_)
    return [_experience_out(row) for row in (await session.execute(stmt)).scalars()]


@router.patch("/experiences/{experience_id}")
async def patch_experience(
    experience_id: uuid.UUID, body: ExperiencePatch, ctx: Admin, session: DbSession
) -> ExperienceOut:
    changes = {name: getattr(body, name) for name in body.model_fields_set}
    try:
        experience = await review.edit_experience(session, ctx, experience_id, changes)
    except DomainError as exc:
        raise _http(exc) from exc
    return _experience_out(experience)


@router.post("/experiences/{experience_id}/approve")
async def approve_experience(experience_id: uuid.UUID, ctx: Admin, session: DbSession) -> ExperienceOut:
    try:
        experience = await review.approve_experience(session, ctx, experience_id)
    except DomainError as exc:
        raise _http(exc) from exc
    return _experience_out(experience)


@router.post("/experiences/{experience_id}/reject")
async def reject_experience(experience_id: uuid.UUID, ctx: Admin, session: DbSession) -> ExperienceOut:
    try:
        experience = await review.reject_experience(session, ctx, experience_id)
    except DomainError as exc:
        raise _http(exc) from exc
    return _experience_out(experience)


# --- costs and metrics ---------------------------------------------------------------------------


def _pct(used: int, budget: int) -> float | None:
    return round(100.0 * used / budget, 2) if budget > 0 else None


@router.get("/costs")
async def costs(
    session: DbSession,
    group_by: Literal["department", "day"] = "department",
    month: Month = None,
) -> CostsOut:
    """Token usage and cost per department (with the monthly budget and % used) or per day."""
    start, end = month_bounds(_month(month))
    in_month = and_(Run.created_at >= start, Run.created_at < end)
    rows: list[CostRow] = []
    if group_by == "department":
        result = await session.execute(
            select(
                Department.code,
                Department.name,
                Department.monthly_token_budget,
                func.count(Run.id),
                func.coalesce(func.sum(Run.tokens_in), 0),
                func.coalesce(func.sum(Run.tokens_out), 0),
                func.coalesce(func.sum(Run.cost_usd), 0),
            )
            .select_from(Department)
            .outerjoin(User, User.department_id == Department.id)
            .outerjoin(Run, and_(Run.user_id == User.id, in_month))
            .group_by(Department.id)
            .order_by(Department.code)
        )
        for code, name, budget, runs, t_in, t_out, cost in result.all():
            tokens = int(t_in) + int(t_out)
            rows.append(
                CostRow(
                    key=code,
                    label=name,
                    runs=int(runs),
                    tokens_in=int(t_in),
                    tokens_out=int(t_out),
                    tokens=tokens,
                    cost_usd=round(float(cost), 6),
                    budget_tokens=int(budget),
                    budget_used_pct=_pct(tokens, int(budget)),
                )
            )
    else:
        day = func.date(func.timezone(LOCAL_TZ, Run.created_at))
        result = await session.execute(
            select(
                day,
                func.count(Run.id),
                func.coalesce(func.sum(Run.tokens_in), 0),
                func.coalesce(func.sum(Run.tokens_out), 0),
                func.coalesce(func.sum(Run.cost_usd), 0),
            )
            .where(in_month)
            .group_by(day)
            .order_by(day)
        )
        for value, runs, t_in, t_out, cost in result.all():
            key = value.isoformat() if isinstance(value, date) else str(value)
            rows.append(
                CostRow(
                    key=key,
                    label=key,
                    runs=int(runs),
                    tokens_in=int(t_in),
                    tokens_out=int(t_out),
                    tokens=int(t_in) + int(t_out),
                    cost_usd=round(float(cost), 6),
                )
            )
    return CostsOut(
        month=f"{start:%Y-%m}",
        group_by=group_by,
        rows=rows,
        total_runs=sum(row.runs for row in rows),
        total_tokens=sum(row.tokens for row in rows),
        total_cost_usd=round(sum(row.cost_usd for row in rows), 6),
    )


def _avg(value: Any) -> float | None:
    return round(float(value), 2) if value is not None else None


def _avg_usd(value: Any) -> float | None:
    return round(float(value), 6) if value is not None else None


@router.get("/metrics")
async def metrics(session: DbSession, month: Month = None) -> MetricsOut:
    """KPIs (all time, or one month) and average tool steps per task type with vs without skills."""
    run_filter: list[ColumnElement[bool]] = []
    audit_filter: list[ColumnElement[bool]] = [AuditLog.event == "approval"]
    if month is not None:
        start, end = month_bounds(_month(month))
        run_filter += [Run.created_at >= start, Run.created_at < end]
        audit_filter += [AuditLog.ts >= start, AuditLog.ts < end]
    completed = and_(Run.status == "completed", *run_filter)

    total = int(await session.scalar(select(func.count(Run.id)).where(*run_filter)) or 0)
    done, avg_steps, avg_cost, avg_latency = (
        await session.execute(
            select(
                func.count(Run.id), func.avg(Run.steps), func.avg(Run.cost_usd), func.avg(Run.latency_ms)
            ).where(completed)
        )
    ).one()
    approved = int(
        await session.scalar(
            select(func.count(AuditLog.id)).where(*audit_filter, AuditLog.detail.like("%approve=true%"))
        )
        or 0
    )
    rejected = int(
        await session.scalar(
            select(func.count(AuditLog.id)).where(*audit_filter, AuditLog.detail.like("%approve=false%"))
        )
        or 0
    )
    skills = {
        str(s): int(n)
        for s, n in (await session.execute(select(Skill.status, func.count()).group_by(Skill.status))).all()
    }
    experiences = {
        str(s): int(n)
        for s, n in (
            await session.execute(select(Experience.status, func.count()).group_by(Experience.status))
        ).all()
    }

    with_skill = func.cardinality(Run.skills_used) > literal_column("0")
    by_type = await session.execute(
        select(Run.task_type, with_skill, func.count(Run.id), func.avg(Run.steps), func.avg(Run.cost_usd))
        .where(completed, Run.task_type.is_not(None))
        .group_by(Run.task_type, with_skill)
        .order_by(Run.task_type)
    )
    grouped: dict[str, TaskTypeMetrics] = {}
    for task_type, used_skill, count, steps, cost in by_type.all():
        entry = grouped.setdefault(
            str(task_type),
            TaskTypeMetrics(
                task_type=str(task_type),
                runs_with_skill=0,
                avg_steps_with_skill=None,
                avg_cost_usd_with_skill=None,
                runs_without_skill=0,
                avg_steps_without_skill=None,
                avg_cost_usd_without_skill=None,
            ),
        )
        if used_skill:
            entry.runs_with_skill, entry.avg_steps_with_skill = int(count), _avg(steps)
            entry.avg_cost_usd_with_skill = _avg_usd(cost)
        else:
            entry.runs_without_skill, entry.avg_steps_without_skill = int(count), _avg(steps)
            entry.avg_cost_usd_without_skill = _avg_usd(cost)

    decided = approved + rejected
    return MetricsOut(
        month=month,
        runs=total,
        completed_runs=int(done),
        avg_steps=_avg(avg_steps),
        avg_cost_usd=_avg_usd(avg_cost),
        avg_latency_ms=_avg(avg_latency),
        approvals_approved=approved,
        approvals_rejected=rejected,
        approval_rate=round(approved / decided, 4) if decided else None,
        skills=skills,
        experiences=experiences,
        task_types=list(grouped.values()),
    )
