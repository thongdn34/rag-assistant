"""Public demo mode, denied-access audit and the daily token budget (SPEC §7)."""

import io
from collections.abc import AsyncIterator
from pathlib import Path

import pypdfium2 as pdfium  # pyright: ignore[reportMissingTypeStubs]
import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.graph import DAILY_BUDGET_BLOCKED
from app.audit import daily_budget_spent, record_usage
from app.audit.usage import crossed_percents
from app.core.settings import get_settings
from app.models import AuditLog, Document, LlmUsage
from app.policy import UserContext
from tests.db.agent_harness import ServiceFactory, _auth, _run  # pyright: ignore[reportPrivateUsage]

ADMIN_PASSWORD = "correct-horse-battery"


def _env(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()


@pytest.fixture
async def usage(session: AsyncSession) -> AsyncIterator[None]:
    await session.execute(delete(LlmUsage))
    await session.commit()
    yield
    await session.execute(delete(LlmUsage))
    await session.commit()


async def _denials(session: AsyncSession) -> list[str]:
    rows = await session.execute(select(AuditLog.detail).where(AuditLog.event == "access_denied"))
    return [detail or "" for detail in rows.scalars()]


def _pdf(pages: int) -> bytes:
    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(200, 200)
    buffer = io.BytesIO()
    pdf.save(buffer)
    pdf.close()
    return buffer.getvalue()


async def test_admin_login_needs_the_password(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (await client.get("/auth/demo-config")).json() == {"public_demo": False, "admin_login": "open"}

    _env(monkeypatch, PUBLIC_DEMO="true", ADMIN_PASSWORD="")
    assert (await client.get("/auth/demo-config")).json()["admin_login"] == "disabled"
    assert (await client.post("/auth/demo-login", json={"username": "minh.le"})).status_code == 403

    _env(monkeypatch, ADMIN_PASSWORD=ADMIN_PASSWORD)
    assert (await client.get("/auth/demo-config")).json()["admin_login"] == "password"
    for body in ({"username": "minh.le"}, {"username": "minh.le", "password": "wrong-password"}):
        assert (await client.post("/auth/demo-login", json=body)).status_code == 401
    ok = await client.post("/auth/demo-login", json={"username": "minh.le", "password": ADMIN_PASSWORD})
    assert ok.status_code == 200 and ok.json()["user"]["role"] == "admin"
    # Engineer and HR stay one click.
    for username in ("an.nguyen", "lan.tran"):
        assert (await client.post("/auth/demo-login", json={"username": username})).status_code == 200
    denials = await _denials(session)
    assert "admin login (password)" in denials and "admin login (disabled)" in denials
    assert not any(ADMIN_PASSWORD in detail for detail in denials)


async def test_denied_access_is_audited(client: AsyncClient, session: AsyncSession) -> None:
    engineer = await _auth(client, "an.nguyen")
    assert (await client.get("/admin/metrics", headers=engineer)).status_code == 403
    assert "GET /admin/metrics" in await _denials(session)

    hidden = Document(
        title="hidden",
        filename="h.pdf",
        mime="application/pdf",
        doc_type="policy",
        acl_group="hr-confidential",
    )
    session.add(hidden)
    await session.commit()
    try:
        response = await client.get(f"/documents/{hidden.id}/pages/1", headers=engineer)
        assert response.status_code == 404
        assert f"document_id={hidden.id}" in await _denials(session)
    finally:
        await session.delete(hidden)
        await session.commit()


async def test_public_demo_upload_limits(
    client: AsyncClient, offline_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engineer = await _auth(client, "an.nguyen")
    form = {"doc_type": "note", "acl_group": "all-staff"}
    files = {"file": ("two.pdf", _pdf(2), "application/pdf")}

    async def upload() -> int:
        return (await client.post("/documents", headers=engineer, data=form, files=files)).status_code

    _env(monkeypatch, PUBLIC_DEMO="true", DEMO_MAX_UPLOAD_MB="0")
    assert await upload() == 413
    _env(monkeypatch, DEMO_MAX_UPLOAD_MB="5", DEMO_MAX_PAGES="1")
    assert await upload() == 422
    _env(monkeypatch, DEMO_MAX_PAGES="10", DEMO_MAX_UPLOADS="0")
    assert await upload() == 429


def test_alert_thresholds() -> None:
    assert crossed_percents(0, 49, 100) == []
    assert crossed_percents(49, 50, 100) == [50]
    assert crossed_percents(0, 200, 100) == [50, 80, 100]
    assert crossed_percents(80, 99, 100) == []


async def test_daily_budget_counts_and_blocks_runs(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    session: AsyncSession,
    usage: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await record_usage(session, 10)  # budget off: nothing is written
    assert (await session.execute(select(LlmUsage))).first() is None

    _env(monkeypatch, DAILY_TOKEN_BUDGET="100")
    await record_usage(session, 60)
    assert not await daily_budget_spent(session)
    await record_usage(session, 40)
    await session.commit()
    assert await daily_budget_spent(session)

    out = await _run(make_service(), users["an.nguyen"], "Công ty nghỉ Tết từ ngày nào?")
    assert out.of("run.failed") == [{"error": DAILY_BUDGET_BLOCKED}]
    assert out.run.status == "denied"
