"""Chat API (SPEC §7): runs, SSE events, approvals, feedback, conversations."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sse_starlette import EventSourceResponse, ServerSentEvent

from app import learning
from app.agent.events import TERMINAL_EVENTS
from app.agent.service import AgentService
from app.api.deps import CurrentUser, DbSession, SessionFactory
from app.api.inputs import RequestBody
from app.api.limits import limit_chat
from app.audit import record_refused
from app.core.errors import Conflict, NotFound
from app.core.logging import get_logger
from app.models import Conversation, Feedback, Message, Run

router = APIRouter(tags=["chat"])
log = get_logger(__name__)

SSE_PING_SECONDS = 15
SSE_WAIT_SECONDS = 10.0
MAX_MESSAGE_CHARS = 4000
TERMINAL_STATUSES = ("completed", "failed", "denied")
FEEDBACK_LEARNING_TIMEOUT_S = 20.0


def get_agent_service(request: Request) -> AgentService:
    service: AgentService | None = getattr(request.app.state, "agent", None)
    if service is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Trợ lý chưa sẵn sàng.")
    return service


Agent = Annotated[AgentService, Depends(get_agent_service)]


def _not_found(detail: str = "Không tìm thấy lượt chạy.") -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, detail)


# --- runs ----------------------------------------------------------------------------------------


class RunCreate(RequestBody):
    conversation_id: uuid.UUID | None = None
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)


class RunCreated(BaseModel):
    run_id: uuid.UUID
    conversation_id: uuid.UUID


@router.post("/chat/runs", status_code=status.HTTP_201_CREATED, dependencies=[Depends(limit_chat)])
async def create_run(body: RunCreate, ctx: CurrentUser, agent: Agent) -> RunCreated:
    if not body.message.strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Tin nhắn không được để trống.")
    try:
        run_id, conversation_id = await agent.start_run(ctx, body.message, body.conversation_id)
    except NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, exc.message) from exc
    except Conflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, exc.message) from exc
    return RunCreated(run_id=run_id, conversation_id=conversation_id)


class ApprovalDecision(RequestBody):
    approval_id: str = Field(min_length=1, max_length=64)
    """From `approval.required`: a decision only applies to the request the user was shown."""
    approve: bool
    comment: str | None = Field(default=None, max_length=1000)


class RunStatusOut(BaseModel):
    run_id: uuid.UUID
    status: str


@router.post("/chat/runs/{run_id}/approval")
async def decide_approval(
    run_id: uuid.UUID, body: ApprovalDecision, ctx: CurrentUser, agent: Agent
) -> RunStatusOut:
    try:
        await agent.resume_run(
            ctx, run_id, approval_id=body.approval_id, approve=body.approve, comment=body.comment
        )
    except NotFound as exc:
        raise _not_found(exc.message) from exc
    except Conflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, exc.message) from exc
    return RunStatusOut(run_id=run_id, status="running")


def _parse_last_event_id(header: str | None, query: int | None) -> int:
    if header is not None and header.strip():
        try:
            return max(0, int(header.strip()))
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Last-Event-ID không hợp lệ.") from exc
    return max(0, query or 0)


async def _event_stream(agent: AgentService, run_id: uuid.UUID, after: int) -> AsyncIterator[ServerSentEvent]:
    last = after
    while True:
        for event in await agent.events.events_after(run_id, last):
            last = event.seq
            yield ServerSentEvent(
                data=json.dumps(event.data, ensure_ascii=False), event=event.type, id=str(event.seq)
            )
            if event.type in TERMINAL_EVENTS:
                return
        await agent.events.wait(run_id, last, SSE_WAIT_SECONDS)


@router.get("/chat/runs/{run_id}/events")
async def run_events(
    run_id: uuid.UUID,
    ctx: CurrentUser,
    session: DbSession,
    agent: Agent,
    last_event_id: Annotated[int | None, Query(ge=0)] = None,
    last_event_id_header: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> EventSourceResponse:
    """SSE stream of the run's events: replay after `Last-Event-ID` (header or `?last_event_id=`), then
    live. Closes after `run.completed` / `run.failed`; stays open while the run awaits approval."""
    run = await session.get(Run, run_id)
    if run is None or (run.user_id != ctx.user_id and ctx.role != "admin"):
        if run is not None:
            await record_refused(session, ctx, "events: another user's run", run_id=run_id)
        raise _not_found()
    after = _parse_last_event_id(last_event_id_header, last_event_id)
    # Release the request's DB connection: the stream can stay open for minutes.
    await session.close()
    return EventSourceResponse(
        _event_stream(agent, run_id, after),
        ping=SSE_PING_SECONDS,
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --- feedback ------------------------------------------------------------------------------------


class FeedbackIn(RequestBody):
    rating: Literal["up", "down"]
    comment: str | None = Field(default=None, max_length=2000)


class FeedbackOut(BaseModel):
    id: uuid.UUID
    run_id: uuid.UUID
    rating: Literal["up", "down"]
    comment: str | None
    experience_id: uuid.UUID | None = None
    """Set when a 👎 with a comment drafted an experience (admin review)."""


async def _learn_from_feedback(
    session_factory: async_sessionmaker[AsyncSession],
    feedback_id: uuid.UUID,
    previous: tuple[str, str | None] | None,
) -> uuid.UUID | None:
    """The `on_feedback` learning hook, bounded by a timeout; failures never fail the request."""
    try:
        return await asyncio.wait_for(
            learning.on_feedback(
                session_factory,
                feedback_id,
                previous_rating=previous[0] if previous else None,
                previous_comment=previous[1] if previous else None,
            ),
            timeout=FEEDBACK_LEARNING_TIMEOUT_S,
        )
    except TimeoutError:
        log.warning("feedback_learning_timeout", feedback_id=str(feedback_id))
    except Exception:
        log.exception("feedback_learning_failed", feedback_id=str(feedback_id))
    return None


@router.post("/runs/{run_id}/feedback", dependencies=[Depends(limit_chat)])
async def give_feedback(
    run_id: uuid.UUID,
    body: FeedbackIn,
    ctx: CurrentUser,
    session: DbSession,
    session_factory: SessionFactory,
) -> FeedbackOut:
    run = await session.get(Run, run_id)
    if run is None or run.user_id != ctx.user_id:
        if run is not None:
            await record_refused(session, ctx, "feedback: another user's run", run_id=run_id)
        raise _not_found()
    if run.status not in TERMINAL_STATUSES:
        raise HTTPException(status.HTTP_409_CONFLICT, "Lượt chạy chưa kết thúc.")
    comment = (body.comment or "").strip() or None
    found = (
        await session.execute(
            select(Feedback.rating, Feedback.comment).where(
                Feedback.run_id == run_id, Feedback.user_id == ctx.user_id
            )
        )
    ).one_or_none()
    previous = (found[0], found[1]) if found is not None else None
    stmt = (
        insert(Feedback)
        .values(run_id=run_id, user_id=ctx.user_id, rating=body.rating, comment=comment)
        .on_conflict_do_update(
            constraint="uq_feedback_run_id_user_id",
            set_={"rating": body.rating, "comment": comment, "created_at": func.now()},
        )
        .returning(Feedback.id)
    )
    feedback_id = (await session.execute(stmt)).scalar_one()
    await session.commit()
    await session.close()  # the learning hook may call the model: do not hold this connection
    experience_id = await _learn_from_feedback(session_factory, feedback_id, previous)
    return FeedbackOut(
        id=feedback_id, run_id=run_id, rating=body.rating, comment=comment, experience_id=experience_id
    )


# --- conversations -------------------------------------------------------------------------------


class ConversationSummary(BaseModel):
    id: uuid.UUID
    title: str | None
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    id: uuid.UUID
    role: Literal["user", "assistant"]
    content: str
    citations: list[dict[str, Any]]
    run_id: uuid.UUID | None
    run_status: str | None
    feedback: Literal["up", "down"] | None = None
    created_at: datetime


class ConversationDetail(BaseModel):
    id: uuid.UUID
    title: str | None
    created_at: datetime
    messages: list[MessageOut]


@router.get("/conversations")
async def list_conversations(ctx: CurrentUser, session: DbSession) -> list[ConversationSummary]:
    last_message = (
        select(Message.conversation_id, func.max(Message.created_at).label("updated_at"))
        .group_by(Message.conversation_id)
        .subquery()
    )
    rows = await session.execute(
        select(Conversation, last_message.c.updated_at)
        .outerjoin(last_message, last_message.c.conversation_id == Conversation.id)
        .where(Conversation.user_id == ctx.user_id)
        .order_by(func.coalesce(last_message.c.updated_at, Conversation.created_at).desc())
        .limit(100)
    )
    return [
        ConversationSummary(
            id=conversation.id,
            title=conversation.title,
            created_at=conversation.created_at,
            updated_at=updated_at or conversation.created_at,
        )
        for conversation, updated_at in rows
    ]


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: uuid.UUID, ctx: CurrentUser, session: DbSession
) -> ConversationDetail:
    conversation = await session.get(Conversation, conversation_id)
    if conversation is None or conversation.user_id != ctx.user_id:
        if conversation is not None:
            await record_refused(session, ctx, f"conversation_id={conversation_id}: read")
        raise _not_found("Không tìm thấy cuộc trò chuyện.")
    rows = await session.execute(
        select(Message, Run.status, Feedback.rating)
        .outerjoin(Run, Run.id == Message.run_id)
        .outerjoin(Feedback, (Feedback.run_id == Message.run_id) & (Feedback.user_id == ctx.user_id))
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at, Message.role.desc())
    )
    messages = [
        MessageOut(
            id=message.id,
            role="assistant" if message.role == "assistant" else "user",
            content=message.content,
            citations=list(message.citations or []),
            run_id=message.run_id,
            run_status=run_status,
            feedback=("up" if rating == "up" else "down")
            if message.role == "assistant" and rating in ("up", "down")
            else None,
            created_at=message.created_at,
        )
        for message, run_status, rating in rows
    ]
    return ConversationDetail(
        id=conversation.id, title=conversation.title, created_at=conversation.created_at, messages=messages
    )
