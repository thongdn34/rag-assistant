"""The LangGraph agent (SPEC §8): guard → load_context → agent ⇄ (approval_gate → tools) → verify → respond.

The graph's thread id is the run id; state is checkpointed (Postgres in the api), so a run paused at an
approval resumes from the checkpoint, also in a fresh process. LangGraph re-executes an interrupted node
from its start on resume, so `approval_gate` has no side effects: it only calls `interrupt()` once per
pending approval (in order) and returns the decisions. The runner (`app/agent/service.py`) emits
`approval.required` when the graph pauses and audits the decision when the user answers.

Node side effects (events, `run_steps`, audit rows, MCP calls, the assistant message) happen in nodes that
complete in one go, so each runs once per super-step.
"""

import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, NotRequired, TypedDict, cast

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langgraph.graph import END, START, StateGraph  # pyright: ignore[reportMissingTypeStubs]
from langgraph.graph.message import add_messages  # pyright: ignore[reportMissingTypeStubs]
from langgraph.types import interrupt
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import learning
from app.agent.citations import Hit, check_citations, cite_key, hit_from_dict, rewrite_citations, snippet_of
from app.agent.events import EventBus
from app.agent.persistence import StepRecorder
from app.agent.prompts import (
    EMPTY_ANSWER,
    INVALID_ARGS_MESSAGE,
    NOT_OFFICIAL_TEMPLATE,
    REJECTED_TOOL_MESSAGE,
    REPEATED_CALL_MESSAGE,
    STEP_LIMIT_NOTE,
    STEP_LIMIT_TOOL_MESSAGE,
    TOOL_UNAVAILABLE_MESSAGE,
    UNKNOWN_TOOL_MESSAGE,
    UserProfile,
    render_system_prompt,
    repair_note,
)
from app.agent.tools import McpResult, McpToolClient, McpUnavailable, canonical_from_llm
from app.api.deps import load_user_context
from app.audit import DAILY_BUDGET_BLOCKED, budget_status, daily_budget_spent, record, usage_counter
from app.audit.cost import BUDGET_TZ
from app.core.fencing import UNTRUSTED_NOTICE
from app.core.logging import get_logger
from app.core.security import args_sha256, create_service_token
from app.erp.service import UNCONFIRMED
from app.llm.chat import ChatModel, stream_turn
from app.models import Department, Message, Run
from app.policy import TOOLS, UserContext, check_tool, requires_approval

log = get_logger(__name__)

MAX_TOOL_STEPS = 10
ERP_SUBMIT_PREFIX = "erp.submit_"
HISTORY_MESSAGES = 10

BUDGET_BLOCKED = (
    "Phòng ban của bạn đã dùng hết hạn mức token AI của tháng này, nên yêu cầu chưa được xử lý. "
    "Vui lòng liên hệ quản trị hệ thống."
)
USER_NOT_FOUND = "Không tìm thấy tài khoản người dùng của lượt chạy này."
ACCOUNT_INACTIVE = "Tài khoản của bạn không còn được phép dùng trợ lý. Lượt chạy đã dừng."
BLOCKED_AFTER_UNCONFIRMED = "{actions}\n\n{reason} Trợ lý chưa soạn được câu trả lời đầy đủ."
"""When an ERP submit may or may not have been stored: nothing here may suggest that it was."""
BLOCKED_AFTER_WRITE = (
    "{actions}.\n\n{reason} Trợ lý chưa soạn được câu trả lời đầy đủ; "
    "bạn không cần gửi lại thao tác đã thực hiện."
)


class AgentState(TypedDict):
    run_id: str
    user_id: str
    conversation_id: str
    question: str
    messages: Annotated[list[AnyMessage], add_messages]
    user: NotRequired[dict[str, Any]]
    """`UserContext` (JSON) loaded by `guard`."""
    system_prompt: NotRequired[str]
    hits: NotRequired[dict[str, dict[str, Any]]]
    """Citable passages returned by docs tools in this run: `doc:<id>#p<n>` → `Hit` fields."""
    approvals: NotRequired[dict[str, dict[str, Any]]]
    """tool_call_id → `{approval_id, approve, comment}`."""
    tool_steps: NotRequired[int]
    llm_turns: NotRequired[int]
    tokens_in: NotRequired[int]
    tokens_out: NotRequired[int]
    denials: NotRequired[int]
    repaired: NotRequired[bool]
    call_ids: NotRequired[list[str]]
    """`tool_call` ids of earlier turns: a call that reuses one is refused."""
    writes: NotRequired[list[str]]
    """Summaries of the approved writes that succeeded, or may have (`UNCONFIRMED`): reported even when the
    run is then blocked."""
    skills_used: NotRequired[list[str]]
    final: NotRequired[dict[str, Any]]
    """`{message_id, text, citations}` of the persisted answer."""
    error: NotRequired[str]
    """User-facing reason the run ended early (budget block, unknown user)."""
    end_status: NotRequired[Literal["failed", "denied"]]


RetrieveContext = Callable[[AsyncSession, UserContext, str], Awaitable[learning.RetrievedContext]]


async def _default_retrieve(session: AsyncSession, ctx: UserContext, query: str) -> learning.RetrievedContext:
    # Looked up at call time so tests (and task 7) can replace `app.learning.retrieve_context`.
    return await learning.retrieve_context(session, ctx, query)


@dataclass
class AgentDeps:
    session_factory: async_sessionmaker[AsyncSession]
    chat: ChatModel
    mcp: McpToolClient
    events: EventBus
    retrieve_context: RetrieveContext = field(default=_default_retrieve)
    callbacks: list[BaseCallbackHandler] = field(default_factory=lambda: [])
    """Attached to every graph run (tracing)."""
    learn: bool = True
    """False for eval runs: the run drafts no skill and changes no success counter."""
    steps: StepRecorder = field(init=False)

    def __post_init__(self) -> None:
        self.steps = StepRecorder(self.session_factory)


def approval_id_for(run_id: uuid.UUID, tool_call_id: str) -> uuid.UUID:
    """Deterministic approval id of one tool call (stable across node re-execution and restarts)."""
    return uuid.uuid5(run_id, tool_call_id)


def approval_summary(tool: str, args: dict[str, Any]) -> str:
    """One-line Vietnamese description of a write action for the approval card."""
    if tool == "project.create_rfi":
        return f"Tạo RFI “{args.get('title', '')}” cho dự án {args.get('project_code', '')}"
    if tool == "hr.submit_leave_request":
        return f"Gửi đơn nghỉ phép từ {args.get('from_date', '')} đến {args.get('to_date', '')}"
    if tool == "project.save_acceptance_record":
        return f"Lưu biên bản nghiệm thu vào hồ sơ dự án {args.get('project_code', '')}"
    if tool == "erp.submit_timesheet":
        return (
            f"Gửi lên ERP phiếu chấm công {args.get('hours', '')} giờ ngày {args.get('work_date', '')}, "
            f"dự án {args.get('project_code', '')}"
        )
    if tool == "erp.submit_requisition":
        return (
            f"Gửi lên ERP phiếu đề nghị {args.get('quantity', '')} × {args.get('material_code', '')} "
            f"cho dự án {args.get('project_code', '')}, cần ngày {args.get('needed_by', '')}"
        )
    spec = TOOLS.get(tool)
    return spec.label_vi if spec else tool


def repeated_call_ids(message: AIMessage, earlier: list[str]) -> set[str]:
    """Ids that name more than one call, in this turn or since the run began. An approval is bound to an id,
    so such a call could run without having been shown."""
    counts = Counter(call["id"] or "" for call in message.tool_calls)
    return {call_id for call_id, times in counts.items() if times > 1 or call_id in earlier}


def records(value: Any) -> list[dict[str, Any]]:
    """The dict items of a JSON list (anything else yields an empty list)."""
    if not isinstance(value, list):
        return []
    return [cast(dict[str, Any], item) for item in cast(list[Any], value) if isinstance(item, dict)]


def tool_summary(tool: str, result: McpResult) -> str:
    """Short, PII-free summary of a tool result for the trace and `run_steps`."""
    if not result.ok:
        return result.text
    data = result.data
    if tool == "docs.search":
        hits = records(data.get("hits"))
        if not hits:
            return "Không có kết quả"
        first = hits[0]
        return f"{len(hits)} đoạn tài liệu; đầu tiên: {first.get('title')} (tr. {first.get('page_no')})"
    if tool == "docs.get_page":
        return f"{data.get('title')}, trang {data.get('page_no')}"
    if tool == "docs.compare_contract":
        # Written by code, so the user sees it whatever the answer says.
        warning = NOT_OFFICIAL_TEMPLATE if data.get("official_template") is False else ""
        findings = records(data.get("findings"))
        high = sum(1 for item in findings if item.get("severity") == "high")
        summary = f"{warning}{len(findings)} điểm khác biệt so với mẫu ({high} mức cao)"
        if lines := data.get("unchecked_lines"):
            summary += f"; {lines} dòng đầu/chân trang không được so sánh"
        if passages := data.get("uncompared_passages"):
            summary += f"; {passages} đoạn phụ lục/chữ ký không được so sánh"
        return summary
    if tool in ("hr.directory", "hr.get_salary"):
        return f"{len(data.get('employees') or [])} nhân viên"
    if tool == "hr.my_leave_balance":
        return f"Còn {data.get('remaining')} ngày phép năm {data.get('year')}"
    if tool == "hr.submit_leave_request":
        return f"Đã gửi đơn nghỉ {data.get('working_days')} ngày làm việc"
    if tool == "project.get_project":
        return f"{data.get('code')} – {data.get('name')} ({data.get('open_rfis')} RFI đang mở)"
    if tool == "project.list_rfis":
        return f"{len(data.get('rfis') or [])} RFI"
    if tool == "project.get_progress":
        return f"Thực tế {data.get('actual_avg_pct')}% / kế hoạch {data.get('planned_avg_pct')}%"
    if tool == "project.get_meeting_minutes":
        return (
            f"Biên bản ngày {data.get('meeting_date')}: {data.get('decision_count')} quyết định, "
            f"{data.get('action_count')} việc cần làm"
        )
    if tool == "project.create_rfi":
        return f"Đã tạo RFI số {data.get('number')} ({data.get('project_code')})"
    if tool == "project.save_acceptance_record":
        return "Đã lưu biên bản nghiệm thu" if data.get("created") else "Đã cập nhật biên bản nghiệm thu"
    if tool.startswith("erp.draft_"):
        return f"Đã điền nháp trên ERP, chưa gửi (chặn {data.get('blocked_requests')} yêu cầu ra ngoài)"
    if tool.startswith("erp.submit_"):
        return f"Đã ghi phiếu {data.get('reference')} vào ERP"
    if tool == "extract.acceptance_record":
        return f"Đã trích xuất biên bản ({len(data.get('warnings') or [])} cảnh báo)"
    return "OK"


def _page_body(text: str) -> str:
    body = text.removeprefix(UNTRUSTED_NOTICE).strip()
    lines = body.splitlines()
    if lines and lines[0].startswith("<untrusted_document"):
        lines = lines[1:]
    if lines and lines[-1].startswith("</untrusted_document"):
        lines = lines[:-1]
    return "\n".join(lines)


def collect_hits(tool: str, result: McpResult) -> list[Hit]:
    """Citable passages returned by a successful docs tool call."""
    if not result.ok:
        return []
    data = result.data
    if tool in ("docs.search", "docs.compare_contract"):
        return [
            Hit(
                document_id=str(item["document_id"]),
                title=str(item.get("title") or ""),
                page=int(item["page_no"]),
                snippet=str(item.get("snippet") or ""),
            )
            for item in records(data.get("hits"))
            if "document_id" in item and "page_no" in item
        ]
    if tool == "docs.get_page" and "document_id" in data and "page_no" in data:
        return [
            Hit(
                document_id=str(data["document_id"]),
                title=str(data.get("title") or ""),
                page=int(data["page_no"]),
                snippet=snippet_of(_page_body(result.text)),
            )
        ]
    return []


def last_ai(state: AgentState) -> AIMessage | None:
    for message in reversed(state["messages"]):
        if isinstance(message, AIMessage):
            return message
    return None


def _ctx(state: AgentState) -> UserContext:
    return UserContext.model_validate(state.get("user") or {})


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


AgentGraph = StateGraph[AgentState, None, AgentState, AgentState]


def build_graph(deps: AgentDeps) -> AgentGraph:
    events, steps = deps.events, deps.steps

    async def guard(state: AgentState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        async with deps.session_factory() as session:
            ctx = await load_user_context(session, uuid.UUID(state["user_id"]))
            if ctx is None:
                return {"error": USER_NOT_FOUND, "end_status": "failed"}
            if await daily_budget_spent(session):
                await record(
                    session, source="api", ctx=ctx, event="budget_block", run_id=run_id, detail="daily budget"
                )
                await session.commit()
                log.info("budget_block", run_id=str(run_id), department="*")
                return {
                    "user": ctx.model_dump(mode="json"),
                    "error": DAILY_BUDGET_BLOCKED,
                    "end_status": "denied",
                }
            budget = await budget_status(session, ctx.department_code)
            if budget.over:
                await record(
                    session,
                    source="api",
                    ctx=ctx,
                    event="budget_block",
                    run_id=run_id,
                    detail=f"department {budget.department_code}: {budget.used}/{budget.budget} tokens "
                    f"in {budget.month:%Y-%m}",
                )
                await session.commit()
                log.info("budget_block", run_id=str(run_id), department=budget.department_code)
                return {"user": ctx.model_dump(mode="json"), "error": BUDGET_BLOCKED, "end_status": "denied"}
        return {"user": ctx.model_dump(mode="json")}

    def after_guard(state: AgentState) -> str:
        return END if state.get("error") else "load_context"

    async def load_context(state: AgentState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        ctx = _ctx(state)
        async with deps.session_factory() as session:
            rows = await session.execute(
                select(Message)
                .where(
                    Message.conversation_id == uuid.UUID(state["conversation_id"]),
                    (Message.run_id.is_(None)) | (Message.run_id != run_id),
                )
                .order_by(Message.created_at.desc())
                .limit(HISTORY_MESSAGES)
            )
            history_rows = list(reversed(list(rows.scalars())))
            department = await session.scalar(
                select(Department.name).where(Department.code == ctx.department_code)
            )
            retrieved = await deps.retrieve_context(session, ctx, state["question"])
            await session.execute(
                update(Run)
                .where(Run.id == run_id)
                .values(skills_used=[skill.id for skill in retrieved.skills])
            )
            await session.commit()
        history: list[BaseMessage] = [
            HumanMessage(row.content) if row.role == "user" else AIMessage(row.content)
            for row in history_rows
        ]
        while history and not isinstance(history[0], HumanMessage):
            history.pop(0)  # the conversation sent to the model starts with a user turn
        profile = UserProfile(
            full_name=ctx.full_name,
            username=ctx.username,
            role=ctx.role,
            department=f"{department} ({ctx.department_code})" if department else ctx.department_code,
            project_codes=ctx.project_codes,
            today=datetime.now(UTC).astimezone(BUDGET_TZ).date(),
        )
        prompt = render_system_prompt(profile, retrieved.skills, retrieved.experiences)
        await events.emit(
            run_id,
            "context.loaded",
            {
                "history_messages": len(history),
                "skills": [{"id": str(s.id), "name": s.name} for s in retrieved.skills],
                "experiences": [{"id": str(e.id), "lesson": e.lesson} for e in retrieved.experiences],
            },
        )
        return {
            "system_prompt": prompt,
            "messages": [*history, HumanMessage(state["question"])],
            "skills_used": [str(skill.id) for skill in retrieved.skills],
            "tool_steps": 0,
            "llm_turns": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "denials": 0,
            "hits": {},
            "approvals": {},
            "repaired": False,
            "call_ids": [],
            "writes": [],
        }

    async def budget_spent_mid_run(state: AgentState) -> bool:
        """`guard` checked at the start; a resumed or long run may have crossed the daily budget since."""
        run_id = uuid.UUID(state["run_id"])
        async with deps.session_factory() as session:
            if not await daily_budget_spent(session):
                return False
            await record(
                session,
                source="api",
                ctx=_ctx(state),
                event="budget_block",
                run_id=run_id,
                detail="daily budget",
            )
            await session.commit()
        log.info("budget_block", run_id=str(run_id), department="*")
        return True

    count_usage = usage_counter(deps.session_factory)

    async def agent(state: AgentState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        if state.get("error"):
            return {}  # the tools node found the account no longer active: no further model call
        if await budget_spent_mid_run(state):
            return {"error": DAILY_BUDGET_BLOCKED, "end_status": "denied"}
        final_turn = state.get("tool_steps", 0) >= MAX_TOOL_STEPS
        extra: list[BaseMessage] = [HumanMessage(STEP_LIMIT_NOTE)] if final_turn else []
        catalog = await deps.mcp.catalog()
        step = await steps.start(run_id, "llm")
        await events.emit(run_id, "step.started", {"step": step, "kind": "llm"})

        async def on_text(text: str) -> None:
            await events.emit(run_id, "message.delta", {"step": step, "text": text})

        started = time.perf_counter()
        prompt: list[BaseMessage] = [
            SystemMessage(state.get("system_prompt", "")),
            *state["messages"],
            *extra,
        ]
        try:
            turn = await stream_turn(
                deps.chat.model,
                prompt,
                tools=[tool.definition() for tool in catalog],
                allow_tools=not final_turn,
                on_text=on_text,
                on_usage=count_usage,
            )
        except Exception as exc:
            await steps.finish(
                run_id, step, ok=False, summary=f"error: {type(exc).__name__}", ms=_ms(started)
            )
            raise
        calls = [call["name"] for call in turn.message.tool_calls]
        await steps.finish(
            run_id,
            step,
            ok=True,
            summary=("tool calls: " + ", ".join(calls)) if calls else f"answer ({turn.stop_reason or 'end'})",
            tokens_in=turn.tokens_in,
            tokens_out=turn.tokens_out,
            ms=_ms(started),
        )
        return {
            "messages": [*extra, turn.message],
            "llm_turns": state.get("llm_turns", 0) + 1,
            "tokens_in": state.get("tokens_in", 0) + turn.tokens_in,
            "tokens_out": state.get("tokens_out", 0) + turn.tokens_out,
        }

    def after_agent(state: AgentState) -> str:
        if state.get("error"):
            # A write that already ran must still be told to the user (and to later turns).
            return "respond" if state.get("writes") else END
        message = last_ai(state)
        if message is not None and (message.tool_calls or message.invalid_tool_calls):
            return "approval_gate"
        return "verify"

    async def refuse_inactive(state: AgentState, tool: str) -> str:
        """Audit that the run's user may no longer act; the run then ends `denied`."""
        async with deps.session_factory() as session:
            await record(
                session,
                source="api",
                ctx=_ctx(state),
                event="access_denied",
                tool=tool,
                run_id=uuid.UUID(state["run_id"]),
                detail="account is no longer active",
            )
            await session.commit()
        log.info("account_inactive", run_id=state["run_id"])
        return ACCOUNT_INACTIVE

    async def approval_gate(state: AgentState) -> dict[str, Any]:
        """Ask for one approval per permitted write call, in order.

        Side-effect free: LangGraph re-executes this node from the start on resume.
        """
        message = last_ai(state)
        if message is None:
            return {}
        run_id = uuid.UUID(state["run_id"])
        ctx = _ctx(state)
        approvals = dict(state.get("approvals", {}))
        remaining = MAX_TOOL_STEPS - state.get("tool_steps", 0)
        repeated = repeated_call_ids(message, state.get("call_ids", []))
        for index, call in enumerate(message.tool_calls):
            if index >= remaining:
                break  # beyond the step cap: the tools node refuses these calls
            call_id = call["id"] or ""
            canonical = canonical_from_llm(call["name"])
            if canonical is None or call_id in repeated or call_id in approvals:
                continue
            if not requires_approval(canonical) or not check_tool(ctx, canonical).allowed:
                continue
            approval_id = approval_id_for(run_id, call_id)
            decision: Any = interrupt(
                {
                    "approval_id": str(approval_id),
                    "tool_call_id": call_id,
                    "tool": canonical,
                    "args": dict(call["args"]),
                    "summary": approval_summary(canonical, dict(call["args"])),
                }
            )
            answer = cast(dict[str, Any], decision) if isinstance(decision, dict) else {}
            approve = bool(answer.get("approve"))
            comment = answer.get("comment")
            approvals[call_id] = {
                "approval_id": str(approval_id),
                # What the card showed: the claim of the service token is minted from these.
                "tool": canonical,
                "args_sha256": args_sha256(dict(call["args"])),
                "approve": approve,
                "comment": str(comment) if comment else None,
            }
        return {"approvals": approvals}

    async def tools(state: AgentState) -> dict[str, Any]:
        message = last_ai(state)
        if message is None:
            return {}
        run_id = uuid.UUID(state["run_id"])
        approvals = state.get("approvals", {})
        hits = dict(state.get("hits", {}))
        used = state.get("tool_steps", 0)
        denials = state.get("denials", 0)
        writes = list(state.get("writes", []))
        results: list[ToolMessage] = [
            ToolMessage(INVALID_ARGS_MESSAGE, tool_call_id=bad.get("id") or "", status="error")
            for bad in message.invalid_tool_calls
        ]
        inactive: str | None = None
        earlier = state.get("call_ids", [])
        repeated = repeated_call_ids(message, earlier)
        for call in message.tool_calls:
            call_id = call["id"] or ""
            args: dict[str, Any] = dict(call["args"])
            if used >= MAX_TOOL_STEPS:
                results.append(ToolMessage(STEP_LIMIT_TOOL_MESSAGE, tool_call_id=call_id, status="error"))
                continue
            # Read again before every call: `state["user"]` is from the start of the run, which may be days
            # ago after an approval, and the account may have been disabled or lost a role since. Only here:
            # `approval_gate` must see the same calls when LangGraph runs it again.
            async with deps.session_factory() as session:
                ctx = await load_user_context(session, uuid.UUID(state["user_id"]))
            if ctx is None:
                if inactive is None:
                    inactive = await refuse_inactive(state, canonical_from_llm(call["name"]) or call["name"])
                results.append(ToolMessage(inactive, tool_call_id=call_id, status="error"))
                continue
            used += 1
            canonical = canonical_from_llm(call["name"])
            name = canonical or call["name"]
            step = await steps.start(run_id, "tool", tool=name, args=args)
            await events.emit(run_id, "step.started", {"step": step, "kind": "tool"})
            await events.emit(run_id, "tool.call", {"step": step, "tool": name, "args": args})
            started = time.perf_counter()

            if canonical is None:
                text = UNKNOWN_TOOL_MESSAGE.format(name=call["name"])
                ms = _ms(started)
                await steps.finish(run_id, step, ok=False, summary=text, ms=ms)
                await events.emit(
                    run_id,
                    "tool.result",
                    {"step": step, "tool": name, "ok": False, "summary": text, "ms": ms},
                )
                results.append(ToolMessage(text, tool_call_id=call_id, status="error"))
                continue

            decision = check_tool(ctx, canonical)
            reason = None if decision.allowed else decision.reason
            if call_id in repeated:
                reason = REPEATED_CALL_MESSAGE
            if reason is not None:
                async with deps.session_factory() as session:
                    await record(
                        session,
                        source="api",
                        ctx=ctx,
                        event="tool_denied",
                        tool=canonical,
                        args=args,
                        run_id=run_id,
                        detail=reason,
                    )
                    await session.commit()
                denials += 1
                ms = _ms(started)
                await steps.finish(run_id, step, ok=False, summary=reason, ms=ms)
                await events.emit(
                    run_id,
                    "tool.denied",
                    {"step": step, "tool": canonical, "reason": reason, "ms": ms},
                )
                results.append(ToolMessage(reason, tool_call_id=call_id, status="error"))
                continue

            approval_claim: dict[str, Any] = {}
            if requires_approval(canonical):
                approval = approvals.get(call_id)
                if approval is None or not approval.get("approve") or approval.get("tool") != canonical:
                    comment = approval.get("comment") if approval else None
                    text = REJECTED_TOOL_MESSAGE + (f". Lý do: {comment}" if comment else "")
                    ms = _ms(started)
                    await steps.finish(run_id, step, ok=False, summary=REJECTED_TOOL_MESSAGE, ms=ms)
                    await events.emit(
                        run_id,
                        "tool.result",
                        {
                            "step": step,
                            "tool": canonical,
                            "ok": False,
                            "summary": REJECTED_TOOL_MESSAGE,
                            "ms": ms,
                        },
                    )
                    results.append(ToolMessage(text, tool_call_id=call_id, status="error"))
                    continue
                approval_claim = {
                    "approved_tool": canonical,
                    "approval_id": uuid.UUID(str(approval["approval_id"])),
                    "approved_args_sha256": str(approval["args_sha256"]),
                }

            token = create_service_token(ctx, run_id, **approval_claim)
            try:
                result = await deps.mcp.call(canonical, args, token)
            except McpUnavailable as exc:
                log.warning("mcp_unavailable", tool=canonical, run_id=str(run_id), error=str(exc))
                result = McpResult(ok=False, text=TOOL_UNAVAILABLE_MESSAGE, data={}, error_code="internal")
            if canonical.startswith(ERP_SUBMIT_PREFIX) and result.error_code == "internal":
                # The request may have reached the ERP (lost connection, unexpected error): a generic
                # "try again" here could create the entry twice.
                result = McpResult(ok=False, text=UNCONFIRMED, data={}, error_code="internal")
            summary = tool_summary(canonical, result)
            if requires_approval(canonical) and (result.ok or result.text == UNCONFIRMED):
                writes.append(summary)
            ms = _ms(started)
            await steps.finish(run_id, step, ok=result.ok, summary=summary, ms=ms)
            if result.ok:
                for hit in collect_hits(canonical, result):
                    hits.setdefault(hit.key, hit.as_dict())
                await events.emit(
                    run_id,
                    "tool.result",
                    {"step": step, "tool": canonical, "ok": True, "summary": summary, "ms": ms},
                )
            elif result.error_code in ("denied", "unauthenticated"):
                denials += 1
                await events.emit(
                    run_id, "tool.denied", {"step": step, "tool": canonical, "reason": result.text, "ms": ms}
                )
            else:
                await events.emit(
                    run_id,
                    "tool.result",
                    {"step": step, "tool": canonical, "ok": False, "summary": summary, "ms": ms},
                )
            results.append(
                ToolMessage(
                    result.text,
                    tool_call_id=call_id,
                    name=call["name"],
                    status="success" if result.ok else "error",
                    artifact=result.data,
                )
            )
        update_: dict[str, Any] = {
            "messages": results,
            "call_ids": [*earlier, *(call["id"] or "" for call in message.tool_calls)],
            "tool_steps": used,
            "hits": hits,
            "denials": denials,
            "writes": writes,
        }
        if inactive is not None:
            update_ |= {"error": inactive, "end_status": "denied"}
        return update_

    async def verify(state: AgentState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        message = last_ai(state)
        text = str(message.text) if message is not None else ""
        hits = state.get("hits", {})
        check = check_citations(text, hits)
        repair = check.needs_repair(bool(hits)) and not state.get("repaired", False)
        if repair:
            async with deps.session_factory() as session:
                # The answer exists: keep it rather than spend (or be refused) another model turn.
                repair = not await daily_budget_spent(session)
        step = await steps.start(run_id, "verify")
        await events.emit(run_id, "step.started", {"step": step, "kind": "verify"})
        if check.invalid:
            summary = f"invalid citations: {', '.join(check.invalid)}"
        elif hits and not check.valid:
            summary = "missing citations"
        else:
            summary = f"{len(check.valid)} valid citations"
        await steps.finish(
            run_id,
            step,
            ok=not check.needs_repair(bool(hits)),
            summary=summary + ("; repair" if repair else ""),
        )
        if not repair:
            return {}
        valid_tags = [f"[{key}]" for key in hits]
        note = repair_note(invalid_tags=check.invalid, valid_tags=valid_tags)
        return {"messages": [HumanMessage(note)], "repaired": True}

    def after_verify(state: AgentState) -> str:
        return "agent" if isinstance(state["messages"][-1], HumanMessage) else "respond"

    async def respond(state: AgentState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        blocked = state.get("error")
        if blocked:
            writes = state.get("writes", [])
            if UNCONFIRMED in writes:
                actions = " ".join(f"{write.rstrip('.')}." for write in writes)
                text = BLOCKED_AFTER_UNCONFIRMED.format(actions=actions, reason=blocked)
            else:
                text = BLOCKED_AFTER_WRITE.format(actions="; ".join(writes), reason=blocked)
            citations = []
        else:
            message = last_ai(state)
            raw = str(message.text).strip() if message is not None else ""
            hits = {key: hit_from_dict(value) for key, value in state.get("hits", {}).items()}
            text, citations = rewrite_citations(raw, hits)
            text = text or EMPTY_ANSWER
        async with deps.session_factory() as session:
            row = Message(
                id=uuid.uuid4(),
                conversation_id=uuid.UUID(state["conversation_id"]),
                role="assistant",
                content=text,
                citations=citations,
                run_id=run_id,
            )
            session.add(row)
            await session.commit()
            message_id = row.id
        final = {"message_id": str(message_id), "text": text, "citations": citations}
        await events.emit(run_id, "message.final", final)
        return {"final": final}

    graph: AgentGraph = StateGraph(AgentState)
    nodes = {
        "guard": guard,
        "load_context": load_context,
        "agent": agent,
        "approval_gate": approval_gate,
        "tools": tools,
        "verify": verify,
        "respond": respond,
    }
    for name, node in nodes.items():
        graph.add_node(name, node)  # pyright: ignore[reportUnknownMemberType]
    graph.add_edge(START, "guard")
    graph.add_conditional_edges("guard", after_guard, ["load_context", END])
    graph.add_edge("load_context", "agent")
    graph.add_conditional_edges("agent", after_agent, ["approval_gate", "verify", "respond", END])
    graph.add_edge("approval_gate", "tools")
    graph.add_edge("tools", "agent")
    graph.add_conditional_edges("verify", after_verify, ["agent", "respond"])
    graph.add_edge("respond", END)
    return graph


__all__ = [
    "MAX_TOOL_STEPS",
    "AgentDeps",
    "AgentState",
    "approval_id_for",
    "approval_summary",
    "build_graph",
    "cite_key",
    "collect_hits",
    "tool_summary",
]
