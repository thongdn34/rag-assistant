"""Public demo mode, denied-access audit and the daily token budget (SPEC §7)."""

import asyncio
import io
import struct
import zlib
from collections.abc import AsyncIterator
from pathlib import Path

import pypdfium2 as pdfium  # pyright: ignore[reportMissingTypeStubs]
import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import DAILY_BUDGET_BLOCKED, daily_budget_spent, record_usage
from app.audit.usage import crossed_percents
from app.core.settings import get_settings
from app.ingestion import extract, pipeline
from app.models import AuditLog, Document, LlmUsage, User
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


def _pdf(pages: int, size: float = 200) -> bytes:
    """A blank PDF; different `size` values give different bytes (documents dedupe on their hash)."""
    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(size, size)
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


async def _drop_uploads(session: AsyncSession) -> None:
    """Delete what non-admins uploaded (the demo cap counts it, and the test database is shared)."""
    guests = select(User.id).where(User.role != "admin")
    await session.execute(delete(Document).where(Document.uploaded_by.in_(guests)))
    await session.commit()


@pytest.fixture
async def no_uploads(session: AsyncSession, seeded: None) -> AsyncIterator[None]:
    await _drop_uploads(session)
    yield
    await _drop_uploads(session)


async def test_concurrent_uploads_cannot_pass_the_cap(
    client: AsyncClient,
    session: AsyncSession,
    offline_env: Path,
    no_uploads: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineer = await _auth(client, "an.nguyen")
    _env(monkeypatch, PUBLIC_DEMO="true", DEMO_MAX_UPLOADS="2")
    form = {"doc_type": "note", "acl_group": "all-staff"}

    async def upload(size: int) -> int:
        files = {"file": ("note.pdf", _pdf(1, size), "application/pdf")}
        return (await client.post("/documents", headers=engineer, data=form, files=files)).status_code

    codes = await asyncio.gather(*(upload(300 + n) for n in range(6)))
    assert sorted(codes) == [202, 202, 429, 429, 429, 429], codes


async def test_stored_file_is_returned_at_the_cap(
    client: AsyncClient,
    offline_env: Path,
    no_uploads: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The blank page must ingest without Tesseract: a `failed` document is re-processed on re-upload.
    async def parsed_here(path: Path, image_dir: Path) -> list[extract.PageContent]:
        await asyncio.to_thread(image_dir.mkdir, parents=True, exist_ok=True)
        return extract.extract_pdf_pages(
            path,
            ocr=lambda images: [("Biên bản thử nghiệm của bản demo MHC", 0.9) for _ in images],
            image_dir=image_dir,
        )

    monkeypatch.setattr(pipeline, "extract_pages", parsed_here)
    engineer = await _auth(client, "an.nguyen")
    _env(monkeypatch, PUBLIC_DEMO="true", DEMO_MAX_UPLOADS="1")
    form = {"doc_type": "note", "acl_group": "project-MHC-A", "project_code": "MHC-A"}
    files = {"file": ("note.pdf", _pdf(1, 410), "application/pdf")}
    first = await client.post("/documents", headers=engineer, data=form, files=files)
    assert first.status_code == 202

    again = await client.post("/documents", headers=engineer, data=form, files=files)
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"]
    extracted = await client.post(
        "/extract/acceptance-record", headers=engineer, data={"project_code": "MHC-A"}, files=files
    )
    assert extracted.status_code != 429, extracted.text

    other = {"file": ("other.pdf", _pdf(1, 411), "application/pdf")}
    assert (await client.post("/documents", headers=engineer, data=form, files=other)).status_code == 429
    assert (
        await client.post(
            "/extract/acceptance-record", headers=engineer, data={"project_code": "MHC-A"}, files=other
        )
    ).status_code == 429


async def test_refused_upload_scopes_are_audited(
    client: AsyncClient, session: AsyncSession, offline_env: Path
) -> None:
    engineer = await _auth(client, "an.nguyen")
    files = {"file": ("a.pdf", _pdf(1), "application/pdf")}
    for data in (
        {"doc_type": "note", "acl_group": "all-staff", "project_code": "MHC-B"},
        {"doc_type": "note", "acl_group": "hr-confidential"},
    ):
        assert (await client.post("/documents", headers=engineer, data=data, files=files)).status_code == 403
    response = await client.post(
        "/extract/acceptance-record", headers=engineer, data={"project_code": "MHC-B"}, files=files
    )
    assert response.status_code == 403

    denials = await _denials(session)
    assert "upload project_code=MHC-B" in denials and "upload acl_group=hr-confidential" in denials
    refused = await session.execute(
        select(AuditLog.args_redacted).where(
            AuditLog.event == "tool_denied", AuditLog.tool == "extract.acceptance_record"
        )
    )
    assert {"project_code": "MHC-B"} in list(refused.scalars())


async def test_oversized_images_and_titles_are_refused(client: AsyncClient, offline_env: Path) -> None:
    engineer = await _auth(client, "an.nguyen")
    header = struct.pack(">IIBBBBB", 9000, 9000, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        for kind, data in ((b"IHDR", header), (b"IDAT", b""), (b"IEND", b""))
    )
    huge = {"file": ("huge.png", png, "image/png")}
    form = {"doc_type": "note", "acl_group": "all-staff"}
    assert (await client.post("/documents", headers=engineer, data=form, files=huge)).status_code == 422
    assert (await client.post("/extract/acceptance-record", headers=engineer, files=huge)).status_code == 422

    files = {"file": ("a.pdf", _pdf(1), "application/pdf")}
    long_title = {**form, "title": "x" * 301}
    assert (
        await client.post("/documents", headers=engineer, data=long_title, files=files)
    ).status_code == 422


@pytest.mark.parametrize("username", ["an.nguyen", "minh.le"])
async def test_a_nul_byte_in_the_project_code_is_not_a_server_error(
    username: str,
    client: AsyncClient,
    session: AsyncSession,
    offline_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await _auth(client, username)
    files = {"file": ("a.pdf", _pdf(1), "application/pdf")}
    project = "MHC\x00B"
    expected = 403 if username == "an.nguyen" else 422  # the admin may reach any project: bad input
    form = {"doc_type": "note", "acl_group": "all-staff", "project_code": project}
    response = await client.post("/documents", headers=headers, data=form, files=files)
    assert response.status_code == expected, response.text
    response = await client.post(
        "/extract/acceptance-record", headers=headers, data={"project_code": project}, files=files
    )
    assert response.status_code == expected, response.text
    if username == "an.nguyen":
        assert "upload project_code=MHCB" in await _denials(session)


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
