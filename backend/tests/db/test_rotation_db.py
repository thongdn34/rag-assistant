"""A rotation does not sign anyone out: an old user token and an old service token still work (SPEC §4)."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.applications import Starlette

from app.agent.checkpoint import open_checkpointer
from app.core.db import dispose_engine, get_engine
from app.core.security import create_service_token
from app.core.settings import Settings, get_settings
from tests.db.conftest import TEST_JWT_SECRET, user_context
from tests.mcp_client import call_tool

_NEW = "rotated-db-test-secret-0123456789abcdef"


def _rotate(monkeypatch: pytest.MonkeyPatch, *, keep_old: bool) -> None:
    monkeypatch.setenv("JWT_SECRET", _NEW)
    if keep_old:
        monkeypatch.setenv("JWT_SECRET_PREVIOUS", TEST_JWT_SECRET)
        end = datetime.now(UTC) + timedelta(minutes=480)
        monkeypatch.setenv("JWT_SECRET_PREVIOUS_EXPIRES_AT", str(int(end.timestamp())))
    else:
        monkeypatch.delenv("JWT_SECRET_PREVIOUS", raising=False)
        monkeypatch.delenv("JWT_SECRET_PREVIOUS_EXPIRES_AT", raising=False)
    get_settings.cache_clear()


async def test_a_session_started_before_the_rotation_goes_on(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    login = await client.post("/auth/demo-login", json={"username": "an.nguyen"})
    headers = {"Authorization": f"Bearer {login.json()['token']}"}
    _rotate(monkeypatch, keep_old=True)
    assert (await client.get("/me", headers=headers)).status_code == 200
    # An emergency rotation keeps no previous key: the same token is refused.
    _rotate(monkeypatch, keep_old=False)
    assert (await client.get("/me", headers=headers)).status_code == 401


async def test_mcp_accepts_a_service_token_of_the_old_key(
    mcp_app: Starlette, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = await user_context(session, "an.nguyen")
    token = create_service_token(ctx, uuid.uuid4())  # an api that has not restarted yet
    _rotate(monkeypatch, keep_old=True)
    accepted = await call_tool(mcp_app, token, "hr", "my_leave_balance")
    assert not accepted.isError
    _rotate(monkeypatch, keep_old=False)
    assert (await call_tool(mcp_app, token, "hr", "my_leave_balance")).isError


async def test_the_password_from_a_file_opens_both_connections(
    database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`DATABASE_PASSWORD_FILE` with URLs that carry none, as docker-compose.secrets.yml sets them."""
    configured = Settings(_env_file=None, database_url=database_url).db_url  # pyright: ignore[reportCallIssue]
    assert configured.password
    bare = configured.set(password=None).render_as_string(hide_password=False)
    (tmp_path / "password").write_text(configured.password)
    monkeypatch.setenv("DATABASE_URL", bare)
    monkeypatch.delenv("DATABASE_URL_SYNC", raising=False)
    monkeypatch.setenv("DATABASE_PASSWORD_FILE", str(tmp_path / "password"))
    get_settings.cache_clear()
    get_engine.cache_clear()
    try:
        async with get_engine().connect() as connection:
            assert await connection.scalar(text("SELECT current_user")) == configured.username
        conninfo = get_settings().checkpointer_url
        assert conninfo_to_dict(conninfo)["password"] == configured.password
        async with open_checkpointer(conninfo):
            pass
    finally:
        await dispose_engine()
        get_engine.cache_clear()
