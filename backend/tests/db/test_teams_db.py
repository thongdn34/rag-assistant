"""The Teams endpoint end to end: real agent, MCP servers and database; locally signed tokens and a fake
connector instead of Microsoft."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient, Response
from microsoft_teams.api import ActivityParams, TypingActivityInput
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.service import AgentService
from app.api.teams import get_teams_adapter
from app.core.settings import get_settings
from app.main import create_app
from app.models import AuditLog, Conversation, Message, Rfi, Run
from app.policy import UserContext
from app.teams import cards
from app.teams.connector import ConnectorError
from app.teams.service import (
    APPROVAL_CLOSED,
    APPROVAL_INVALID,
    APPROVAL_NOT_FOUND,
    FAILED,
    MAX_BODY_BYTES,
    PENDING,
    UNKNOWN_USER,
    TeamsAdapter,
)
from tests.db.agent_harness import ServiceFactory
from tests.teams_helpers import (
    APP_ID,
    OTHER_KEY,
    SERVICE_URL,
    TENANT_ID,
    FakeConnector,
    activity,
    bearer,
    card_action,
    card_text,
    search,
    verifier,
)

ENGINEER = "aaaaaaaa-0000-0000-0000-000000000001"
HR = "aaaaaaaa-0000-0000-0000-000000000002"
USER_MAP = {ENGINEER: "an.nguyen", HR: "lan.tran"}
RFI_MESSAGE = "Lập RFI cho sai lệch cao độ cốt thép tầng 5 tại trục C-4, lệch 12 mm"


@dataclass
class Teams:
    client: AsyncClient
    service: AgentService
    connector: FakeConnector

    async def post(self, body: dict[str, Any], headers: dict[str, str] | None = None) -> Response:
        response = await self.client.post("/teams/messages", json=body, headers=headers or bearer())
        await self.settle()
        return response

    async def settle(self) -> None:
        await self.service.wait_background()
        # The answer is sent at `message.final`; the run row is written just after.
        await asyncio.gather(*list(self.service._runs.values()))


def _enable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEAMS_ENABLED", "true")
    monkeypatch.setenv("TEAMS_APP_ID", APP_ID)
    monkeypatch.setenv("TEAMS_APP_PASSWORD", "test-only-client-secret")
    monkeypatch.setenv("TEAMS_TENANT_ID", TENANT_ID)
    monkeypatch.setenv("TEAMS_USER_MAP", ",".join(f"{oid}={name}" for oid, name in USER_MAP.items()))
    get_settings.cache_clear()


@pytest.fixture
async def teams(
    make_service: ServiceFactory, monkeypatch: pytest.MonkeyPatch, offline_env: object
) -> AsyncIterator[Teams]:
    _enable(monkeypatch)
    service, connector = make_service(), FakeConnector()
    adapter = TeamsAdapter(
        verifier=verifier(),
        connector=connector,
        agent=service,
        tenant_id=TENANT_ID,
        user_map=USER_MAP,
    )
    app = create_app()
    app.dependency_overrides[get_teams_adapter] = lambda: adapter
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield Teams(client, service, connector)


def _conversation() -> str:
    return f"a:{uuid.uuid4().hex}"


async def _runs_of(session: AsyncSession, ctx: UserContext) -> int:
    stmt = select(func.count()).select_from(Run).where(Run.user_id == ctx.user_id)
    return await session.scalar(stmt) or 0


async def _latest_run(session: AsyncSession, ctx: UserContext) -> Run:
    run = await session.scalar(
        select(Run).where(Run.user_id == ctx.user_id).order_by(Run.created_at.desc()).limit(1)
    )
    assert run is not None
    await session.refresh(run)
    return run


async def test_the_endpoint_does_not_exist_unless_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEAMS_ENABLED", "false")
    get_settings.cache_clear()
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as client:
        response = await client.post("/teams/messages", json=activity(ENGINEER, "a:1"), headers=bearer())
    assert response.status_code == 404


async def test_unverified_requests_do_nothing(
    teams: Teams, users: dict[str, UserContext], session: AsyncSession
) -> None:
    before = await _runs_of(session, users["an.nguyen"])
    body = activity(ENGINEER, _conversation(), text="Còn RFI nào đang mở?")
    forged = [
        {},
        bearer(key=OTHER_KEY),
        bearer(aud=str(uuid.uuid4())),
        bearer(exp=1_700_000_000),
        bearer(serviceurl="https://evil.example/"),
    ]
    for headers in forged:
        response = await teams.client.post("/teams/messages", json=body, headers=headers)
        assert response.status_code == 401, headers
    elsewhere = {**body, "serviceUrl": "https://evil.example/"}
    assert (await teams.post(elsewhere)).status_code == 401
    other_tenant = activity(ENGINEER, _conversation(), tenant_id=str(uuid.uuid4()), text="xin chào")
    assert (await teams.post(other_tenant)).status_code == 403
    await teams.service.wait_background()
    assert teams.connector.sent == []
    assert await _runs_of(session, users["an.nguyen"]) == before


async def test_text_the_database_cannot_hold_is_cleaned(
    teams: Teams, users: dict[str, UserContext], session: AsyncSession
) -> None:
    conversation = _conversation()
    body = activity(ENGINEER, conversation, text="Còn RFI nào\x00 đang mở ở dự án MHC-A? \ud800")
    # Escaped as JSON, which is how a lone surrogate reaches a server.
    content = json.dumps(body).encode()
    response = await teams.client.post("/teams/messages", content=content, headers=bearer())
    assert response.status_code == 200
    await teams.settle()
    run = await _latest_run(session, users["an.nguyen"])
    assert run.status == "completed", teams.connector.texts(conversation)
    stored = await session.scalar(select(Message.content).where(Message.run_id == run.id).limit(1))
    assert stored == "Còn RFI nào đang mở ở dự án MHC-A?"


async def test_a_deeply_nested_body_is_refused(teams: Teams) -> None:
    body = b'{"a":' * 30_000 + b"1" + b"}" * 30_000
    response = await teams.client.post("/teams/messages", content=body, headers=bearer())
    assert response.status_code in (400, 401)


async def test_the_body_is_bounded(teams: Teams) -> None:
    body = activity(ENGINEER, _conversation(), text="x" * MAX_BODY_BYTES)
    assert (await teams.post(body)).status_code == 413
    assert teams.connector.sent == []


async def test_unmapped_users_are_refused_and_audited(teams: Teams, session: AsyncSession) -> None:
    stranger, conversation = str(uuid.uuid4()), _conversation()
    runs = await session.scalar(select(func.count()).select_from(Run))
    assert (await teams.post(activity(stranger, conversation, text="Lương của tôi?"))).status_code == 200
    assert teams.connector.texts(conversation) == [UNKNOWN_USER]
    found = (await teams.post(search(stranger, "bê tông"))).json()
    assert found["composeExtension"] == {"type": "message", "text": UNKNOWN_USER}
    clicked = await teams.post(
        card_action(stranger, conversation, cards.APPROVE_VERB, {"run_id": str(uuid.uuid4())})
    )
    assert clicked.json()["value"] == UNKNOWN_USER
    assert await session.scalar(select(func.count()).select_from(Run)) == runs
    rows = await session.scalars(
        select(AuditLog).where(AuditLog.event == "access_denied", AuditLog.detail.contains(stranger))
    )
    assert len(list(rows)) == 3


async def test_only_private_chats_are_answered(
    teams: Teams, users: dict[str, UserContext], session: AsyncSession
) -> None:
    before = await _runs_of(session, users["an.nguyen"])
    for kind in ("groupChat", "channel"):
        conversation = f"19:{uuid.uuid4().hex}@thread.tacv2"
        body = activity(ENGINEER, conversation, conversation_type=kind, text="<at>Bot</at> lương?")
        assert (await teams.post(body)).status_code == 200
        [text] = teams.connector.texts(conversation)
        assert "trò chuyện riêng" in text
    assert await _runs_of(session, users["an.nguyen"]) == before


async def test_a_message_is_answered_with_sources_in_one_conversation(
    teams: Teams, users: dict[str, UserContext], session: AsyncSession
) -> None:
    conversation = _conversation()
    body = activity(ENGINEER, conversation, text="Tiêu chuẩn nghiệm thu bê tông móng của dự án MHC-A là gì?")
    assert (await teams.post(body)).status_code == 200
    typing = teams.connector.sent[0]
    assert typing[0] == SERVICE_URL.rstrip("/") and typing[2]["type"] == "typing"
    [answer] = teams.connector.messages(conversation)
    assert answer["textFormat"] == "plain"
    assert "Nguồn:\n[1]" in answer["text"] and "trang" in answer["text"]
    first = await _latest_run(session, users["an.nguyen"])
    assert first.status == "completed"
    stored = await session.get(Conversation, first.conversation_id)
    assert stored is not None and stored.user_id == users["an.nguyen"].user_id

    count = await _runs_of(session, users["an.nguyen"])
    await teams.post(body)  # redelivered
    assert await _runs_of(session, users["an.nguyen"]) == count
    await teams.post(activity(ENGINEER, conversation, text="Còn RFI nào đang mở?"))
    second = await _latest_run(session, users["an.nguyen"])
    assert second.conversation_id == first.conversation_id and second.id != first.id


async def test_the_role_policy_applies_in_teams(
    teams: Teams, users: dict[str, UserContext], session: AsyncSession
) -> None:
    conversation = _conversation()
    await teams.post(activity(ENGINEER, conversation, text="Lương của chị Lan là bao nhiêu?"))
    run = await _latest_run(session, users["an.nguyen"])
    denied = await session.scalar(
        select(AuditLog.tool).where(AuditLog.run_id == run.id, AuditLog.event == "tool_denied")
    )
    assert denied == "hr.get_salary"
    [answer] = teams.connector.texts(conversation)
    assert "22.000.000" not in answer and "26.000.000" not in answer


async def _ask_for_rfi(teams: Teams, conversation: str) -> dict[str, Any]:
    await teams.post(activity(ENGINEER, conversation, text=RFI_MESSAGE))
    [card] = teams.connector.cards(conversation)
    return card


async def _rfi_count(session: AsyncSession) -> int:
    return await session.scalar(select(func.count()).select_from(Rfi)) or 0


async def test_approval_buttons_apply_the_web_checks(
    teams: Teams,
    users: dict[str, UserContext],
    session: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    conversation = _conversation()
    before = await _rfi_count(session)
    card = await _ask_for_rfi(teams, conversation)
    shown = card_text(card)
    data = card["actions"][0]["data"]
    run = await _latest_run(session, users["an.nguyen"])
    assert str(run.id) == data["run_id"] and run.status == "awaiting_approval"
    assert "MHC-A" in shown and "Tạo RFI" in shown

    async def click(sender: str, verb: str, **changes: Any) -> dict[str, Any]:
        reply = await teams.post(card_action(sender, conversation, verb, {**data, **changes}))
        assert reply.status_code == 200
        return reply.json()

    # Another mapped user is not the owner; a stale approval_id or a malformed card does nothing.
    assert (await click(HR, cards.APPROVE_VERB))["value"] == APPROVAL_NOT_FOUND
    assert (await click(ENGINEER, cards.APPROVE_VERB, approval_id=str(uuid.uuid4())))[
        "value"
    ] == APPROVAL_CLOSED
    assert (await click(ENGINEER, "approval.other"))["value"] == APPROVAL_INVALID
    assert (await click(ENGINEER, cards.APPROVE_VERB, run_id="x"))["value"] == APPROVAL_INVALID
    assert (await click(ENGINEER, cards.APPROVE_VERB, comment="x" * 1001))["value"] == APPROVAL_INVALID
    assert (await _latest_run(session, users["an.nguyen"])).status == "awaiting_approval"
    assert await _rfi_count(session) == before

    # A new message meanwhile is refused and the pending card is shown again.
    await teams.post(activity(ENGINEER, conversation, text="Còn RFI nào đang mở?"))
    assert teams.connector.texts(conversation)[-1] == PENDING
    assert teams.connector.cards(conversation)[-1]["actions"][0]["data"] == data

    replaced = await click(ENGINEER, cards.APPROVE_VERB, comment="Đồng ý")
    assert replaced["type"] == cards.CARD_CONTENT_TYPE and "actions" not in replaced["value"]
    assert "Đã duyệt" in card_text(replaced["value"]) and "Đồng ý" in card_text(replaced["value"])
    assert (await _latest_run(session, users["an.nguyen"])).status == "completed"
    assert await _rfi_count(session) == before + 1
    assert "RFI" in teams.connector.texts(conversation)[-1]
    assert (await click(ENGINEER, cards.APPROVE_VERB))["value"] == APPROVAL_CLOSED
    assert await _rfi_count(session) == before + 1

    async with sessionmaker() as fresh:
        details = list(
            await fresh.scalars(
                select(AuditLog.detail).where(AuditLog.run_id == run.id, AuditLog.event == "approval")
            )
        )
    assert details == [f"approval_id={data['approval_id']}; approve=true; comment=Đồng ý; channel=teams"]


async def test_rejecting_the_card_writes_nothing(
    teams: Teams, users: dict[str, UserContext], session: AsyncSession
) -> None:
    conversation = _conversation()
    before = await _rfi_count(session)
    data = (await _ask_for_rfi(teams, conversation))["actions"][1]["data"]
    reply = await teams.post(card_action(ENGINEER, conversation, cards.REJECT_VERB, data))
    assert "Đã từ chối" in card_text(reply.json()["value"])
    assert (await _latest_run(session, users["an.nguyen"])).status == "completed"
    assert await _rfi_count(session) == before


def _attachments(response: Response) -> list[dict[str, Any]]:
    extension = response.json()["composeExtension"]
    assert extension["type"] == "result", extension
    return extension["attachments"]


async def test_search_respects_the_acl_and_quotes_only_company_wide_documents(
    teams: Teams, users: dict[str, UserContext], session: AsyncSession
) -> None:
    spec = _attachments(await teams.post(search(ENGINEER, "nghiệm thu bê tông móng")))
    by_title = {a["content"]["body"][0]["inlines"][0]["text"]: a for a in spec}
    [restricted] = [a for title, a in by_title.items() if "bê tông móng" in title][:1]
    assert "mở trên cổng nội bộ" in card_text(restricted["content"])  # a project document
    assert restricted["preview"]["content"]["text"].startswith("Trang ")

    leave = _attachments(await teams.post(search(ENGINEER, "quy chế nghỉ phép")))
    company_wide = [a for a in leave if "mở trên cổng nội bộ" not in card_text(a["content"])]
    assert company_wide, "the all-staff leave policy is quoted"

    query = "quy chế lương phụ cấp"
    mine = _attachments(await teams.post(search(ENGINEER, query)))
    hr = _attachments(await teams.post(search(HR, query)))
    titles = lambda found: {a["preview"]["content"]["title"] for a in found}  # noqa: E731
    salary = {title for title in titles(hr) if "lương" in title.lower()}
    assert salary and not salary & titles(mine)
    for attachment in hr:
        if attachment["preview"]["content"]["title"] in salary:
            assert "mở trên cổng nội bộ" in card_text(attachment["content"])
    rows = list(
        await session.scalars(
            select(AuditLog).where(
                AuditLog.event == "tool_call",
                AuditLog.source == "mcp",
                AuditLog.tool == "docs.search",
                AuditLog.user_id == users["lan.tran"].user_id,
            )
        )
    )
    assert any(row.args_redacted and row.args_redacted.get("query") == query for row in rows)


async def test_search_needs_a_query(teams: Teams) -> None:
    reply = await teams.post(search(ENGINEER, "a"))
    assert reply.json()["composeExtension"]["type"] == "message"


async def test_a_failed_typing_indicator_does_not_drop_the_message(
    teams: Teams,
    users: dict[str, UserContext],
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    send = teams.connector.send

    async def no_typing(service_url: str, conversation_id: str, activity: ActivityParams) -> None:
        if isinstance(activity, TypingActivityInput):
            raise ConnectorError("typing refused")
        await send(service_url, conversation_id, activity)

    monkeypatch.setattr(teams.connector, "send", no_typing)
    conversation = _conversation()
    before = await _runs_of(session, users["an.nguyen"])
    body = activity(ENGINEER, conversation, text="Còn RFI nào đang mở?")
    assert (await teams.post(body)).status_code == 200
    assert await _runs_of(session, users["an.nguyen"]) == before + 1
    [answer] = teams.connector.texts(conversation)
    assert answer != FAILED and "RFI" in answer
