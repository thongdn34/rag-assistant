"""Acceptance-record extraction (mock LLM) and the `/extract` REST endpoints.

Host runs use the text-layer originals of the seed scans (`data/seed/originals/`); the scanned PDFs
themselves need Tesseract (api image) and skip elsewhere.
"""

import json
import shutil
import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.settings import get_settings
from app.embeddings import HashEmbeddings
from app.extraction.mock import UNKNOWN_DOCUMENT_ISSUE
from app.extraction.schema import AcceptanceRecord
from app.extraction.service import extract_acceptance_record
from app.ingestion import ingest_document
from app.models import AcceptanceRecord as AcceptanceRecordRow
from app.models import AuditLog, Document, User
from scripts.seed import seed_documents
from tests.db.conftest import user_context

HAS_TESSERACT = shutil.which("tesseract") is not None
needs_tesseract = pytest.mark.skipif(
    not HAS_TESSERACT, reason="tesseract binary not installed on this host (OCR tests run in the api image)"
)
RECORDS = ("001", "002", "003")


def _seed(path: str) -> Path:
    return get_settings().seed_dir / path


def _truth(number: str) -> AcceptanceRecord:
    return AcceptanceRecord.model_validate_json(
        _seed(f"acceptance/bbnt-mhc-a-{number}.json").read_text("utf-8")
    )


async def _ingest(sessionmaker: async_sessionmaker[AsyncSession], path: Path) -> Document:
    async with sessionmaker() as s:
        admin_id = (await s.execute(select(User.id).where(User.username == "minh.le"))).scalar_one()
        doc = await ingest_document(
            s,
            file_path=path,
            title=path.stem,
            filename=path.name,
            mime="application/pdf",
            project_code="MHC-A",
            doc_type="acceptance_record",
            acl_group="project-MHC-A",
            uploaded_by=admin_id,
            embeddings=HashEmbeddings(),
        )
    assert doc.status == "ready", doc.error
    return doc


async def _login(client: AsyncClient, username: str) -> dict[str, str]:
    response = await client.post("/auth/demo-login", json={"username": username})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['token']}"}


# --- service ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("number", RECORDS)
async def test_mock_extraction_returns_ground_truth_for_seed_records(
    number: str, sessionmaker: async_sessionmaker[AsyncSession], seeded: None, offline_env: Path
) -> None:
    doc = await _ingest(sessionmaker, _seed(f"originals/bbnt-mhc-a-{number}.pdf"))
    async with sessionmaker() as s:
        ctx = await user_context(s, "an.nguyen")
        result = await extract_acceptance_record(s, ctx, doc.id)
    assert AcceptanceRecord.model_validate(result.record.model_dump()) == _truth(number)
    expected = {name: 0.95 for name in AcceptanceRecord.model_fields}
    if number == "002":
        expected["location"] = 0.65
    # The text layer contains every value, so no post-check lowers a confidence.
    assert result.confidences == expected
    assert result.warnings == []


async def test_unknown_document_gets_low_confidence_and_warnings(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None, offline_env: Path
) -> None:
    async with sessionmaker() as s:
        [rebar] = await seed_documents(s, only={"method-statement-rebar.pdf"}, embeddings=HashEmbeddings())
        ctx = await user_context(s, "an.nguyen")
        result = await extract_acceptance_record(s, ctx, rebar.id)
    assert result.record.inspection_date is None
    assert max(result.confidences.values()) <= 0.2
    assert result.confidences["inspection_date"] == 0.0
    assert UNKNOWN_DOCUMENT_ISSUE in result.warnings
    assert any("biên bản nghiệm thu" in w for w in result.warnings)  # wrong doc_type
    assert any("mã dự án" in w for w in result.warnings)
    assert any("ngày nghiệm thu" in w for w in result.warnings)


async def test_citation_tags_are_removed_from_model_issues(
    sessionmaker: async_sessionmaker[AsyncSession],
    seeded: None,
    offline_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.extraction import mock as mock_module

    tagged = "Dòng chữ ký bị mờ [doc:00000000-0000-0000-0000-000000000000#p2]."
    monkeypatch.setattr(mock_module, "UNKNOWN_DOCUMENT_ISSUE", tagged)
    async with sessionmaker() as s:
        [rebar] = await seed_documents(s, only={"method-statement-rebar.pdf"}, embeddings=HashEmbeddings())
        ctx = await user_context(s, "an.nguyen")
        result = await extract_acceptance_record(s, ctx, rebar.id)
    assert "Dòng chữ ký bị mờ." in result.warnings


async def test_post_checks_cap_values_missing_from_the_text(
    sessionmaker: async_sessionmaker[AsyncSession],
    seeded: None,
    offline_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model answer that does not match the page text is capped at 0.6 and the project is warned."""
    from app.extraction import mock as mock_module

    doc = await _ingest(sessionmaker, _seed("originals/bbnt-mhc-a-001.pdf"))
    wrong = _truth("001").model_copy(update={"location": "Móng M9, trục Z-9", "project_code": "MHC-B"})
    monkeypatch.setattr(mock_module, "ground_truth_for", lambda _sha: wrong)
    async with sessionmaker() as s:
        ctx = await user_context(s, "an.nguyen")
        result = await extract_acceptance_record(s, ctx, doc.id)
    assert result.confidences["location"] == 0.6
    assert result.confidences["project_code"] == 0.6
    assert result.confidences["work_item"] == 0.95
    assert any("Bạn không có quyền truy cập dự án MHC-B" in w for w in result.warnings)
    assert any("khác dự án của tài liệu (MHC-A)" in w for w in result.warnings)


@needs_tesseract
@pytest.mark.parametrize("number", RECORDS)
async def test_scanned_seed_records_ocr_then_ground_truth(
    number: str, sessionmaker: async_sessionmaker[AsyncSession], seeded: None, offline_env: Path
) -> None:
    doc = await _ingest(sessionmaker, _seed(f"acceptance/bbnt-mhc-a-{number}-scan.pdf"))
    assert doc.ocr_used
    async with sessionmaker() as s:
        ctx = await user_context(s, "an.nguyen")
        result = await extract_acceptance_record(s, ctx, doc.id)
    assert AcceptanceRecord.model_validate(result.record.model_dump()) == _truth(number)
    assert all(0.0 <= value <= 0.95 for value in result.confidences.values())
    print(f"record {number}: confidences={result.confidences} warnings={result.warnings}")


# --- REST ------------------------------------------------------------------------------------------


async def test_rest_upload_extract_and_save_round_trip(
    client: AsyncClient, offline_env: Path, session: AsyncSession
) -> None:
    headers = await _login(client, "an.nguyen")
    pdf = _seed("originals/bbnt-mhc-a-003.pdf")
    response = await client.post(
        "/extract/acceptance-record",
        headers=headers,
        files={"file": (pdf.name, pdf.read_bytes(), "application/pdf")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"document_id", "record", "confidences", "warnings"}
    truth = _truth("003")
    assert AcceptanceRecord.model_validate(body["record"]) == truth
    document = await session.get(Document, uuid.UUID(body["document_id"]))
    assert document is not None
    assert (document.doc_type, document.acl_group, document.project_code, document.status) == (
        "acceptance_record",
        "project-MHC-A",
        "MHC-A",
        "ready",
    )

    # Same bytes again → the existing document, extracted again.
    again = await client.post(
        "/extract/acceptance-record",
        headers=headers,
        files={"file": (pdf.name, pdf.read_bytes(), "application/pdf")},
    )
    assert again.status_code == 200 and again.json()["document_id"] == body["document_id"]

    record = {**body["record"], "location": "Sàn tầng 3 (đã sửa)"}
    url = f"/extract/acceptance-record/{body['document_id']}/save"
    saved = await client.post(url, headers=headers, json={"record": record})
    assert saved.status_code == 200, saved.text
    assert saved.json()["created"] is True
    resaved = await client.post(url, headers=headers, json={"record": record})
    assert resaved.json() == {**saved.json(), "created": False}
    rows = (
        (
            await session.execute(
                select(AcceptanceRecordRow).where(AcceptanceRecordRow.document_id == document.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1 and rows[0].data["location"] == "Sàn tầng 3 (đã sửa)"

    audit = (
        (
            await session.execute(
                select(AuditLog).where(
                    AuditLog.tool == "project.save_acceptance_record", AuditLog.source == "api"
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(audit) == 2 and all(row.event == "tool_call" for row in audit)
    assert all(row.detail == "direct user action (no approval needed)" for row in audit)

    # Another project's code in the record → 403 (engineer only has MHC-A) and audited as a denial.
    denied = await client.post(url, headers=headers, json={"record": {**record, "project_code": "MHC-B"}})
    assert denied.status_code == 403
    # Incomplete record (no date) → 422.
    incomplete = await client.post(url, headers=headers, json={"record": {**record, "inspection_date": None}})
    assert incomplete.status_code == 422


async def test_rest_extract_denied_for_hr_and_other_projects(client: AsyncClient, offline_env: Path) -> None:
    pdf = _seed("originals/bbnt-mhc-a-001.pdf")
    files = {"file": (pdf.name, pdf.read_bytes(), "application/pdf")}
    hr = await client.post(
        "/extract/acceptance-record", headers=await _login(client, "lan.tran"), files=files
    )
    assert hr.status_code == 403
    engineer = await _login(client, "an.nguyen")
    other = await client.post(
        "/extract/acceptance-record", headers=engineer, files=files, data={"project_code": "MHC-B"}
    )
    assert other.status_code == 403
    unauthenticated = await client.post("/extract/acceptance-record", files=files)
    assert unauthenticated.status_code == 401


@needs_tesseract
async def test_rest_upload_scanned_record(client: AsyncClient, offline_env: Path) -> None:
    headers = await _login(client, "an.nguyen")
    pdf = _seed("acceptance/bbnt-mhc-a-002-scan.pdf")
    response = await client.post(
        "/extract/acceptance-record",
        headers=headers,
        files={"file": (pdf.name, pdf.read_bytes(), "application/pdf")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert AcceptanceRecord.model_validate(body["record"]) == _truth("002")
    assert body["confidences"]["location"] <= 0.65
    print("REST scan 002:", json.dumps(body, ensure_ascii=False)[:600])
