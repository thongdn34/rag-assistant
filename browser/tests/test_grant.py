"""`POST /run` refuses everything that is not a fresh grant for exactly these values."""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import jwt
import pytest

import main
from driver import JOB_TIMEOUT_S, ErpConfig, Result
from guard import parse_origin
from main import Config, create_app, values_sha256

KEY = "k" * 40
FIELDS = {
    "employee_code": "NV001",
    "project_code": "MHC-A",
    "work_date": "2026-12-11",
    "hours": "8",
    "task": "Giám sát đổ bê tông móng",
    "note": "",
}
VECTOR = "4e26db97741e3fbc0d448844a0cd4c93a2163fa9e8c4ab927a7cb02a13aa3afe"


def _grant(action: str = "submit", key: str = KEY, **claims: Any) -> str:
    now = int(time.time())
    payload = {
        "iss": "mhc-mcp",
        "aud": "mhc-browser",
        "iat": now,
        "exp": now + 60,
        "jti": str(uuid.uuid4()),
        "action": action,
        "values_sha256": values_sha256("timesheet", FIELDS),
        "approval_id": str(uuid.uuid4()),
    }
    payload.update(claims)
    return jwt.encode({k: v for k, v in payload.items() if v is not None}, key, algorithm="HS256")


@pytest.fixture
def calls() -> list[dict[str, Any]]:
    return []


@pytest.fixture
async def client(calls: list[dict[str, Any]]) -> AsyncIterator[httpx.AsyncClient]:
    async def runner(config: ErpConfig, kind: str, fields: dict[str, str], *, submit: bool) -> Result:
        calls.append({"kind": kind, "fields": fields, "submit": submit})
        return Result(ok=True)

    erp = ErpConfig(parse_origin("http://erp:8400"), "u", "p")
    app = create_app(Config(erp=erp, key=KEY), runner)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://browser") as c:
        yield c


async def _post(client: httpx.AsyncClient, token: str | None, action: str = "submit", **fields: str) -> int:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    body = {"action": action, "kind": "timesheet", "fields": FIELDS | fields}
    return (await client.post("/run", json=body, headers=headers)).status_code


async def test_only_a_matching_grant_runs(client: httpx.AsyncClient, calls: list[dict[str, Any]]) -> None:
    now = int(time.time())
    assert await _post(client, None) == 401
    assert await _post(client, _grant(key="x" * 40)) == 401
    assert await _post(client, _grant(exp=now - 1)) == 401
    assert await _post(client, _grant(aud="mhc-mcp")) == 401
    assert await _post(client, _grant(jti=None)) == 401
    assert await _post(client, _grant(), hours="24") == 403
    assert await _post(client, _grant("draft")) == 403
    assert await _post(client, _grant(approval_id=None)) == 403
    assert calls == []

    token = _grant()
    assert await _post(client, token) == 200
    assert await _post(client, token) == 409
    assert await _post(client, _grant("draft", approval_id=None), "draft") == 200
    assert [c["submit"] for c in calls] == [True, False]


async def test_unexpected_fields_are_refused(client: httpx.AsyncClient) -> None:
    assert await _post(client, _grant(), extra="1") == 422
    assert await _post(client, _grant(), task="a\nb") == 422


async def test_a_run_that_waits_too_long_for_a_browser_never_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "SLOT_WAIT_S", 0.05)
    started: list[bool] = []
    release, all_busy = asyncio.Event(), asyncio.Event()

    async def runner(config: ErpConfig, kind: str, fields: dict[str, str], *, submit: bool) -> Result:
        started.append(submit)
        if len(started) == main.CONCURRENT_RUNS:
            all_busy.set()
        await release.wait()
        return Result(ok=True)

    erp = ErpConfig(parse_origin("http://erp:8400"), "u", "p")
    transport = httpx.ASGITransport(app=create_app(Config(erp=erp, key=KEY), runner))
    async with httpx.AsyncClient(transport=transport, base_url="http://browser") as c:
        busy = [asyncio.create_task(_post(c, _grant("draft"), "draft")) for _ in range(main.CONCURRENT_RUNS)]
        await all_busy.wait()
        assert await asyncio.wait_for(_post(c, _grant()), 2) == 429  # queued behind the busy browsers
        release.set()
        assert await asyncio.gather(*busy) == [200] * main.CONCURRENT_RUNS
        assert started == [False] * main.CONCURRENT_RUNS  # the submit was dropped, not queued
        assert await _post(c, _grant()) == 200  # the slots are free again


def test_the_longest_run_ends_before_the_caller_gives_up() -> None:
    """The backend's client waits 60 s (`app.erp.client.TIMEOUT_S`, see `backend/tests/test_erp.py`)."""
    assert main.SLOT_WAIT_S + JOB_TIMEOUT_S < 60


def test_values_digest_matches_the_backend() -> None:
    """The same vector is asserted in `backend/tests/test_erp.py`."""
    assert values_sha256("timesheet", FIELDS) == VECTOR


def test_weak_key_or_missing_login_stops_the_service() -> None:
    erp = ErpConfig(parse_origin("http://erp:8400"), "u", "p")
    with pytest.raises(ValueError):
        Config(erp=erp, key="short")
    with pytest.raises(ValueError):
        Config(erp=ErpConfig(erp.origin, "u", ""), key=KEY)
