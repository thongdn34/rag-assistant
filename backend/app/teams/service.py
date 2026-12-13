"""Handling of verified Teams activities (SPEC §7): chat runs, approval buttons and the message extension.

Nothing here decides permissions: the sender is resolved to an app user (the configured map with demo sign-on,
the directory identity with SSO; `app/teams/identity.py`), then the same
`AgentService` (runs, approvals), MCP tools and `app.policy` rules as the web apply. Teams expects an
answer within seconds, so a chat run is followed in the background and its result is sent when ready.
"""

import asyncio
import html
import json
import re
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from microsoft_teams.api import (
    ActivityTypeAdapter,
    MessageActivity,
    MessageActivityInput,
    MessagingExtensionAttachment,
    MessagingExtensionResponse,
    MessagingExtensionResult,
    TypingActivityInput,
)
from microsoft_teams.api.activities.invoke.adaptive_card import AdaptiveCardInvokeActivity
from microsoft_teams.api.activities.invoke.message_extension import MessageExtensionQueryInvokeActivity
from microsoft_teams.api.models import Attachment
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.agent.graph import records
from app.agent.service import AgentService, conversation_title
from app.agent.tools import McpUnavailable
from app.audit import record
from app.core.errors import Conflict, NotFound
from app.core.logging import get_logger
from app.core.ratelimit import limiter
from app.core.security import create_service_token
from app.core.text import storable
from app.models import Conversation, Document, Run, RunEvent
from app.policy import UserContext, can_quote_outside, check_teams_conversation, check_tool
from app.teams import cards
from app.teams.auth import TeamsAuthError, TokenVerifier
from app.teams.connector import Connector
from app.teams.identity import SenderLookup, mapped_sender

log = get_logger(__name__)

SEARCH_COMMAND = "searchDocuments"
SEARCH_PARAMETER = "query"
SEARCH_TOOL = "docs.search"
SEARCH_RESULTS = 5
MAX_MESSAGE_CHARS = 4000
"""Same limit as `POST /chat/runs`."""
MAX_ANSWER_CHARS = 8000
MAX_BODY_BYTES = 256 * 1024
FOLLOW_TIMEOUT_S = 600.0
REFUSALS_PER_MINUTE = 5
_SEEN_ACTIVITIES = 1000
_CONVERSATIONS = uuid.uuid5(uuid.NAMESPACE_URL, "urn:mhc:teams-conversation")

SIGN_IN_AGAIN = "Vui lòng đăng nhập lại trên cổng web nội bộ rồi gửi lại yêu cầu."
UNKNOWN_USER = (
    "Tài khoản Teams của bạn chưa được cấp quyền dùng trợ lý này. Vui lòng liên hệ quản trị hệ thống."
)
TEXT_ONLY = "Trợ lý trên Teams chỉ nhận tin nhắn văn bản."
TOO_LONG = f"Tin nhắn quá dài (tối đa {MAX_MESSAGE_CHARS} ký tự)."
TOO_FAST = "Bạn thao tác quá nhanh. Vui lòng thử lại sau ít phút."
BUSY = "Yêu cầu trước vẫn đang được xử lý. Vui lòng đợi câu trả lời rồi gửi tiếp."
PENDING = "Bạn đang có một yêu cầu chờ phê duyệt. Vui lòng Duyệt hoặc Từ chối trước khi gửi yêu cầu mới."
FAILED = "Đã xảy ra lỗi khi xử lý yêu cầu. Vui lòng thử lại sau."
STILL_RUNNING = "Yêu cầu vẫn đang được xử lý. Vui lòng xem kết quả trên cổng web."
APPROVAL_NOT_FOUND = "Không tìm thấy yêu cầu này."
APPROVAL_CLOSED = "Yêu cầu này đã được xử lý hoặc không còn chờ phê duyệt."
APPROVAL_INVALID = "Thao tác không hợp lệ."
QUERY_TOO_SHORT = "Nhập ít nhất 2 ký tự để tìm tài liệu."
NO_RESULTS = "Không tìm thấy tài liệu phù hợp trong phạm vi bạn được xem."


def teams_conversation_id(user_id: uuid.UUID, chat_conversation_id: str) -> uuid.UUID:
    """The app conversation of this user in this Teams chat (stable across restarts)."""
    return uuid.uuid5(_CONVERSATIONS, f"{user_id}:{chat_conversation_id}")


@dataclass(frozen=True, slots=True)
class Sender:
    ctx: UserContext | None
    refusal: str
    """What to answer when `ctx` is None."""


@dataclass(frozen=True, slots=True)
class Reply:
    """The HTTP response to the Bot Connector (for invokes, the invoke result)."""

    status: int = 200
    body: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class Chat:
    """Where to answer: the verified `serviceUrl` and the Teams conversation."""

    service_url: str
    conversation_id: str


class BodyTooLarge(Exception):
    pass


def plain_text(answer: str) -> str:
    """The answer without Markdown markup (it is sent as plain text, so nothing in it is rendered)."""
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", answer)
    text = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", r"\1 (\2)", text)
    text = re.sub(r"(\*\*|__|`)", "", text)
    return re.sub(r"(?m)^#{1,6}\s+", "", text).strip()


def answer_text(final: Mapping[str, Any]) -> str:
    text = plain_text(str(final.get("text") or ""))
    if len(text) > MAX_ANSWER_CHARS:
        text = text[:MAX_ANSWER_CHARS] + "…\n(Xem đầy đủ trên cổng web.)"
    sources = [f"[{c['n']}] {c['title']} – trang {c['page']}" for c in records(final.get("citations"))]
    return "\n\n".join([text, "Nguồn:\n" + "\n".join(sources)] if sources else [text])


def _message_response(text: str) -> Reply:
    """Shown inside the message extension's result pane."""
    response = MessagingExtensionResponse(
        compose_extension=MessagingExtensionResult(type="message", text=text)
    )
    return Reply(body=response.model_dump(mode="json", by_alias=True, exclude_none=True))


def _card_response(card: Any) -> Reply:
    """Invoke result that replaces the clicked card."""
    return Reply(body={"statusCode": 200, "type": cards.CARD_CONTENT_TYPE, "value": cards.card_json(card)})


def _notice_response(text: str) -> Reply:
    """Invoke result that shows a message and leaves the card as it is."""
    return Reply(
        body={"statusCode": 200, "type": "application/vnd.microsoft.activity.message", "value": text}
    )


class TeamsAdapter:
    def __init__(
        self,
        *,
        verifier: TokenVerifier,
        connector: Connector,
        agent: AgentService,
        tenant_id: str,
        user_map: Mapping[str, str] | None = None,
        lookup: SenderLookup | None = None,
        rate_limit: int = 0,
    ) -> None:
        self._verifier = verifier
        self._connector = connector
        self._agent = agent
        self._tenant_id = tenant_id.lower()
        self._lookup = lookup or mapped_sender(user_map or {})
        self._rate_limit = rate_limit
        self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()

    # --- entry point -----------------------------------------------------------------------------

    async def handle(self, authorization: str | None, read_body: Callable[[], Awaitable[bytes]]) -> Reply:
        """Verify the caller, then dispatch. Nothing of the request is read before the token passes."""
        try:
            token = await self._verifier.verify_header(authorization)
            try:
                # Cleaned like a web request body: a NUL or a lone surrogate could not be stored.
                body: Any = storable(json.loads(await read_body()))
            except BodyTooLarge:
                return Reply(413)
            except (ValueError, RecursionError):
                return Reply(400)
            if not isinstance(body, dict):
                return Reply(400)
            activity_body = cast(dict[str, Any], body)
            service_url = self._verifier.check_activity(token, activity_body)
        except TeamsAuthError as exc:
            log.warning("teams_request_rejected", reason=str(exc))
            return Reply(401)

        invoke = activity_body.get("type") == "invoke"
        try:
            activity = ActivityTypeAdapter.validate_python(activity_body)
        except ValidationError:
            log.info("teams_activity_ignored", type=str(activity_body.get("type"))[:40])
            return Reply(501 if invoke else 200)
        tenants = {
            tenant.lower()
            for tenant in (
                activity.conversation.tenant_id,
                activity.channel_data.tenant.id
                if activity.channel_data and activity.channel_data.tenant
                else None,
            )
            if tenant
        }
        if tenants != {self._tenant_id}:
            log.warning("teams_request_rejected", reason="other tenant")
            return Reply(403)

        chat = Chat(service_url, activity.conversation.id)
        sender = (activity.from_.aad_object_id or "").lower()
        if isinstance(activity, MessageActivity):
            return await self._on_message(activity, chat, sender)
        if isinstance(activity, AdaptiveCardInvokeActivity):
            return await self._on_card_action(activity, chat, sender)
        if isinstance(activity, MessageExtensionQueryInvokeActivity):
            return await self._on_search(activity, sender)
        return Reply(501 if invoke else 200)

    # --- identity --------------------------------------------------------------------------------

    async def _user(self, sender: str) -> Sender:
        """The app user behind this Entra object id, or why there is none (audited; nothing else happens)."""
        async with self._agent.session_factory() as session:
            found = await self._lookup(session, sender)
            if found.ctx is not None:
                return Sender(found.ctx, "")
            # Capped, so a sender who keeps trying cannot flood the audit log.
            if limiter.hit(f"teams-refused:{sender}", REFUSALS_PER_MINUTE) is None:
                await record(
                    session,
                    source="api",
                    ctx=None,
                    event="access_denied",
                    detail=f"teams: {found.reason} for Entra object id {sender[:64] or '(none)'}",
                )
                await session.commit()
        return Sender(None, SIGN_IN_AGAIN if found.stale else UNKNOWN_USER)

    def _limited(self, ctx: UserContext) -> bool:
        """Shares the web chat's per-user budget of requests."""
        return limiter.hit(f"chat:{ctx.user_id}", self._rate_limit) is not None

    def _redelivered(self, conversation_id: str, activity_id: str) -> bool:
        key = (conversation_id, activity_id)
        if key in self._seen:
            return True
        self._seen[key] = None
        while len(self._seen) > _SEEN_ACTIVITIES:
            self._seen.popitem(last=False)
        return False

    # --- sending ---------------------------------------------------------------------------------

    async def _send_text(self, chat: Chat, text: str) -> None:
        activity = MessageActivityInput(text=text, text_format="plain")
        await self._connector.send(chat.service_url, chat.conversation_id, activity)

    async def _send_card(self, chat: Chat, card: Any) -> None:
        activity = MessageActivityInput().add_card(card)
        await self._connector.send(chat.service_url, chat.conversation_id, activity)

    def _later_text(self, chat: Chat, text: str) -> Reply:
        self._agent.schedule(self._send_text(chat, text), "teams-reply")
        return Reply()

    # --- chat ------------------------------------------------------------------------------------

    async def _on_message(self, activity: MessageActivity, chat: Chat, sender: str) -> Reply:
        decision = check_teams_conversation(activity.conversation.conversation_type)
        if not decision.allowed:
            return self._later_text(chat, decision.reason)
        who = await self._user(sender)
        if (ctx := who.ctx) is None:
            return self._later_text(chat, who.refusal)
        if self._redelivered(chat.conversation_id, activity.id):
            return Reply()
        text = re.sub(r"<at>.*?</at>", "", activity.text or "").strip()
        if not text:
            return self._later_text(chat, TEXT_ONLY)
        if len(text) > MAX_MESSAGE_CHARS:
            return self._later_text(chat, TOO_LONG)
        if self._limited(ctx):
            return self._later_text(chat, TOO_FAST)
        self._agent.schedule(self._converse(ctx, chat, text), "teams-message")
        return Reply()

    async def _conversation(self, ctx: UserContext, chat: Chat, text: str) -> uuid.UUID:
        """The app conversation of this user in this Teams chat, created on its first message."""
        conversation_id = teams_conversation_id(ctx.user_id, chat.conversation_id)
        async with self._agent.session_factory() as session:
            await session.execute(
                insert(Conversation)
                .values(id=conversation_id, user_id=ctx.user_id, title=conversation_title(f"Teams: {text}"))
                .on_conflict_do_nothing(index_elements=[Conversation.id])
            )
            await session.commit()
        return conversation_id

    async def _show_typing(self, chat: Chat) -> None:
        """Only a courtesy: a refused typing indicator must not cost the user their message."""
        try:
            await self._connector.send(chat.service_url, chat.conversation_id, TypingActivityInput())
        except Exception as exc:
            log.warning("teams_typing_failed", error=type(exc).__name__)

    async def _converse(self, ctx: UserContext, chat: Chat, text: str) -> None:
        try:
            await self._show_typing(chat)
            conversation_id = await self._conversation(ctx, chat, text)
            try:
                run_id, _ = await self._agent.start_run(ctx, text, conversation_id)
            except Conflict:
                await self._remind(ctx, chat, conversation_id)
                return
            await self._follow(run_id, 0, chat)
        except Exception:
            log.exception("teams_message_failed")
            await self._send_text(chat, FAILED)

    async def _remind(self, ctx: UserContext, chat: Chat, conversation_id: uuid.UUID) -> None:
        """A new message while a run is active: say so, and show a pending approval again."""
        async with self._agent.session_factory() as session:
            run_id = await session.scalar(
                select(Run.id)
                .where(
                    Run.conversation_id == conversation_id,
                    Run.user_id == ctx.user_id,
                    Run.status == "awaiting_approval",
                )
                .limit(1)
            )
        if run_id is None:
            await self._send_text(chat, BUSY)
            return
        pending = await self._approval_request(run_id)
        await self._send_text(chat, PENDING)
        if pending is not None:
            await self._send_approval(chat, run_id, pending)

    async def _approval_request(
        self, run_id: uuid.UUID, approval_id: str | None = None
    ) -> dict[str, Any] | None:
        """Data of the run's latest `approval.required` event (of `approval_id`, when given)."""
        stmt = select(RunEvent.data).where(RunEvent.run_id == run_id, RunEvent.type == "approval.required")
        if approval_id is not None:
            stmt = stmt.where(RunEvent.data["approval_id"].astext == approval_id)
        async with self._agent.session_factory() as session:
            return await session.scalar(stmt.order_by(RunEvent.seq.desc()).limit(1))

    async def _send_approval(self, chat: Chat, run_id: uuid.UUID, request: Mapping[str, Any]) -> None:
        card = cards.approval_card(
            str(run_id),
            str(request.get("approval_id")),
            str(request.get("summary") or request.get("tool") or ""),
            cast(dict[str, Any], request.get("args") or {}),
        )
        await self._send_card(chat, card)

    async def _follow(self, run_id: uuid.UUID, after: int, chat: Chat) -> None:
        """Wait for the run's next outcome after event `after` and send it: answer, failure or approval."""
        events = self._agent.events
        last = after
        try:
            async with asyncio.timeout(FOLLOW_TIMEOUT_S):
                while True:
                    for event in await events.events_after(run_id, last):
                        last = event.seq
                        if event.type == "approval.required":
                            await self._send_approval(chat, run_id, event.data)
                            return
                        if event.type == "message.final":
                            await self._send_text(chat, answer_text(event.data))
                            return
                        if event.type == "run.failed":
                            await self._send_text(chat, str(event.data.get("error") or FAILED))
                            return
                        if event.type == "run.completed":
                            return
                    await events.wait(run_id, last, 10.0)
        except TimeoutError:
            await self._send_text(chat, STILL_RUNNING)

    # --- approvals -------------------------------------------------------------------------------

    async def _on_card_action(self, activity: AdaptiveCardInvokeActivity, chat: Chat, sender: str) -> Reply:
        decision = check_teams_conversation(activity.conversation.conversation_type)
        if not decision.allowed:
            return _notice_response(decision.reason)
        who = await self._user(sender)
        if (ctx := who.ctx) is None:
            return _notice_response(who.refusal)
        action = activity.value.action
        data: Mapping[str, Any] = action.data or {}
        approval_id = data.get("approval_id")
        comment = data.get("comment")
        try:
            run_id = uuid.UUID(str(data.get("run_id")))
        except ValueError:
            return _notice_response(APPROVAL_INVALID)
        if (
            action.verb not in (cards.APPROVE_VERB, cards.REJECT_VERB)
            or not isinstance(approval_id, str)
            or not 1 <= len(approval_id) <= 64
            or not isinstance(comment, str | None)
            or len(comment or "") > cards.MAX_COMMENT_CHARS
        ):
            return _notice_response(APPROVAL_INVALID)
        approve = action.verb == cards.APPROVE_VERB
        async with self._agent.session_factory() as session:
            last = await session.scalar(
                select(func.coalesce(func.max(RunEvent.seq), 0)).where(RunEvent.run_id == run_id)
            )
        try:
            await self._agent.resume_run(
                ctx,
                run_id,
                approval_id=approval_id,
                approve=approve,
                comment=comment,
                channel="teams",
            )
        except NotFound:
            return _notice_response(APPROVAL_NOT_FOUND)
        except Conflict:
            return _notice_response(APPROVAL_CLOSED)
        # Only now, after the owner check, is anything about the run read back.
        request = await self._approval_request(run_id, approval_id) or {}
        self._agent.schedule(self._follow(run_id, int(last or 0), chat), "teams-approval")
        heading = "Đã duyệt, đang thực hiện" if approve else "Đã từ chối"
        texts = [str(request.get("summary") or "")]
        if comment and comment.strip():
            texts.append(f"Ghi chú: {comment.strip()}")
        return _card_response(cards.notice_card(heading, *texts))

    # --- message extension -----------------------------------------------------------------------

    async def _on_search(self, activity: MessageExtensionQueryInvokeActivity, sender: str) -> Reply:
        who = await self._user(sender)
        if (ctx := who.ctx) is None:
            return _message_response(who.refusal)
        query = next(
            (
                str(p.value or "").strip()
                for p in activity.value.parameters or []
                if p.name == SEARCH_PARAMETER
            ),
            "",
        )
        if activity.value.command_id != SEARCH_COMMAND or len(query) < 2:
            return _message_response(QUERY_TOO_SHORT)
        if self._limited(ctx):
            return _message_response(TOO_FAST)
        args = {"query": query[:1000], "k": SEARCH_RESULTS}
        permitted = check_tool(ctx, SEARCH_TOOL)
        if not permitted.allowed:
            async with self._agent.session_factory() as session:
                await record(
                    session,
                    source="api",
                    ctx=ctx,
                    event="tool_denied",
                    tool=SEARCH_TOOL,
                    args=args,
                    detail="teams message extension",
                )
                await session.commit()
            return _message_response(permitted.reason)
        # The MCP server checks the policy and the document ACL again and writes the audit row.
        try:
            result = await self._agent.deps.mcp.call(
                SEARCH_TOOL, args, create_service_token(ctx, uuid.uuid4())
            )
        except McpUnavailable:
            log.warning("teams_search_unavailable")
            return _message_response(FAILED)
        if not result.ok:
            return _message_response(result.text)
        return await self._search_results(records(result.data.get("hits")))

    async def _search_results(self, hits: list[dict[str, Any]]) -> Reply:
        pages: dict[tuple[uuid.UUID, int], dict[str, Any]] = {}
        for hit in hits:
            pages.setdefault((uuid.UUID(str(hit["document_id"])), int(hit["page_no"])), hit)
        if not pages:
            return _message_response(NO_RESULTS)
        async with self._agent.session_factory() as session:
            rows = await session.execute(
                select(Document.id, Document.acl_group, Document.project_code).where(
                    Document.id.in_({document_id for document_id, _ in pages})
                )
            )
            quotable = {
                document_id
                for document_id, acl_group, project_code in rows
                if can_quote_outside(acl_group=acl_group, project_code=project_code)
            }
        attachments: list[MessagingExtensionAttachment] = []
        for (document_id, page), hit in pages.items():
            title = str(hit.get("title") or "Tài liệu")
            snippet = str(hit.get("snippet") or "")
            card = cards.document_card(title, page, snippet if document_id in quotable else None)
            attachments.append(
                MessagingExtensionAttachment(
                    content_type=cards.CARD_CONTENT_TYPE,
                    content=cards.card_json(card),
                    # Seen only by the searcher. Teams reads some HTML here, so it is escaped.
                    preview=Attachment(
                        content_type=cards.THUMBNAIL_CONTENT_TYPE,
                        content={
                            "title": html.escape(title),
                            "text": html.escape(f"Trang {page} · {snippet}"),
                        },
                    ),
                )
            )
        response = MessagingExtensionResponse(
            compose_extension=MessagingExtensionResult(
                type="result", attachment_layout="list", attachments=attachments
            )
        )
        return Reply(body=response.model_dump(mode="json", by_alias=True, exclude_none=True))
