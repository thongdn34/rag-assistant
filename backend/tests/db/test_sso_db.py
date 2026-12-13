"""SSO end to end against the mock identity provider: sign-in, sessions, CSRF, revocation in the agent,
the MCP servers and Teams, and the guards that keep SSO data away from demo sign-on.

The module has its own database (SSO users must not leak into the other modules' counts and resets).
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import jwt
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import delete, func, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette

from app.agent.service import AgentService
from app.api.chat import get_agent_service
from app.api.deps import current_user, get_db, get_session_factory, load_user_context
from app.api.sso import get_oidc
from app.api.teams import get_teams_adapter
from app.api.teams import router as teams_router
from app.auth.accounts import has_sso_users
from app.auth.oidc import OidcClient
from app.core.ratelimit import limiter
from app.core.security import FLOW_AUDIENCE, create_service_token, create_user_token
from app.core.settings import get_settings
from app.main import check_database_fits_sign_on, create_app
from app.models import AuditLog, AuthSession, Conversation, Document, Employee, Message, Rfi, Run, User
from app.policy import UserContext
from app.teams.identity import directory_sender
from app.teams.service import SIGN_IN_AGAIN, UNKNOWN_USER, TeamsAdapter
from devtools.mock_idp import CLIENT_ID, CLIENT_SECRET, MockIdp
from scripts import manage_users
from scripts.reset_demo import NotADemoDatabase, reset_demo
from scripts.seed import seed_all
from tests.db.agent_harness import ServiceFactory
from tests.db.conftest import BACKEND_DIR, DEFAULT_TEST_URL, TEST_JWT_SECRET, throwaway_database
from tests.mcp_client import call_tool
from tests.teams_helpers import APP_ID, FakeConnector, activity, bearer, verifier

PORTAL = "https://portal.test"
CALLBACK = f"{PORTAL}/api/auth/oidc/callback"
ISSUER = "http://localhost:8600"
MAP_FILE = BACKEND_DIR.parent / "deploy" / "directory-map.example.yml"
SESSION_COOKIE = "__Host-mhc_session"
FLOW_COOKIE = "__Host-mhc_login"
RFI_MESSAGE = "Lập RFI cho sai lệch cao độ cốt thép tầng 5 tại trục C-4, lệch 12 mm"
ORIGIN = {"Origin": PORTAL}


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    base = make_url(os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_URL))
    url = base.set(database=f"{base.database}_sso").render_as_string(hide_password=False)
    with throwaway_database(url) as ready:
        yield ready


def _sso_env(monkeypatch: pytest.MonkeyPatch, **extra: str) -> None:
    idp_tenant = "11111111-1111-4111-8111-111111111111"
    values = {
        "APP_ENV": "dev",
        "AUTH_MODE": "oidc",
        "JWT_SECRET": TEST_JWT_SECRET,
        "OIDC_TENANT_ID": idp_tenant,
        "OIDC_CLIENT_ID": CLIENT_ID,
        "OIDC_CLIENT_SECRET": CLIENT_SECRET,
        "OIDC_ISSUER": ISSUER,
        "OIDC_REDIRECT_URI": CALLBACK,
        "OIDC_EMPLOYEE_CLAIM": "employee_code",
        "WEB_BASE_URL": PORTAL,
        "CORS_ORIGINS": PORTAL,
        "DIRECTORY_MAP_FILE": str(MAP_FILE),
        **extra,
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
async def sso_env(
    monkeypatch: pytest.MonkeyPatch, offline_env: Path, sessionmaker: async_sessionmaker[AsyncSession]
) -> AsyncIterator[None]:
    """SSO settings before anything is seeded; SSO users and switches are undone after each test."""
    _sso_env(monkeypatch)
    yield
    async with sessionmaker() as session:
        await session.execute(delete(User).where(User.external_id.is_not(None)))
        await session.execute(update(User).values(disabled_at=None))
        await session.commit()


@pytest.fixture
def idp() -> MockIdp:
    return MockIdp(redirect_uris=(CALLBACK,), post_logout_uris=(f"{PORTAL}/login",), issuer=ISSUER)


@dataclass
class Sso:
    app: FastAPI
    idp: MockIdp
    oidc: OidcClient
    provider: AsyncClient
    """The browser's side of the identity provider."""
    sessionmaker: async_sessionmaker[AsyncSession]

    def browser(self) -> AsyncClient:
        return AsyncClient(transport=ASGITransport(app=self.app), base_url=PORTAL)

    async def authorize(self, client: AsyncClient, user: str) -> str:
        """Start a sign-in and pick `user` at the provider. Returns the callback path with its query."""
        started = await client.get("/auth/oidc/login")
        assert started.status_code == 302, started.text
        response = await self.provider.get(f"{started.headers['location']}&user={user}")
        assert response.status_code == 302, response.text
        parts = urlsplit(response.headers["location"])
        assert f"{parts.scheme}://{parts.netloc}" == PORTAL and parts.path == "/api/auth/oidc/callback"
        return f"{parts.path.removeprefix('/api')}?{parts.query}"

    async def sign_in(self, client: AsyncClient, user: str) -> Response:
        return await client.get(await self.authorize(client, user))

    @asynccontextmanager
    async def signed_in(self, user: str) -> AsyncIterator[AsyncClient]:
        async with self.browser() as client:
            response = await self.sign_in(client, user)
            assert response.headers["location"] == f"{PORTAL}/chat", response.headers["location"]
            yield client

    async def context(self, username: str) -> UserContext:
        async with self.sessionmaker() as session:
            user_id = await session.scalar(select(User.id).where(User.username == username))
            assert user_id is not None
            ctx = await load_user_context(session, user_id)
            assert ctx is not None
            return ctx


def _app(sessionmaker: async_sessionmaker[AsyncSession]) -> FastAPI:
    app = create_app()

    async def _get_db() -> AsyncIterator[AsyncSession]:
        async with sessionmaker() as s:
            yield s

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_session_factory] = lambda: sessionmaker
    return app


@pytest.fixture
async def sso(
    sso_env: None, idp: MockIdp, sessionmaker: async_sessionmaker[AsyncSession]
) -> AsyncIterator[Sso]:
    async with sessionmaker() as session:
        await seed_all(session, documents=False)
    app = _app(sessionmaker)
    transport = ASGITransport(app=idp.app)
    async with (
        AsyncClient(transport=transport, base_url=ISSUER) as server_side,
        AsyncClient(transport=transport, base_url=ISSUER) as provider,
    ):
        oidc = OidcClient(
            issuer=ISSUER,
            tenant_id=idp.tenant_id,
            client_id=CLIENT_ID,
            client_secret=CLIENT_SECRET,
            redirect_uri=CALLBACK,
            http=server_side,
        )
        app.dependency_overrides[get_oidc] = lambda: oidc
        yield Sso(app, idp, oidc, provider, sessionmaker)


async def _audit(session: AsyncSession, event: str, like: str) -> list[AuditLog]:
    rows = await session.scalars(
        select(AuditLog)
        .where(AuditLog.event == event, AuditLog.detail.like(f"%{like}%"))
        .order_by(AuditLog.ts)
    )
    return list(rows)


async def _user(session: AsyncSession, username: str) -> User:
    user = await session.scalar(
        select(User).where(User.username == username).execution_options(populate_existing=True)
    )
    assert user is not None
    return user


def _cleared(response: Response, name: str) -> bool:
    return any(
        header.startswith(f'{name}=""') and "Max-Age=0" in header
        for header in response.headers.get_list("set-cookie")
    )


# --- sign-in and the session cookie ---------------------------------------------------------------


async def test_each_role_signs_in_with_what_the_directory_gives(sso: Sso, session: AsyncSession) -> None:
    expected = {
        "engineer": ("an.nguyen@mhc.example", "engineer", "construction", ["MHC-A"], "NV001"),
        "hr": ("lan.tran@mhc.example", "hr", "hr", [], "NV013"),
        "admin": ("minh.le@mhc.example", "admin", "it", ["MHC-A", "MHC-B"], "NV017"),
    }
    for key, (username, role, department, projects, employee) in expected.items():
        async with sso.signed_in(key) as client:
            me = (await client.get("/me")).json()
        assert (me["username"], me["role"], me["department_code"]) == (username, role, department)
        assert me["project_codes"] == projects
        user = await _user(session, username)
        assert (user.external_issuer, user.external_id) == (ISSUER, sso.idp.users[key]["oid"])
        assert await session.scalar(select(Employee.code).where(Employee.id == user.employee_id)) == employee
        assert user.directory_synced_at is not None and user.last_login_at is not None
    # The demo accounts stay what they are, without the employee records of the people above.
    demo = await _user(session, "an.nguyen")
    assert demo.external_id is None and demo.employee_id is None
    assert len(await _audit(session, "login", "oidc")) >= 3


async def test_the_session_cookie_is_locked_down_and_only_its_hash_is_stored(
    sso: Sso, session: AsyncSession
) -> None:
    async with sso.browser() as client:
        started = await client.get("/auth/oidc/login")
        flow = started.headers["set-cookie"]
        done = await client.get(await sso.authorize(client, "engineer"))
        cookie = next(h for h in done.headers.get_list("set-cookie") if h.startswith(SESSION_COOKIE))
        value = client.cookies[SESSION_COOKIE]
    for header in (flow, cookie):
        lowered = header.lower()
        assert header.startswith("__Host-")
        for attribute in ("secure", "httponly", "samesite=lax", "path=/"):
            assert attribute in lowered, header
        assert "domain=" not in lowered
    assert "max-age=3600" in cookie.lower() and "max-age=600" in flow.lower()
    stored = list(await session.scalars(select(AuthSession)))
    assert value not in [row.token_hash for row in stored]
    assert any(row.expires_at - datetime.now(UTC) <= timedelta(minutes=60) for row in stored)
    assert _cleared(done, FLOW_COOKIE)
    assert done.headers["cache-control"] == "no-store"
    assert done.headers["referrer-policy"] == "no-referrer"


async def test_the_client_secret_appears_in_no_redirect(sso: Sso) -> None:
    async with sso.browser() as client:
        started = await client.get("/auth/oidc/login")
        done = await sso.sign_in(client, "engineer")
    for response in (started, done):
        assert CLIENT_SECRET not in str(response.headers)


def _query(path: str) -> dict[str, str]:
    return dict(parse_qsl(urlsplit(path).query))


async def test_a_forged_or_replayed_callback_gives_no_session(sso: Sso, session: AsyncSession) -> None:
    refused = f"{PORTAL}/login?error=failed"
    async with sso.browser() as client:
        path = await sso.authorize(client, "admin")
        query = _query(path)
        flow = client.cookies[FLOW_COOKIE]

        async def callback(params: dict[str, str], cookie: str | None) -> Response:
            limiter.reset()
            async with sso.browser() as other:
                if cookie is not None:
                    other.cookies.set(FLOW_COOKIE, cookie, domain="portal.test", path="/")
                response = await other.get("/auth/oidc/callback", params=params)
                assert SESSION_COOKIE not in other.cookies
            assert response.status_code == 302
            assert response.headers["location"] == refused, response.headers["location"]
            assert _cleared(response, FLOW_COOKIE)
            assert response.headers["cache-control"] == "no-store"
            return response

        now = datetime.now(UTC)
        claims = {"sub": "login", "state": query["state"], "nonce": "n", "verifier": "v" * 64}

        def signed(secret: str, audience: str, expires: datetime) -> str:
            payload = {**claims, "aud": audience, "iss": "mhc-api", "iat": now, "exp": expires}
            return jwt.encode(payload, secret, algorithm="HS256")

        demo_user = UserContext(user_id=uuid.uuid4(), username="x", role="admin", department_code="it")
        cookies_that_are_not_ours = [
            None,  # an attacker sends the victim a callback link: the victim's browser has no flow cookie
            signed("another-secret-of-32-characters-or-more", FLOW_AUDIENCE, now + timedelta(minutes=5)),
            signed(TEST_JWT_SECRET, FLOW_AUDIENCE, now - timedelta(minutes=1)),
            create_user_token(demo_user),
            create_service_token(demo_user, uuid.uuid4()),
        ]
        for cookie in cookies_that_are_not_ours:
            await callback(query, cookie)
        await callback({**query, "state": "not-the-state"}, flow)
        await callback({"code": query["code"]}, flow)
        await callback({"state": query["state"]}, flow)
        await callback({"state": query["state"], "code": "x" * 5000}, flow)
        # A nonce the flow cookie does not hold: the right state, a code of another sign-in.
        await callback(query, signed(TEST_JWT_SECRET, FLOW_AUDIENCE, now + timedelta(minutes=5)))
        # ^ that one spent the code (the verifier was wrong), so the honest browser cannot use it either.
        response = await client.get(path)
        assert response.headers["location"] == refused

        limiter.reset()
        good = await sso.authorize(client, "admin")
        assert (await client.get(good)).headers["location"] == f"{PORTAL}/chat"
        client.cookies.set(FLOW_COOKIE, flow, domain="portal.test", path="/")
        assert (await client.get(good)).headers["location"] == refused  # the code works once
    assert await session.scalar(select(func.count()).select_from(AuthSession)) == 1


async def test_nothing_from_the_query_is_repeated_or_followed(sso: Sso) -> None:
    async with sso.browser() as client:
        path = await sso.authorize(client, "hr")
        evil = "&return_to=https://evil.example&error_description=<script>alert(1)</script>"
        response = await client.get(path + evil)
        assert response.headers["location"] == f"{PORTAL}/chat"
        assert "evil" not in str(response.headers) and "script" not in response.text

        await client.get("/auth/oidc/login")
        response = await client.get(
            "/auth/oidc/callback",
            params={"error": "access_denied", "error_description": "evil words", "state": "s"},
        )
    assert response.headers["location"] == f"{PORTAL}/login?error=failed"
    assert "evil" not in str(response.headers) + response.text


async def test_a_wrong_token_from_the_provider_gives_no_session(sso: Sso, session: AsyncSession) -> None:
    for tamper in ({"nonce": "replayed"}, {"tid": str(uuid.uuid4())}, {"aud": "another-app"}):
        sso.idp.tamper = tamper
        async with sso.browser() as client:
            response = await sso.sign_in(client, "admin")
            assert response.headers["location"] == f"{PORTAL}/login?error=failed", tamper
            assert SESSION_COOKIE not in client.cookies
    assert not await has_sso_users(session)


async def test_an_unreachable_provider_is_said_so(sso: Sso) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(down)) as http:
        oidc = OidcClient(
            issuer=ISSUER,
            tenant_id=sso.idp.tenant_id,
            client_id=CLIENT_ID,
            client_secret=CLIENT_SECRET,
            redirect_uri=CALLBACK,
            http=http,
        )
        sso.app.dependency_overrides[get_oidc] = lambda: oidc
        async with sso.browser() as client:
            response = await client.get("/auth/oidc/login")
    assert response.headers["location"] == f"{PORTAL}/login?error=unavailable"


# --- who gets an account ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("user", "reason"),
    [("no-group", "no_role"), ("two-roles", "several_roles"), ("overage", "groups_overage")],
)
async def test_a_person_without_exactly_one_role_gets_nothing(
    sso: Sso, session: AsyncSession, user: str, reason: str
) -> None:
    async with sso.browser() as client:
        response = await sso.sign_in(client, user)
        assert response.headers["location"] == f"{PORTAL}/login?error=no_role"
        assert SESSION_COOKIE not in client.cookies
    assert not await has_sso_users(session)
    assert await _audit(session, "access_denied", f"oidc: {reason}")


async def test_losing_the_role_takes_the_access_away(sso: Sso, session: AsyncSession) -> None:
    async with sso.signed_in("engineer") as client:
        sso.idp.users["engineer"]["groups"] = []
        async with sso.browser() as again:
            response = await sso.sign_in(again, "engineer")
        assert response.headers["location"] == f"{PORTAL}/login?error=no_role"
        assert (await client.get("/me")).status_code == 401  # the session from before has ended too
    user = await _user(session, "an.nguyen@mhc.example")
    assert user.acl_groups == [] and user.project_codes == [] and user.directory_synced_at is None


async def test_leaving_a_project_group_hides_its_documents(sso: Sso, chat_docs: dict[str, Document]) -> None:
    spec = chat_docs["spec"].id
    async with sso.signed_in("engineer") as client:
        assert (await client.get(f"/documents/{spec}")).status_code == 200
    sso.idp.users["engineer"]["groups"] = ["20000000-0000-4000-8000-000000000001"]
    async with sso.signed_in("engineer") as client:
        assert (await client.get("/me")).json()["acl_groups"] == ["all-staff"]
        assert (await client.get(f"/documents/{spec}")).status_code == 404
        assert str(spec) not in (await client.get("/documents")).text


# --- the end of a session --------------------------------------------------------------------------


async def test_a_session_ends_by_time_logout_and_the_next_sign_in(sso: Sso, session: AsyncSession) -> None:
    async with sso.signed_in("engineer") as client:
        first = client.cookies[SESSION_COOKIE]
        await sso.sign_in(client, "engineer")
        second = client.cookies[SESSION_COOKIE]
        assert first != second
        async with sso.browser() as old:
            old.cookies.set(SESSION_COOKIE, first, domain="portal.test", path="/")
            assert (await old.get("/me")).status_code == 401

        out = await client.post("/auth/logout", headers=ORIGIN)
        assert out.status_code == 200
        assert _cleared(out, SESSION_COOKIE)
        url = urlsplit(out.json()["logout_url"])
        assert f"{url.scheme}://{url.netloc}{url.path}" == f"{ISSUER}/logout"
        assert dict(parse_qsl(url.query))["post_logout_redirect_uri"] == f"{PORTAL}/login"
        client.cookies.set(SESSION_COOKIE, second, domain="portal.test", path="/")
        assert (await client.get("/me")).status_code == 401  # the value is dead, not just forgotten

    async with sso.signed_in("engineer") as client:
        await session.execute(update(AuthSession).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        await session.commit()
        assert (await client.get("/me")).status_code == 401
    async with sso.browser() as client:
        assert (await client.post("/auth/logout", headers=ORIGIN)).status_code == 200  # nothing to end
        client.cookies.set(SESSION_COOKIE, "guessed", domain="portal.test", path="/")
        assert (await client.get("/me")).status_code == 401


async def test_the_operator_switches(sso: Sso, session: AsyncSession) -> None:
    username = "an.nguyen@mhc.example"
    async with sso.signed_in("engineer") as client, sso.signed_in("hr") as other:
        await manage_users.disable(session, username)
        assert (await client.get("/me")).status_code == 401
        async with sso.browser() as again:
            response = await sso.sign_in(again, "engineer")
        assert response.headers["location"] == f"{PORTAL}/login?error=disabled"
        assert (await other.get("/me")).status_code == 200

        await manage_users.enable(session, username)
        assert (await client.get("/me")).status_code == 401  # the old session stays ended
        async with sso.signed_in("engineer") as fresh:
            await manage_users.revoke(session, username)
            assert (await fresh.get("/me")).status_code == 401
        user = await _user(session, username)
        assert user.directory_synced_at is None and user.disabled_at is None

        async with sso.signed_in("engineer") as fresh:
            assert await manage_users.revoke_all(session) >= 2
            assert (await fresh.get("/me")).status_code == 401
            assert (await other.get("/me")).status_code == 401
    lines = await manage_users.listing(session)
    assert any(line.startswith(f"{username}\tengineer\tsso\t-") for line in lines)
    for action in ("disable", "enable", "revoke user_id", "revoke --all"):
        assert await _audit(session, "admin_action", f"manage_users.{action}")
    with pytest.raises(manage_users.UnknownUser):
        await manage_users.disable(session, "nobody")


# --- demo sign-on is gone, and cannot reach SSO users ----------------------------------------------


async def test_demo_sign_on_does_not_exist_with_sso(sso: Sso) -> None:
    async with sso.signed_in("admin") as client:
        me = (await client.get("/me")).json()
    async with sso.browser() as client:
        assert (await client.get("/auth/demo-config")).status_code == 404
        response = await client.post("/auth/demo-login", json={"username": "minh.le"})
        assert response.status_code == 404
        # A validly signed user token is not a way in, not even for a real SSO user.
        ctx = await sso.context(me["username"])
        for who in (ctx, ctx.model_copy(update={"user_id": uuid.uuid4()})):
            headers = {"Authorization": f"Bearer {create_user_token(who)}"}
            assert (await client.get("/me", headers=headers)).status_code == 401
            assert (await client.get("/admin/runs", headers=headers)).status_code == 401


async def test_demo_sign_on_cannot_act_as_an_sso_user(
    sso: Sso, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with sso.signed_in("admin") as client:
        username = (await client.get("/me")).json()["username"]
    ctx = await sso.context(username)
    token = create_user_token(ctx)
    monkeypatch.setenv("AUTH_MODE", "demo")
    get_settings.cache_clear()
    async with AsyncClient(
        transport=ASGITransport(app=_app(sso.sessionmaker)), base_url="http://test"
    ) as demo:
        assert (await demo.post("/auth/demo-login", json={"username": username})).status_code == 404
        assert (await demo.get("/me", headers={"Authorization": f"Bearer {token}"})).status_code == 401
    assert await _audit(session, "access_denied", "not a demo account")


async def test_demo_mode_refuses_to_start_or_reset_on_a_database_with_sso_users(
    sso: Sso, session: AsyncSession, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    monkeypatch.setenv("AUTH_MODE", "demo")
    get_settings.cache_clear()
    await check_database_fits_sign_on(get_settings(), sso.sessionmaker)  # a demo database is fine
    monkeypatch.setenv("AUTH_MODE", "oidc")
    get_settings.cache_clear()
    async with sso.signed_in("engineer"):
        pass
    audit_rows = await session.scalar(select(func.count()).select_from(AuditLog))
    for mode in ("demo", "oidc"):  # whatever the settings of the process that runs the reset say
        monkeypatch.setenv("AUTH_MODE", mode)
        get_settings.cache_clear()
        with pytest.raises(NotADemoDatabase):
            await reset_demo(session, seed_dir=get_settings().seed_dir, data_dir=data_dir)
    assert await session.scalar(select(func.count()).select_from(AuditLog)) == audit_rows
    monkeypatch.setenv("AUTH_MODE", "demo")
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="holds SSO users"):
        await check_database_fits_sign_on(get_settings(), sso.sessionmaker)


async def test_the_seed_never_turns_an_sso_user_into_a_demo_account(sso: Sso, session: AsyncSession) -> None:
    sso.idp.tamper = {"preferred_username": "nguoi.moi"}
    async with sso.signed_in("hr"):
        pass
    await session.execute(update(User).where(User.username == "nguoi.moi").values(username="lan.tran.sso"))
    demo = await _user(session, "lan.tran")
    demo.username = "lan.tran.old"
    await session.flush()
    await session.execute(update(User).where(User.username == "lan.tran.sso").values(username="lan.tran"))
    await session.commit()
    try:
        await seed_all(session, documents=False)
        kept = await _user(session, "lan.tran")
        assert kept.external_id == sso.idp.users["hr"]["oid"] and kept.full_name == "Trần Thị Lan"
        assert kept.employee_id is not None
    finally:
        await session.execute(delete(User).where(User.external_id.is_not(None)))
        await session.execute(update(User).where(User.username == "lan.tran.old").values(username="lan.tran"))
        await session.commit()


async def test_a_taken_username_gets_a_suffix_not_the_other_account(sso: Sso, session: AsyncSession) -> None:
    sso.idp.tamper = {"preferred_username": "Minh.LE"}
    async with sso.signed_in("engineer") as client:
        me = (await client.get("/me")).json()
    assert me["username"] == f"minh.le#{sso.idp.users['engineer']['oid'][:8]}" and me["role"] == "engineer"
    assert (await _user(session, "minh.le")).role == "admin"


# --- CSRF and which routes are open -----------------------------------------------------------------


@pytest.mark.parametrize(
    "origin", [None, "https://evil.example", "https://portal.test.evil.example", "http://portal.test", "null"]
)
async def test_a_request_from_elsewhere_cannot_use_the_cookie(
    sso: Sso, session: AsyncSession, origin: str | None
) -> None:
    headers = {} if origin is None else {"Origin": origin}
    missing = f"/runs/{uuid.uuid4()}/feedback"
    async with sso.signed_in("admin") as client:
        response = await client.post(missing, json={"rating": "up"}, headers=headers)
        assert response.status_code == 403
        approve = f"/admin/skills/{uuid.uuid4()}/approve"
        assert (await client.post(approve, headers=headers)).status_code == 403
        assert (
            await client.patch(f"/admin/skills/{uuid.uuid4()}", json={}, headers=headers)
        ).status_code == 403
        files = {"file": ("a.pdf", b"%PDF-1.4", "application/pdf")}
        response = await client.post("/documents", files=files, data={"doc_type": "spec"}, headers=headers)
        assert response.status_code == 403
        assert (await client.post("/auth/logout", headers=headers)).status_code == 403
        assert (await client.get("/me")).status_code == 200  # reading is not changed, and still signed in
        # The portal's own origin goes through to the handler.
        assert (await client.post(missing, json={"rating": "up"}, headers=ORIGIN)).status_code == 404
    assert await _audit(session, "access_denied", "cross-origin")


def _dependencies(dependant: Any) -> Iterator[Any]:
    for item in dependant.dependencies:
        yield item.call
        yield from _dependencies(item)


def _api_routes(routes: list[Any]) -> Iterator[APIRoute]:
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        else:
            router = getattr(route, "original_router", None)
            assert router is not None or route.path in (
                "/docs",
                "/docs/oauth2-redirect",
                "/redoc",
                "/openapi.json",
            )
            if router is not None:
                yield from _api_routes(router.routes)


def test_every_route_without_a_sign_in_is_one_we_chose(monkeypatch: pytest.MonkeyPatch) -> None:
    _sso_env(
        monkeypatch,
        TEAMS_ENABLED="true",
        TEAMS_APP_ID=APP_ID,
        TEAMS_APP_PASSWORD="test-only-secret",
        TEAMS_TENANT_ID="11111111-1111-4111-8111-111111111111",
    )
    routes = list(_api_routes(list(create_app().routes)))
    assert len(routes) > 25
    open_paths = {r.path for r in routes if current_user not in set(_dependencies(r.dependant))}
    assert open_paths == {
        "/healthz",
        "/auth/oidc/login",
        "/auth/oidc/callback",
        "/auth/logout",  # checks the Origin itself
        "/teams/messages",  # verifies the Bot Framework token
    }


def test_the_interactive_docs_are_off_with_sso_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    _sso_env(monkeypatch, APP_ENV="prod", OIDC_ISSUER="")
    app = create_app()
    assert app.docs_url is None and app.openapi_url is None and app.redoc_url is None


# --- the agent, the MCP servers and Teams read the account again ------------------------------------


async def _paused_rfi(sso: Sso, service: AgentService) -> tuple[UserContext, uuid.UUID, str]:
    async with sso.signed_in("engineer"):
        pass
    ctx = await sso.context("an.nguyen@mhc.example")
    run_id, _ = await service.start_run(ctx, RFI_MESSAGE)
    await service.wait(run_id)
    pending = (await service.events.events_after(run_id, 0, limit=1000))[-1]
    assert pending.type == "approval.required" and pending.data["tool"] == "project.create_rfi"
    return ctx, run_id, pending.data["approval_id"]


async def _approve(service: AgentService, ctx: UserContext, run_id: uuid.UUID, approval_id: str) -> list[Any]:
    await service.resume_run(ctx, run_id, approval_id=approval_id, approve=True)
    await service.wait(run_id)
    return await service.events.events_after(run_id, 0, limit=1000)


async def _rfis(session: AsyncSession, run_id: uuid.UUID) -> int:
    return (
        await session.scalar(select(func.count()).select_from(Rfi).where(Rfi.created_by_run == run_id)) or 0
    )


@pytest.mark.parametrize("switch", [manage_users.disable, manage_users.revoke])
async def test_an_account_closed_mid_run_writes_nothing(
    sso: Sso, make_service: ServiceFactory, session: AsyncSession, switch: Any
) -> None:
    service = make_service()
    ctx, run_id, approval_id = await _paused_rfi(sso, service)
    before = len(await service.events.events_after(run_id, 0, limit=1000))
    await switch(session, ctx.username)
    # As a stale caller would: the identity object from before the switch.
    events = await _approve(service, ctx, run_id, approval_id)

    after = [event.type for event in events[before:]]
    assert after[-1] == "run.failed", after
    assert "tool.call" not in after and "step.started" not in after  # no tool and no further model call
    run = await session.get(Run, run_id, populate_existing=True)
    assert run is not None and run.status == "denied"
    assert await _rfis(session, run_id) == 0
    rows = await _audit(session, "access_denied", "account is no longer active")
    assert [(row.run_id, row.tool) for row in rows if row.run_id == run_id] == [
        (run_id, "project.create_rfi")
    ]
    calls = select(AuditLog).where(
        AuditLog.run_id == run_id, AuditLog.source == "mcp", AuditLog.tool == "project.create_rfi"
    )
    assert not list(await session.scalars(calls))


async def test_a_role_changed_mid_run_is_the_role_of_the_next_tool_call(
    sso: Sso, make_service: ServiceFactory, session: AsyncSession
) -> None:
    service = make_service()
    ctx, run_id, approval_id = await _paused_rfi(sso, service)
    sso.idp.users["engineer"]["groups"] = ["20000000-0000-4000-8000-000000000002"]  # now hr
    async with sso.signed_in("engineer") as client:
        assert (await client.get("/me")).json()["role"] == "hr"
    events = await _approve(service, ctx, run_id, approval_id)
    denied = [event.data for event in events if event.type == "tool.denied"]
    assert [data["tool"] for data in denied] == ["project.create_rfi"]
    assert await _rfis(session, run_id) == 0
    assert (
        await session.scalar(select(func.count()).select_from(Message).where(Message.run_id == run_id)) == 2
    )
    assert await _audit(session, "login", "role engineer -> hr")


async def test_the_mcp_servers_refuse_the_token_of_a_closed_account(
    sso: Sso, mcp_app: Starlette, session: AsyncSession
) -> None:
    async with sso.signed_in("hr"):
        pass
    ctx = await sso.context("lan.tran@mhc.example")
    token = create_service_token(ctx, uuid.uuid4())
    ok = await call_tool(mcp_app, token, "hr", "directory", {"query": "An"})
    assert not ok.isError
    await manage_users.disable(session, ctx.username)
    refused = await call_tool(mcp_app, token, "hr", "directory", {"query": "An"})
    assert refused.isError and refused.structuredContent is not None
    assert refused.structuredContent["error"]["code"] == "unauthenticated"
    rows = await _audit(session, "tool_denied", "account not active")
    assert [(row.user_id, row.tool) for row in rows] == [(ctx.user_id, "hr.directory")]
    # A demo account has no business in an SSO deployment, whoever minted its token.
    demo = await session.scalar(select(User.id).where(User.username == "minh.le"))
    assert demo is not None
    forged = ctx.model_copy(update={"user_id": demo, "role": "admin"})
    refused = await call_tool(
        mcp_app, create_service_token(forged, uuid.uuid4()), "hr", "directory", {"query": "An"}
    )
    assert refused.isError


def _teams(sso: Sso, service: AgentService) -> Callable[[str], Awaitable[str]]:
    """A Teams adapter with SSO lookup; the returned function sends one message as `sender`'s object id and
    gives back what the bot posted."""
    connector = FakeConnector()
    tenant = sso.idp.tenant_id
    sso.app.dependency_overrides[get_agent_service] = lambda: service
    adapter = TeamsAdapter(
        verifier=verifier(),
        connector=connector,
        agent=service,
        tenant_id=tenant,
        lookup=directory_sender(ISSUER, timedelta(hours=24)),
    )
    sso.app.include_router(teams_router)
    sso.app.dependency_overrides[get_teams_adapter] = lambda: adapter

    async def say(sender: str) -> str:
        limiter.reset()
        chat = f"a:{uuid.uuid4().hex}"
        async with sso.browser() as client:
            body = activity(sender, chat, tenant_id=tenant, text="Dự án MHC-A đang tiến độ thế nào?")
            assert (await client.post("/teams/messages", json=body, headers=bearer())).status_code == 200
        await service.wait_background()
        await asyncio.gather(*list(service._runs.values()))
        return "\n".join(connector.texts(chat))

    return say


async def test_teams_knows_only_the_directory_users_who_signed_in_recently(
    sso: Sso, make_service: ServiceFactory, session: AsyncSession
) -> None:
    async with sso.signed_in("engineer"):
        pass
    oid = sso.idp.users["engineer"]["oid"]
    say = _teams(sso, make_service())

    answered = await say(oid)
    assert answered and UNKNOWN_USER not in answered and SIGN_IN_AGAIN not in answered
    # An SSO deployment has no user map: a demo account or a stranger's object id gets nothing.
    assert await say(str(uuid.uuid4())) == UNKNOWN_USER
    assert await say("") == UNKNOWN_USER

    stale = datetime.now(UTC) - timedelta(hours=25)
    await session.execute(update(User).where(User.external_id == oid).values(directory_synced_at=stale))
    await session.commit()
    assert await say(oid) == SIGN_IN_AGAIN
    assert await _audit(session, "access_denied", "web sign-in too old")

    async with sso.signed_in("engineer"):
        pass
    await manage_users.disable(session, "an.nguyen@mhc.example")
    assert await say(oid) == UNKNOWN_USER


# --- what the review of the sign-on found ----------------------------------------------------------


async def test_disable_then_enable_needs_a_new_web_sign_in_before_teams(
    sso: Sso, make_service: ServiceFactory, session: AsyncSession
) -> None:
    async with sso.signed_in("engineer"):
        pass
    say = _teams(sso, make_service())
    oid = sso.idp.users["engineer"]["oid"]
    await manage_users.disable(session, "an.nguyen@mhc.example")
    await manage_users.enable(session, "an.nguyen@mhc.example")
    assert await say(oid) == SIGN_IN_AGAIN
    async with sso.signed_in("engineer"):
        pass
    answered = await say(oid)
    assert answered and answered not in (SIGN_IN_AGAIN, UNKNOWN_USER)


async def test_a_sign_in_over_the_rate_limit_goes_back_to_the_login_page(
    sso: Sso, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RATE_LIMIT_LOGIN", "1")
    get_settings.cache_clear()
    limiter.reset()
    async with sso.browser() as client:
        # Starting and finishing a sign-in are counted apart: one of each fits a limit of one.
        path = await sso.authorize(client, "engineer")
        assert (await client.get(path)).headers["location"] == f"{PORTAL}/chat"
        for route in ("/auth/oidc/login", path):
            response = await client.get(route)
            assert response.status_code == 302, response.text
            assert response.headers["location"] == f"{PORTAL}/login?error=busy"
            assert response.headers["cache-control"] == "no-store"


async def test_a_refused_callback_leaves_an_audit_row_without_what_was_sent(
    sso: Sso, session: AsyncSession
) -> None:
    await session.execute(delete(AuditLog).where(AuditLog.detail.like("oidc callback:%")))
    await session.commit()
    async with sso.browser() as client:
        await client.get("/auth/oidc/login")
        forged = {"state": "forged-state-marker", "code": "forged-code-marker"}
        await client.get("/auth/oidc/callback", params=forged)
        for tamper in ({"aud": "another-app"}, {"nonce": "replayed"}, {"tid": str(uuid.uuid4())}):
            sso.idp.tamper = tamper
            await sso.sign_in(client, "admin")
    rows = await _audit(session, "access_denied", "oidc callback:")
    details = [row.detail or "" for row in rows]
    assert len(details) == 4, details
    for reason in ("state", "InvalidAudienceError", "nonce does not match", "another tenant"):
        assert any(reason in detail for detail in details), (reason, details)
    assert not [detail for detail in details if "marker" in detail]
    assert all(row.user_id is None and row.args_redacted is None for row in rows)

    # One address cannot fill the log: the rows are capped, the answers are not changed.
    async with sso.browser() as client:
        for _ in range(8):
            response = await client.get("/auth/oidc/callback", params={"state": "s", "code": "c"})
            assert response.headers["location"] == f"{PORTAL}/login?error=failed"
    assert len(await _audit(session, "access_denied", "oidc callback:")) == 5


@pytest.mark.parametrize("activity_of", ["conversation", "run", "document"])
async def test_company_sign_on_does_not_start_on_a_used_demo_database(
    sso: Sso, session: AsyncSession, activity_of: str
) -> None:
    settings = get_settings()
    await check_database_fits_sign_on(settings, sso.sessionmaker)  # seeded and unused is fine
    visitor = await session.scalar(select(User.id).where(User.username == "an.nguyen"))
    assert visitor is not None
    row: Conversation | Run | Document
    if activity_of == "conversation":
        row = Conversation(user_id=visitor, title="a visitor's question")
    elif activity_of == "run":
        row = Run(user_id=visitor, status="completed")
    else:
        row = Document(
            title="a visitor's file", filename="a.pdf", mime="application/pdf", doc_type="spec",
            acl_group="all-staff", uploaded_by=visitor,
        )  # fmt: skip
    session.add(row)
    await session.commit()
    try:
        with pytest.raises(RuntimeError, match="demo"):
            await check_database_fits_sign_on(settings, sso.sessionmaker)
        # A database that company users already work in is not a demo's: a stray row does not stop it.
        async with sso.signed_in("hr"):
            pass
        await check_database_fits_sign_on(settings, sso.sessionmaker)
    finally:
        await session.delete(row)
        await session.commit()
