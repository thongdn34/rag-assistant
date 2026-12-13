"""Run execution: start runs, resume them after approvals, persist their outcome (SPEC §7, §8).

`AgentService` owns the compiled graph (thread id = run id, Postgres checkpointer) and a registry of
in-flight run tasks. A run executes in a background asyncio task:

- start: conversation (title = first message, 60 chars) + user message + `runs` row (`running`), then
  `run.started` and the graph from `guard`.
- pause: when the graph stops at an approval `interrupt()`, the runner writes the `approval` step, emits
  `step.started` + `approval.required` and sets the run to `awaiting_approval` (resumable from the
  checkpoint, also after an api restart).
- resume: `POST /chat/runs/{id}/approval` audits the decision (`approval`), emits `approval.resolved`
  and continues the graph with `Command(resume={approve, comment})` in a new task.
- end: the run row gets status, tool steps, tokens, `cost_usd`, `latency_ms` (processing time, without
  the time spent waiting for approval, measured before reflection). A completed run then awaits the
  `after_run` learning hook (reflection, bounded by `REFLECTION_TIMEOUT_S`; failures and timeouts are
  logged and never fail the run), emits `learning.proposed` when a skill draft was created, and finally
  `run.completed`. Other endings emit `run.failed`.

On api startup `recover_orphans()` fails runs left `running` by a previous process.
"""

import asyncio
import time
import uuid
from collections.abc import Coroutine
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph  # pyright: ignore[reportMissingTypeStubs]
from langgraph.types import Command
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import learning
from app.agent.events import EventBus
from app.agent.graph import AgentDeps, AgentState, build_graph
from app.audit import cost_usd, record, record_refused
from app.core.errors import Conflict, NotFound
from app.core.logging import get_logger
from app.models import Conversation, ErpRun, Message, Run
from app.policy import UserContext

log = get_logger(__name__)

TITLE_CHARS = 60
RUN_FAILED = "Đã xảy ra lỗi khi xử lý yêu cầu. Vui lòng thử lại sau."
RUN_INTERRUPTED = "Lượt chạy bị gián đoạn do máy chủ khởi động lại. Vui lòng gửi lại yêu cầu."
RUN_STOPPED_AFTER_SUBMIT = (
    "Lượt chạy bị gián đoạn sau khi đã bắt đầu gửi phiếu lên ERP. Vui lòng kiểm tra trong ERP trước khi "
    "gửi lại."
)
NOT_AWAITING = "Lượt chạy này không ở trạng thái chờ phê duyệt."
CONVERSATION_BUSY = "Cuộc trò chuyện đang có một yêu cầu chưa hoàn tất."
ACTIVE_STATUSES = ("running", "awaiting_approval")
REFLECTION_TIMEOUT_S = 20.0


def conversation_title(message: str) -> str:
    flat = " ".join(message.split())
    return flat if len(flat) <= TITLE_CHARS else flat[: TITLE_CHARS - 1].rstrip() + "…"


def _config(run_id: uuid.UUID) -> RunnableConfig:
    return {"configurable": {"thread_id": str(run_id)}}


class AgentService:
    def __init__(self, deps: AgentDeps, checkpointer: BaseCheckpointSaver[Any]) -> None:
        self.deps = deps
        self.events: EventBus = deps.events
        builder: Any = build_graph(deps)  # `StateGraph.compile` is only partially typed
        self.graph: CompiledStateGraph[AgentState, None, AgentState, AgentState] = builder.compile(
            checkpointer=checkpointer
        )
        self._runs: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._background: set[asyncio.Task[None]] = set()

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        return self.deps.session_factory

    # --- public API ------------------------------------------------------------------------------

    async def start_run(
        self, ctx: UserContext, message: str, conversation_id: uuid.UUID | None = None
    ) -> tuple[uuid.UUID, uuid.UUID]:
        """Create the conversation (if needed), user message and run; start the graph. Returns ids."""
        text = message.strip()
        async with self.session_factory() as session:
            if conversation_id is not None:
                # Locked until the commit below, so two messages arriving together cannot both find the
                # conversation free. FOR NO KEY UPDATE: rows that reference it are not blocked.
                conversation = await session.get(
                    Conversation, conversation_id, with_for_update={"key_share": True}
                )
                if conversation is None or conversation.user_id != ctx.user_id:
                    if conversation is not None:
                        await record_refused(session, ctx, f"conversation_id={conversation_id}: post")
                    raise NotFound("Không tìm thấy cuộc trò chuyện.")
                busy = await session.scalar(
                    select(Run.id)
                    .where(Run.conversation_id == conversation_id, Run.status.in_(ACTIVE_STATUSES))
                    .limit(1)
                )
                if busy is not None:
                    raise Conflict(CONVERSATION_BUSY)
            else:
                conversation = Conversation(
                    id=uuid.uuid4(), user_id=ctx.user_id, title=conversation_title(text)
                )
                session.add(conversation)
                await session.flush()
            run = Run(id=uuid.uuid4(), conversation_id=conversation.id, user_id=ctx.user_id, status="running")
            session.add(run)
            await session.flush()
            session.add(Message(conversation_id=conversation.id, role="user", content=text, run_id=run.id))
            await session.commit()
            run_id, conv_id = run.id, conversation.id
        state: dict[str, Any] = {
            "run_id": str(run_id),
            "user_id": str(ctx.user_id),
            "conversation_id": str(conv_id),
            "question": text,
            "messages": [],
        }
        self._launch(run_id, self._execute(run_id, state, started=True))
        log.info("run_started", run_id=str(run_id), user=ctx.username)
        return run_id, conv_id

    async def resume_run(
        self,
        ctx: UserContext,
        run_id: uuid.UUID,
        *,
        approval_id: str,
        approve: bool,
        comment: str | None = None,
        channel: str | None = None,
    ) -> None:
        """Record the user's decision on the pending approval and continue the run.

        `channel` names where the decision was made when it was not the web (recorded in the audit detail).
        """
        comment = (comment or "").strip() or None
        async with self.session_factory() as session:
            run = await session.get(Run, run_id)
            if run is None or run.user_id != ctx.user_id:
                if run is not None:
                    await record_refused(session, ctx, "approval: another user's run", run_id=run_id)
                raise NotFound("Không tìm thấy lượt chạy.")
            claimed = await session.execute(
                update(Run)
                .where(Run.id == run_id, Run.status == "awaiting_approval")
                .values(status="running")
                .returning(Run.id)
            )
            if claimed.scalar_one_or_none() is None:
                raise Conflict(NOT_AWAITING)
            await session.commit()

        snapshot = await self.graph.aget_state(_config(run_id))
        pending: dict[str, Any] = dict(snapshot.interrupts[0].value) if snapshot.interrupts else {}
        if not pending:
            await self._finish_failed(run_id, RUN_FAILED, "failed", 0, {})
            raise Conflict(NOT_AWAITING)
        if pending["approval_id"] != approval_id:
            # A stale card: release the claim and leave the current request waiting.
            async with self.session_factory() as session:
                await session.execute(update(Run).where(Run.id == run_id).values(status="awaiting_approval"))
                await session.commit()
                await record_refused(session, ctx, "approval: not the pending approval_id", run_id=run_id)
            raise Conflict(NOT_AWAITING)

        async with self.session_factory() as session:
            detail = f"approval_id={pending['approval_id']}; approve={'true' if approve else 'false'}"
            if comment:
                detail += f"; comment={comment[:200]}"
            if channel:
                detail += f"; channel={channel}"
            await record(
                session,
                source="api",
                ctx=ctx,
                event="approval",
                tool=pending.get("tool"),
                args=pending.get("args"),
                run_id=run_id,
                detail=detail,
            )
            step = await self.deps.steps.pending_approval(session, run_id)
            step_no: int | None = None
            if step is not None:
                step.ok = approve
                step.result_summary = (
                    "Đã duyệt" if approve else "Từ chối" + (f": {comment}" if comment else "")
                )
                step_no = step.ord
            await session.commit()
        await self.events.emit(
            run_id,
            "approval.resolved",
            {
                "step": step_no,
                "approval_id": pending["approval_id"],
                "tool": pending.get("tool"),
                "approve": approve,
                "comment": comment,
            },
        )
        log.info("run_resumed", run_id=str(run_id), approve=approve)
        resume = Command(resume={"approve": approve, "comment": comment})
        self._launch(run_id, self._execute(run_id, resume, started=False))

    async def abandon(self, run_id: uuid.UUID) -> None:
        """Stop a run that nobody will continue (a script giving up on it): cancel its task and fail it, so a
        pending approval cannot be answered later. A run that has ended is left as it is."""
        task = self._runs.get(run_id)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        async with self.session_factory() as session:
            stopped = await session.scalar(
                update(Run)
                .where(Run.id == run_id, Run.status.in_(ACTIVE_STATUSES))
                .values(status="failed")
                .returning(Run.id)
            )
            await session.commit()
        if stopped is not None:
            error = RUN_STOPPED_AFTER_SUBMIT if await self._may_have_submitted([run_id]) else RUN_INTERRUPTED
            await self.events.emit(run_id, "run.failed", {"error": error})

    async def recover_orphans(self) -> int:
        """Fail runs left `running` by a previous process (their task is gone).

        Runs awaiting approval stay resumable from their checkpoint.
        """
        async with self.session_factory() as session:
            result = await session.execute(
                update(Run).where(Run.status == "running").values(status="failed").returning(Run.id)
            )
            orphans = list(result.scalars())
            await session.commit()
        submitted = await self._may_have_submitted(orphans)
        for run_id in orphans:
            error = RUN_STOPPED_AFTER_SUBMIT if run_id in submitted else RUN_INTERRUPTED
            await self.events.emit(run_id, "run.failed", {"error": error})
        if orphans:
            log.warning("orphan_runs_failed", count=len(orphans))
        return len(orphans)

    async def _may_have_submitted(self, run_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        """The runs with an ERP submit that was not refused or blocked: asking again could repeat it."""
        async with self.session_factory() as session:
            found = await session.scalars(
                select(ErpRun.run_id).where(
                    ErpRun.run_id.in_(run_ids), ErpRun.action == "submit", ErpRun.status != "failed"
                )
            )
            return {run_id for run_id in found if run_id is not None}

    async def wait(self, run_id: uuid.UUID) -> None:
        """Wait until the run's current task (start or resume) has finished (tests, scripts)."""
        task = self._runs.get(run_id)
        if task is not None:
            await asyncio.shield(task)

    async def wait_background(self) -> None:
        while self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)

    def schedule(self, coro: Coroutine[Any, Any, None], name: str) -> None:
        """Run fire-and-forget work in the background; failures are logged."""

        async def _guarded() -> None:
            try:
                await coro
            except Exception:
                log.exception("background_task_failed", task=name)

        task = asyncio.create_task(_guarded(), name=name)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def aclose(self) -> None:
        tasks = [*self._runs.values(), *self._background]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # --- execution -------------------------------------------------------------------------------

    def _launch(self, run_id: uuid.UUID, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro, name=f"run-{run_id}")
        self._runs[run_id] = task

        def _done(finished: asyncio.Task[None]) -> None:
            if self._runs.get(run_id) is finished:
                self._runs.pop(run_id, None)

        task.add_done_callback(_done)

    async def _execute(self, run_id: uuid.UUID, graph_input: Any, *, started: bool) -> None:
        clock = time.perf_counter()
        config = _config(run_id)
        if self.deps.callbacks:
            config["callbacks"] = list(self.deps.callbacks)
            config["run_name"] = "agent-run"
        values: dict[str, Any] = {}
        try:
            if started:
                await self.events.emit(run_id, "run.started", {"run_id": str(run_id)})
            stream = self.graph.astream(graph_input, config, stream_mode="updates")  # pyright: ignore[reportUnknownMemberType]
            async for _ in stream:
                pass
            snapshot = await self.graph.aget_state(config)
            values = dict(snapshot.values)
            elapsed = int((time.perf_counter() - clock) * 1000)
            if snapshot.interrupts:
                await self._pause(run_id, dict(snapshot.interrupts[0].value), elapsed, values)
            elif values.get("error"):
                await self._finish_failed(
                    run_id, str(values["error"]), values.get("end_status", "failed"), elapsed, values
                )
            else:
                await self._finish_completed(run_id, elapsed, values)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("run_failed", run_id=str(run_id))
            elapsed = int((time.perf_counter() - clock) * 1000)
            try:
                snapshot = await self.graph.aget_state(config)
                values = dict(snapshot.values)
            except Exception:
                log.exception("run_state_unavailable", run_id=str(run_id))
            error = RUN_FAILED
            try:
                if await self._may_have_submitted([run_id]):
                    error = RUN_STOPPED_AFTER_SUBMIT
            except Exception:
                log.exception("run_submits_unknown", run_id=str(run_id))
            await self._finish_failed(run_id, error, "failed", elapsed, values)

    async def _update_run(
        self, run_id: uuid.UUID, status: str, elapsed_ms: int, values: dict[str, Any]
    ) -> Run:
        tokens_in = int(values.get("tokens_in", 0))
        tokens_out = int(values.get("tokens_out", 0))
        async with self.session_factory() as session:
            run = await session.get(Run, run_id)
            if run is None:
                raise NotFound(f"run {run_id} vanished")
            run.status = status
            run.steps = int(values.get("tool_steps", 0))
            run.tokens_in = tokens_in
            run.tokens_out = tokens_out
            run.cost_usd = cost_usd(self.deps.chat.model_id, tokens_in, tokens_out)
            run.latency_ms = (run.latency_ms or 0) + elapsed_ms
            await session.commit()
            return run

    async def _pause(
        self, run_id: uuid.UUID, pending: dict[str, Any], elapsed_ms: int, values: dict[str, Any]
    ) -> None:
        tool = str(pending.get("tool"))
        args: dict[str, Any] = dict(pending.get("args") or {})
        step = await self.deps.steps.start(run_id, "approval", tool=tool, args=args)
        await self._update_run(run_id, "awaiting_approval", elapsed_ms, values)
        await self.events.emit(run_id, "step.started", {"step": step, "kind": "approval"})
        await self.events.emit(
            run_id,
            "approval.required",
            {
                "step": step,
                "approval_id": pending.get("approval_id"),
                "tool": tool,
                "args": args,
                "summary": pending.get("summary"),
            },
        )
        log.info("run_awaiting_approval", run_id=str(run_id), tool=tool)

    async def _reflect(self, run_id: uuid.UUID) -> learning.DraftedSkill | None:
        """The `after_run` learning hook, bounded by a timeout; errors are logged, never raised."""
        try:
            return await asyncio.wait_for(
                learning.after_run(self.session_factory, run_id), timeout=REFLECTION_TIMEOUT_S
            )
        except TimeoutError:
            log.warning("reflection_timeout", run_id=str(run_id), timeout_s=REFLECTION_TIMEOUT_S)
        except Exception:
            log.exception("reflection_failed", run_id=str(run_id))
        return None

    async def _finish_completed(self, run_id: uuid.UUID, elapsed_ms: int, values: dict[str, Any]) -> None:
        run = await self._update_run(run_id, "completed", elapsed_ms, values)
        drafted = await self._reflect(run_id) if self.deps.learn else None
        if drafted is not None:
            await self.events.emit(
                run_id,
                "learning.proposed",
                {"kind": "skill", "id": str(drafted.id), "name": drafted.name, "version": drafted.version},
            )
        await self.events.emit(
            run_id,
            "run.completed",
            {
                "steps": run.steps,
                "tokens_in": run.tokens_in,
                "tokens_out": run.tokens_out,
                "cost_usd": run.cost_usd,
                "latency_ms": run.latency_ms,
            },
        )
        log.info("run_completed", run_id=str(run_id), steps=run.steps, latency_ms=run.latency_ms)

    async def _finish_failed(
        self, run_id: uuid.UUID, error: str, status: str, elapsed_ms: int, values: dict[str, Any]
    ) -> None:
        try:
            await self._update_run(run_id, status, elapsed_ms, values)
        except Exception:
            log.exception("run_update_failed", run_id=str(run_id))
        await self.events.emit(run_id, "run.failed", {"error": error})
