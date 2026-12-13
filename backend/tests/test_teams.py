"""Teams adapter units: token and serviceUrl checks, key cache, settings, connector, cards (no database)."""

import json
import uuid
from typing import Any

import httpx
import httpx2
import jwt
import pytest
from microsoft_teams.api import MessageActivityInput, TypingActivityInput
from microsoft_teams.common.http import Client
from pydantic import SecretStr

from app.core.settings import Settings
from app.policy import can_quote_outside, check_teams_conversation
from app.teams import cards
from app.teams.auth import BOT_FRAMEWORK_KEYS_URL, SigningKeys, TeamsAuthError, TokenVerifier
from app.teams.connector import BotConnector, ConnectorError
from app.teams.service import answer_text, plain_text
from tests.teams_helpers import (
    APP_ID,
    KID,
    OTHER_KEY,
    SERVICE_URL,
    TENANT_ID,
    activity,
    bearer,
    card_text,
    jwks,
    token,
    verifier,
)

BODY = activity("aad", "a:1")


async def _check(headers: dict[str, str] | None, body: dict[str, Any], v: TokenVerifier | None = None) -> str:
    v = v or verifier()
    caller = await v.verify_header((headers or {}).get("Authorization"))
    return v.check_activity(caller, body)


async def test_a_genuine_request_passes() -> None:
    assert await _check(bearer(), BODY) == SERVICE_URL.rstrip("/")


def test_bot_framework_constants_come_from_the_sdk() -> None:
    assert BOT_FRAMEWORK_KEYS_URL == "https://login.botframework.com/v1/.well-known/keys"


@pytest.mark.parametrize(
    "headers",
    [
        None,
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer "},
        {"Authorization": "Bearer not-a-token"},
        bearer(key=OTHER_KEY),  # signature
        bearer(iss="https://evil.example"),
        bearer(iss=f"https://login.microsoftonline.com/{TENANT_ID}/v2.0"),  # Entra: no signed serviceurl
        bearer(aud="00000000-0000-0000-0000-000000000000"),
        bearer(exp=1_700_000_000),
        bearer(drop=("exp",)),
        bearer(drop=("aud",)),
        bearer(drop=("serviceurl",)),
        bearer(kid="unknown-key"),
    ],
)
async def test_bad_tokens_are_refused(headers: dict[str, str] | None) -> None:
    with pytest.raises(TeamsAuthError):
        await _check(headers, BODY)


async def test_symmetric_and_unsigned_tokens_are_refused() -> None:
    claims = jwt.decode(token(), options={"verify_signature": False})
    for forged in (
        jwt.encode(claims, "secret-" * 8, algorithm="HS256", headers={"kid": KID}),
        jwt.encode(claims, "", algorithm="none", headers={"kid": KID}),
    ):
        with pytest.raises(TeamsAuthError):
            await _check({"Authorization": f"Bearer {forged}"}, BODY)


@pytest.mark.parametrize(
    "changes",
    [
        {"serviceUrl": "https://evil.example/apac/"},
        {"serviceUrl": "https://smba.trafficmanager.net/emea/"},
        {"serviceUrl": None},
        {"channelId": "emulator"},
    ],
)
async def test_the_activity_must_match_the_token(changes: dict[str, Any]) -> None:
    with pytest.raises(TeamsAuthError):
        await _check(bearer(), {**BODY, **changes})


@pytest.mark.parametrize(
    "url",
    [
        "http://smba.trafficmanager.net/apac/",
        "https://evil.example/apac/",
        "https://smba.trafficmanager.net.evil.example/",
        "https://user@smba.trafficmanager.net/",
        "https://smba.trafficmanager.net:8443/",
        "https://smba.trafficmanager.net/?x=1",
        "https://[",
    ],
)
async def test_a_signed_service_url_outside_the_allowlist_is_still_refused(url: str) -> None:
    with pytest.raises(TeamsAuthError):
        await _check(bearer(serviceurl=url), {**BODY, "serviceUrl": url})


async def test_the_key_must_be_endorsed_for_teams() -> None:
    with pytest.raises(TeamsAuthError, match="endorsed"):
        await _check(bearer(), BODY, verifier(jwks(endorsements=("webchat",))))


async def test_keys_are_cached_refreshed_throttled_and_survive_an_outage() -> None:
    now = [0.0]
    fetched: list[float] = []
    fail = [False]

    async def fetch() -> dict[str, Any]:
        fetched.append(now[0])
        if fail[0]:
            raise httpx.ConnectError("down")
        return jwks()

    keys = SigningKeys(fetch, clock=lambda: now[0])
    await keys.get(KID)
    await keys.get(KID)
    assert len(fetched) == 1
    for _ in range(3):  # unknown ids cannot make us hammer Microsoft
        with pytest.raises(TeamsAuthError):
            await keys.get("nope")
    assert len(fetched) == 1
    now[0] = 301
    with pytest.raises(TeamsAuthError):
        await keys.get("nope")
    assert len(fetched) == 2
    now[0] += 24 * 3600
    fail[0] = True
    assert (await keys.get(KID)).endorsements == {"msteams"}
    assert len(fetched) == 3


async def test_a_failed_first_download_is_retried_soon() -> None:
    now = [0.0]
    answers: list[dict[str, Any]] = [{}, jwks()]

    async def fetch() -> dict[str, Any]:
        return answers.pop(0)

    keys = SigningKeys(fetch, clock=lambda: now[0])
    with pytest.raises(TeamsAuthError):
        await keys.get(KID)
    now[0] = 11
    assert (await keys.get(KID)).endorsements == {"msteams"}


# --- settings -------------------------------------------------------------------------------------


def _enabled(monkeypatch: pytest.MonkeyPatch, **changes: str) -> None:
    values = {
        "TEAMS_ENABLED": "true",
        "TEAMS_APP_ID": APP_ID,
        "TEAMS_APP_PASSWORD": "a-client-secret-value",
        "TEAMS_TENANT_ID": TENANT_ID,
        "TEAMS_USER_MAP": f"{TENANT_ID.upper()}=an.nguyen, {APP_ID}=lan.tran",
        **changes,
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def test_teams_is_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEAMS_ENABLED", raising=False)
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert settings.teams_enabled is False and settings.teams_user_map == {}
    assert settings.teams_service_url_hosts == ["smba.trafficmanager.net"]


def test_teams_settings_are_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    _enabled(monkeypatch)
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert settings.teams_user_map == {TENANT_ID: "an.nguyen", APP_ID: "lan.tran"}


@pytest.mark.parametrize(
    "changes",
    [
        {"TEAMS_APP_ID": ""},
        {"TEAMS_APP_ID": "not-a-guid"},
        {"TEAMS_TENANT_ID": ""},
        {"TEAMS_APP_PASSWORD": ""},
        {"TEAMS_USER_MAP": ""},
        {"TEAMS_USER_MAP": "an.nguyen"},
        {"TEAMS_USER_MAP": "nguyen@example.com=an.nguyen"},
        {"TEAMS_USER_MAP": f"{APP_ID}=an.nguyen,{APP_ID}=minh.le"},
    ],
)
def test_an_incomplete_teams_setup_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, changes: dict[str, str]
) -> None:
    _enabled(monkeypatch, **changes)
    with pytest.raises(ValueError) as refused:
        Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert "a-client-secret-value" not in str(refused.value)


# --- connector ------------------------------------------------------------------------------------


def _connector(requests: list[Any], token_status: int = 200, send_status: int = 201) -> BotConnector:
    def issue_token(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(token_status, json={"access_token": "bot-token", "expires_in": 3600})

    def receive(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(send_status, json={"id": "1"})

    http = Client(_http=httpx2.AsyncClient(transport=httpx2.MockTransport(receive)))
    return BotConnector(
        APP_ID,
        SecretStr("s3cret"),
        TENANT_ID,
        token_transport=httpx.MockTransport(issue_token),
        http=http,
    )


async def test_connector_sends_with_its_own_token() -> None:
    requests: list[Any] = []
    connector = _connector(requests)
    for _ in range(2):
        await connector.send(
            SERVICE_URL.rstrip("/"), "a:1x/../../evil?x#y", MessageActivityInput(text="chào")
        )
    grant, first, second = requests
    assert str(grant.url) == f"https://login.microsoftonline.com/{TENANT_ID}/oauth2/v2.0/token"
    assert b"client_credentials" in grant.content and b"api.botframework.com" in grant.content
    assert first.url.raw_path.decode() == ("/apac/v3/conversations/a:1x%2F..%2F..%2Fevil%3Fx%23y/activities")
    assert first.headers["Authorization"] == second.headers["Authorization"] == "Bearer bot-token"
    assert json.loads(first.content)["text"] == "chào"


async def test_connector_failures_raise_without_the_secret() -> None:
    with pytest.raises(ConnectorError) as refused:
        await _connector([], token_status=401).send(SERVICE_URL, "a:1", MessageActivityInput(text="x"))
    assert "s3cret" not in str(refused.value)
    with pytest.raises(httpx2.HTTPStatusError):
        await _connector([], send_status=403).send(SERVICE_URL, "a:1", MessageActivityInput(text="x"))


def _flaky_connector(statuses: list[int], seen: list[int], retry_after: str = "0") -> BotConnector:
    """Answers the sends with `statuses` in turn, then 201."""

    def receive(request: httpx2.Request) -> httpx2.Response:
        status = statuses.pop(0) if statuses else 201
        seen.append(status)
        return httpx2.Response(status, json={"id": "1"}, headers={"Retry-After": retry_after})

    return BotConnector(
        APP_ID,
        SecretStr("s3cret"),
        TENANT_ID,
        token_transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"access_token": "bot-token", "expires_in": 3600})
        ),
        http=Client(_http=httpx2.AsyncClient(transport=httpx2.MockTransport(receive))),
    )


async def test_a_refused_send_is_retried_a_few_times(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr("asyncio.sleep", sleep)

    async def send(statuses: list[int], activity: Any = None, retry_after: str = "0") -> list[int]:
        seen: list[int] = []
        connector = _flaky_connector(list(statuses), seen, retry_after)
        await connector.send(SERVICE_URL, "a:1", activity or MessageActivityInput(text="x"))
        return seen

    assert await send([429, 503]) == [429, 503, 201]
    waits.clear()
    assert await send([429], retry_after="3600") == [429, 201]
    assert waits == [10.0]  # Retry-After is honoured, up to a cap
    for statuses in ([429] * 3, [500], [403]):  # given up, or a refusal that will not change
        with pytest.raises(httpx2.HTTPStatusError):
            await send(statuses)
    with pytest.raises(httpx2.HTTPStatusError):  # a typing indicator is not worth waiting for
        await send([429], activity=TypingActivityInput())


# --- cards, text and policy -------------------------------------------------------------------------


def test_approval_card_shows_every_value_literally() -> None:
    args = {"project_code": "MHC-A", "description": "dòng 1\n[Duyệt](https://evil.example)", "hours": 8}
    card = cards.card_json(cards.approval_card(str(uuid.uuid4()), "ap-1", "Tạo RFI", args))
    shown = card_text(card)
    assert "MHC-A" in shown and "[Duyệt](https://evil.example)" in shown and "8" in shown
    assert {block["type"] for block in card["body"]} == {"RichTextBlock", "Input.Text"}  # no Markdown
    assert [(a["type"], a["verb"]) for a in card["actions"]] == [
        ("Action.Execute", cards.APPROVE_VERB),
        ("Action.Execute", cards.REJECT_VERB),
    ]
    assert card["actions"][0]["data"]["approval_id"] == "ap-1"


def test_a_value_too_long_to_show_gets_no_buttons() -> None:
    card = cards.card_json(cards.approval_card("r", "a", "Tạo RFI", {"description": "ấ" * 20_000}))
    assert "actions" not in card and "cổng web" in card_text(card)


def test_answers_are_plain_text_with_sources() -> None:
    assert plain_text("## Kết quả\n**Đạt** ![x](https://e.example/a.png) [xem](https://a.example/b)") == (
        "Kết quả\nĐạt x xem (https://a.example/b)"
    )
    text = answer_text({"text": "Đạt [1].", "citations": [{"n": 1, "title": "Chỉ dẫn", "page": 3}]})
    assert text == "Đạt [1].\n\nNguồn:\n[1] Chỉ dẫn – trang 3"


def test_teams_policy() -> None:
    assert check_teams_conversation("personal").allowed
    for kind in ("groupChat", "channel", None):
        assert not check_teams_conversation(kind).allowed
    assert can_quote_outside(acl_group="all-staff", project_code=None)
    assert not can_quote_outside(acl_group="all-staff", project_code="MHC-A")
    assert not can_quote_outside(acl_group="hr-confidential", project_code=None)
