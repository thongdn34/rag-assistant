"""Shared plumbing for the MCP tool servers: authentication, policy, audit, result shapes.

Every tool body runs through `ToolRunner.run(...)`:

1. **Authenticate** from the HTTP request of this call (`ctx.request_context.request`, a Starlette
   `Request`): `Authorization: Bearer <service jwt>` → `ServiceIdentity` (`decode_service_token`), and the
   token's user must still be an active account. The request object travels with each JSON-RPC message into
   the session manager's task group, so no contextvars are involved.
2. **Policy**: `check_tool(ctx, "server.tool")`; write tools (`requires_approval`) additionally need the
   token's `approved_tool` claim to equal the tool name and its `approved_args_sha256` claim to equal
   `args_sha256` of the raw JSON arguments of this call (minted by the agent after the user approved
   exactly these arguments). `ToolServer.call_tool` keeps the raw arguments in a context variable for
   the duration of the call (the tool function only sees the validated, converted values).
3. **Run** the handler with a DB session. An approval is claimed first, in the same transaction
   (`used_approvals`), so it writes once. Per-record checks inside handlers raise `AccessDenied`;
   validation problems raise `InvalidInput` / `NotFound` / `Conflict`.
4. **Audit** (`source="mcp"`): `tool_call` (success or failed call) or `tool_denied`, redacted args,
   result hash only, `run_id`, and `approval_id=…` in `detail` for approved writes. Writes and their audit
   row commit together; on any error the handler's changes are rolled back first.

Results: success → `CallToolResult(content=[TextContent(text)], structuredContent=data)`; failure →
`isError=True`, the Vietnamese reason as the only text, and `structuredContent={"error": {"code",
"message"}}` with `code` in `unauthenticated | denied | invalid | not_found | conflict | internal`.
Tools declare no `outputSchema` (so error results need no structured payload to pass validation).

Arguments that do not match a tool's schema never reach the tool function: `ToolServer.call_tool` sends such a
call through the same steps, so it is audited and answered `invalid`.
"""

import hmac
import json
import uuid
from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.session import ServerSession
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, ContentBlock, TextContent
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request

from app.api.deps import load_user_context
from app.audit import record
from app.core.errors import AccessDenied, Conflict, DomainError, InvalidInput, NotFound
from app.core.logging import get_logger
from app.core.security import ServiceIdentity, TokenError, args_sha256, decode_service_token
from app.core.settings import get_settings
from app.models import Run, UsedApproval
from app.policy import UserContext, check_tool, get_tool

log = get_logger(__name__)

McpContext = Context[ServerSession, Any, Any]
ErrorCode = Literal["unauthenticated", "denied", "invalid", "not_found", "conflict", "internal"]

SERVER_NAMES: tuple[str, ...] = ("docs", "hr", "project", "extract", "erp")
UNAUTHENTICATED = "Không xác thực được yêu cầu tới máy chủ công cụ (thiếu hoặc sai mã truy cập)."
APPROVAL_REQUIRED = (
    "Thao tác “{label}” cần người dùng phê duyệt trước khi thực hiện. Hãy đề xuất thao tác này; "
    "hệ thống sẽ hỏi người dùng."
)
APPROVAL_ARGS_MISMATCH = (
    "Tham số của thao tác “{label}” khác với nội dung người dùng đã phê duyệt, nên thao tác bị từ chối."
)
APPROVAL_USED = "Phê duyệt cho thao tác “{label}” đã được dùng rồi, nên thao tác bị từ chối."
INVALID_ARGUMENTS = "Tham số của công cụ không hợp lệ: {fields}."
MAX_AUDITED_ITEMS = 20
MAX_AUDITED_CHARS = 500
INTERNAL_ERROR = "Đã xảy ra lỗi khi thực hiện công cụ. Vui lòng thử lại sau."
WRITE_NOTE = "Requires user approval: propose it, the system will ask the user before it runs."


def mcp_endpoint_path(server: str) -> str:
    """Path of a server's streamable-HTTP endpoint on the mcp process, e.g. `/docs/mcp`."""
    return f"/{server}/mcp"


def mcp_tool_name(canonical: str) -> str:
    """`project.create_rfi` → `create_rfi` (the tool's name on its own server)."""
    server, _, tool = canonical.partition(".")
    if not tool or server not in SERVER_NAMES:
        raise ValueError(f"not a canonical tool name: {canonical!r}")
    return tool


def canonical_tool_name(server: str, tool: str) -> str:
    """`("project", "create_rfi")` → `project.create_rfi` (policy/audit name)."""
    return f"{server}.{tool}"


def transport_security() -> TransportSecuritySettings:
    """DNS-rebinding protection that still accepts the compose service name and local hosts."""
    hosts = ["mcp", "mcp:*", "localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*", "[::1]:*"]
    configured = urlsplit(get_settings().mcp_base_url).netloc
    if configured and configured not in hosts:
        hosts.append(configured)
    origins = ["http://localhost:*", "http://127.0.0.1:*", "http://mcp:*"]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins
    )


_RAW_ARGUMENTS: ContextVar[dict[str, Any] | None] = ContextVar("mcp_raw_arguments", default=None)


class ToolServer(FastMCP[Any]):
    """FastMCP that exposes the raw JSON arguments of the current tool call to `ToolRunner`, and audits
    calls whose arguments fail validation.

    The tool function runs inside `call_tool` (same task), so the context variable is visible to it and
    reset afterwards. Used to check that an approved write runs with exactly the approved arguments.
    """

    def __init__(self, name: str, runner: "ToolRunner", **settings: Any) -> None:
        super().__init__(name, **settings)
        self._runner = runner

    async def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> Sequence[ContentBlock] | dict[str, Any]:
        token = _RAW_ARGUMENTS.set(dict(arguments))
        try:
            return await super().call_tool(name, arguments)
        except ToolError as exc:
            cause, tool = exc.__cause__, canonical_tool_name(self.name, name)
            if not isinstance(cause, ValidationError) or get_tool(tool) is None:
                raise
            refused = await self._refuse_arguments(tool, arguments, cause)
            # A `CallToolResult` is passed through by the server, as the ones the tools return are.
            return cast("dict[str, Any]", refused)
        finally:
            _RAW_ARGUMENTS.reset(token)

    async def _refuse_arguments(
        self, tool: str, arguments: dict[str, Any], error: ValidationError
    ) -> CallToolResult:
        fields = ", ".join(sorted({str(item["loc"][0]) for item in error.errors() if item["loc"]}))

        async def refuse(call: ToolCall) -> ToolOutput:
            raise InvalidInput(INVALID_ARGUMENTS.format(fields=fields))

        # Through `run`, so it is authenticated, checked against the policy and audited like any call.
        return await self._runner.run(self.get_context(), tool, _clip(arguments), refuse)


def _clip(value: Any, depth: int = 0) -> Any:
    """What the audit row keeps of arguments no schema has bounded."""
    if isinstance(value, str):
        return value[:MAX_AUDITED_CHARS]
    if depth >= 3 and isinstance(value, dict | list):
        return "…"
    if isinstance(value, dict):
        items = list(cast("dict[str, Any]", value).items())[:MAX_AUDITED_ITEMS]
        return {key[:MAX_AUDITED_CHARS]: _clip(item, depth + 1) for key, item in items}
    if isinstance(value, list):
        return [_clip(item, depth + 1) for item in cast("list[Any]", value)[:MAX_AUDITED_ITEMS]]
    return value


def raw_arguments() -> dict[str, Any] | None:
    """Raw JSON arguments of the tool call being executed (None outside `ToolServer.call_tool`)."""
    return _RAW_ARGUMENTS.get()


def approval_matches(identity: ServiceIdentity, arguments: dict[str, Any] | None) -> bool:
    """True when the token's `approved_args_sha256` equals the digest of the received arguments."""
    if identity.approved_args_sha256 is None or arguments is None:
        return False
    try:
        digest = args_sha256(arguments)
    except TypeError:
        return False
    return hmac.compare_digest(digest, identity.approved_args_sha256)


def new_server(name: str, instructions: str, runner: "ToolRunner") -> FastMCP:
    return ToolServer(
        name,
        runner,
        instructions=instructions,
        stateless_http=True,
        json_response=True,
        transport_security=transport_security(),
    )


# --- results -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolOutput:
    text: str
    """What the model reads (`content[0].text`)."""
    data: dict[str, Any]
    """`structuredContent` (citations, UI); also the value hashed into the audit row."""
    audit_detail: str | None = None
    """Extra, PII-free text for the audit row."""


def _json_default(value: object) -> str:
    if isinstance(value, datetime | date):
        return value.isoformat()
    return str(value)


def to_json(value: Any) -> str:
    """Compact UTF-8 JSON; dates/datetimes as ISO 8601, UUIDs and other objects as strings."""
    return json.dumps(value, ensure_ascii=False, default=_json_default)


def json_output(data: dict[str, Any]) -> ToolOutput:
    """Plain data tools: the text is the compact JSON of `data`."""
    jsonable: dict[str, Any] = json.loads(to_json(data))
    return ToolOutput(text=to_json(jsonable), data=jsonable)


def error_result(code: ErrorCode, message: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=message)],
        structuredContent={"error": {"code": code, "message": message}},
        isError=True,
    )


def _ok_result(output: ToolOutput) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=output.text)], structuredContent=output.data, isError=False
    )


_ERROR_CODES: dict[type[DomainError], ErrorCode] = {
    InvalidInput: "invalid",
    NotFound: "not_found",
    Conflict: "conflict",
}


# --- authentication ------------------------------------------------------------------------------


def bearer_token(mcp_ctx: McpContext) -> str | None:
    """The bearer token of the HTTP request that carried this tool call, if any."""
    try:
        request = mcp_ctx.request_context.request
    except ValueError:
        return None
    if not isinstance(request, Request):
        return None
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    token = token.strip()
    return token if scheme.lower() == "bearer" and token else None


def authenticate(mcp_ctx: McpContext) -> ServiceIdentity | None:
    token = bearer_token(mcp_ctx)
    if token is None:
        return None
    try:
        return decode_service_token(token)
    except TokenError:
        return None


# --- runner --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolCall:
    identity: ServiceIdentity
    session: AsyncSession

    @property
    def ctx(self) -> UserContext:
        return self.identity.ctx

    @property
    def run_id(self) -> uuid.UUID:
        return self.identity.run_id

    async def existing_run_id(self) -> uuid.UUID | None:
        """`run_id` if that run exists (for `created_by_run` FKs); probes and tests use ad-hoc run ids."""
        found = await self.session.execute(select(Run.id).where(Run.id == self.identity.run_id))
        return found.scalar_one_or_none()


Handler = Callable[[ToolCall], Awaitable[ToolOutput]]


class ToolRunner:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def run(
        self, mcp_ctx: McpContext, tool: str, args: dict[str, Any], handler: Handler
    ) -> CallToolResult:
        spec = get_tool(tool)
        if spec is None:  # programming error: every registered tool is in the policy registry
            raise ValueError(f"unknown tool {tool!r}")
        identity = authenticate(mcp_ctx)
        async with self._session_factory() as session:
            if identity is None:
                await self._audit(session, None, "tool_denied", tool, args, detail="unauthenticated")
                return error_result("unauthenticated", UNAUTHENTICATED)

            # A token lives 60 s; an account disabled within them may not act either.
            if await load_user_context(session, identity.ctx.user_id) is None:
                await self._audit(session, identity, "tool_denied", tool, args, detail="account not active")
                return error_result("unauthenticated", UNAUTHENTICATED)

            decision = check_tool(identity.ctx, tool)
            if not decision.allowed:
                await self._audit(session, identity, "tool_denied", tool, args, detail=decision.reason)
                return error_result("denied", decision.reason)
            if spec.requires_approval and identity.approved_tool != tool:
                reason = APPROVAL_REQUIRED.format(label=spec.label_vi)
                detail = "approval required" + (
                    f" (token approves {identity.approved_tool})" if identity.approved_tool else ""
                )
                await self._audit(session, identity, "tool_denied", tool, args, detail=detail)
                return error_result("denied", reason)
            if spec.requires_approval and not approval_matches(identity, raw_arguments()):
                reason = APPROVAL_ARGS_MISMATCH.format(label=spec.label_vi)
                detail = f"approval_id={identity.approval_id}; arguments differ from the approved ones"
                await self._audit(session, identity, "tool_denied", tool, args, detail=detail)
                return error_result("denied", reason)

            approval = f"approval_id={identity.approval_id}" if spec.requires_approval else None
            if spec.requires_approval and not await self._claim(session, identity.approval_id, tool):
                reason = APPROVAL_USED.format(label=spec.label_vi)
                detail = f"{approval}; approval already used"
                await self._audit(session, identity, "tool_denied", tool, args, detail=detail)
                return error_result("denied", reason)
            try:
                output = await handler(ToolCall(identity=identity, session=session))
            except AccessDenied as exc:
                await session.rollback()
                await self._audit(session, identity, "tool_denied", tool, args, detail=exc.message)
                return error_result("denied", exc.message)
            except DomainError as exc:
                await session.rollback()
                code = _ERROR_CODES.get(type(exc), "invalid")
                await self._audit(
                    session,
                    identity,
                    "tool_call",
                    tool,
                    args,
                    detail=_join(approval, exc.audit_detail, f"error: {exc.message}"),
                )
                return error_result(code, exc.message)
            except Exception as exc:
                await session.rollback()
                log.exception("mcp_tool_failed", tool=tool, run_id=str(identity.run_id))
                await self._audit(
                    session,
                    identity,
                    "tool_call",
                    tool,
                    args,
                    detail=_join(approval, f"error: internal ({type(exc).__name__})"),
                )
                return error_result("internal", INTERNAL_ERROR)

            await record(
                session,
                source="mcp",
                ctx=identity.ctx,
                event="tool_call",
                tool=tool,
                args=args,
                result=output.data,
                run_id=identity.run_id,
                detail=_join(approval, output.audit_detail),
            )
            await session.commit()
            log.info("mcp_tool_call", tool=tool, run_id=str(identity.run_id), user=identity.ctx.username)
            return _ok_result(output)

    async def _claim(self, session: AsyncSession, approval_id: uuid.UUID | None, tool: str) -> bool:
        """Take the approval for this write, in its transaction: a rollback frees it, a second use waits for
        the first and is refused once that commits."""
        statement = (
            insert(UsedApproval)
            .values(approval_id=approval_id, tool=tool)
            .on_conflict_do_nothing()
            .returning(UsedApproval.approval_id)
        )
        return (await session.execute(statement)).scalar_one_or_none() is not None

    async def _audit(
        self,
        session: AsyncSession,
        identity: ServiceIdentity | None,
        event: Literal["tool_call", "tool_denied"],
        tool: str,
        args: dict[str, Any],
        *,
        detail: str | None,
    ) -> None:
        await record(
            session,
            source="mcp",
            ctx=identity.ctx if identity else None,
            event=event,
            tool=tool,
            args=args,
            run_id=identity.run_id if identity else None,
            detail=detail,
        )
        await session.commit()
        log.info(
            "mcp_" + event,
            tool=tool,
            detail=detail,
            run_id=str(identity.run_id) if identity else None,
            user=identity.ctx.username if identity else None,
        )


def _join(*parts: str | None) -> str | None:
    joined = "; ".join(part for part in parts if part)
    return joined or None
