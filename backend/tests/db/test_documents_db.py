"""Ingestion, hybrid search ACL and the documents API against Postgres (hash embeddings, offline).

The text-layer seed PDFs are ingested on any host. The scanned spec needs the `tesseract` binary
(present in the api image); those tests skip elsewhere.
"""

import io
import shutil
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import AsyncClient
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import load_user_context
from app.core.settings import get_settings
from app.embeddings import EmbeddingKind, Embeddings, HashEmbeddings
from app.ingestion import fail_interrupted_documents, ingest_document
from app.models import AuditLog, Chunk, Document, DocumentPage, User
from app.policy import UserContext
from app.search import hybrid_search
from scripts.seed import seed_documents

HAS_TESSERACT = shutil.which("tesseract") is not None
needs_tesseract = pytest.mark.skipif(
    not HAS_TESSERACT, reason="tesseract binary not installed on this host (OCR tests run in the api image)"
)

SPEC_SCAN = "spec-mhc-a-concrete-foundation-scan.pdf"
REBAR = "method-statement-rebar.pdf"
LEAVE = "hr-leave-policy.pdf"
SALARY = "hr-salary-policy.pdf"
SAFETY_B = "safety-plan-mhc-b.pdf"
TEXT_DOCS = {REBAR, LEAVE, SALARY, SAFETY_B}


@pytest.fixture(autouse=True)
def _offline_env(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> None:
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("EMBEDDINGS_PROVIDER", "hash")
    get_settings.cache_clear()


@pytest.fixture
async def docs(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None
) -> AsyncIterator[dict[str, Document]]:
    wanted = TEXT_DOCS | ({SPEC_SCAN} if HAS_TESSERACT else set())
    async with sessionmaker() as s:
        rows = await seed_documents(s, only=wanted, embeddings=HashEmbeddings())
    by_file = {doc.filename: doc for doc in rows}
    assert set(by_file) == wanted
    yield by_file


async def _ctx(session: AsyncSession, username: str) -> UserContext:
    user_id = (await session.execute(select(User.id).where(User.username == username))).scalar_one()
    ctx = await load_user_context(session, user_id)
    assert ctx is not None
    return ctx


async def _search(session: AsyncSession, ctx: UserContext, query: str, **kwargs: str) -> list[uuid.UUID]:
    hits = await hybrid_search(session, ctx, query, embeddings=HashEmbeddings(), k=20, **kwargs)
    await session.rollback()
    return [hit.document_id for hit in hits]


def _pdf_bytes(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=A4, invariant=1)
    y = 800
    for line in lines:
        pdf.drawString(60, y, line)
        y -= 18
    pdf.showPage()
    pdf.save()
    return buf.getvalue()


# --- ingestion ----------------------------------------------------------------------------------


async def test_ingestion_writes_pages_chunks_and_images(
    docs: dict[str, Document], session: AsyncSession, data_dir: Path
) -> None:
    rebar = docs[REBAR]
    assert (rebar.status, rebar.page_count, rebar.ocr_used, rebar.error) == ("ready", 5, False, None)
    assert rebar.sha256 is not None and len(rebar.sha256) == 64
    assert (data_dir / "uploads" / str(rebar.id) / REBAR).is_file()
    pages = (
        (await session.execute(select(DocumentPage).where(DocumentPage.document_id == rebar.id)))
        .scalars()
        .all()
    )
    assert sorted(p.page_no for p in pages) == [1, 2, 3, 4, 5]
    for page in pages:
        assert page.image_path == f"pages/{rebar.id}/{page.page_no}.png"
        assert (data_dir / str(page.image_path)).read_bytes().startswith(b"\x89PNG")
        assert page.ocr_confidence is None
    chunks = (await session.execute(select(Chunk).where(Chunk.document_id == rebar.id))).scalars().all()
    assert chunks and {c.page_no for c in chunks} == {1, 2, 3, 4, 5}
    assert sorted(c.ord for c in chunks) == list(range(len(chunks)))
    assert all(len(c.text) <= 1800 for c in chunks)


async def test_reingest_is_idempotent(
    docs: dict[str, Document], sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with sessionmaker() as s:
        before = (await s.execute(select(func.count()).select_from(Chunk))).scalar_one()
        again = await seed_documents(s, only=TEXT_DOCS, embeddings=HashEmbeddings())
        after = (await s.execute(select(func.count()).select_from(Chunk))).scalar_one()
        doc_count = (
            await s.execute(
                select(func.count()).select_from(Document).where(Document.filename.in_(TEXT_DOCS))
            )
        ).scalar_one()
    assert {d.id for d in again} == {docs[f].id for f in TEXT_DOCS}
    assert before == after
    assert doc_count == len(TEXT_DOCS)


class _BrokenEmbeddings:
    dim = 1024

    async def embed(self, texts: list[str], kind: EmbeddingKind) -> list[list[float]]:
        raise RuntimeError("embedder exploded")


async def test_failed_ingestion_is_recorded_then_retried(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None, tmp_path: Path
) -> None:
    path = tmp_path / "bien-ban-hop.pdf"
    path.write_bytes(
        _pdf_bytes(["Bien ban hop giao ban tuan 50, cong truong MHC-A.", "Noi dung: tien do mong."])
    )

    async def ingest(s: AsyncSession, embeddings: Embeddings) -> Document:
        return await ingest_document(
            s,
            file_path=path,
            title="Biên bản họp giao ban",
            filename=path.name,
            mime="application/pdf",
            project_code="MHC-A",
            doc_type="minutes",
            acl_group="project-MHC-A",
            uploaded_by=None,
            embeddings=embeddings,
        )

    async with sessionmaker() as s:
        failed = await ingest(s, _BrokenEmbeddings())
        assert failed.status == "failed"
        assert failed.error is not None and "embedder exploded" in failed.error
        pages = (
            await s.execute(
                select(func.count()).select_from(DocumentPage).where(DocumentPage.document_id == failed.id)
            )
        ).scalar_one()
        assert pages == 0  # pages/chunks are written with the `ready` flip, never half-way

    async with sessionmaker() as s:
        retried = await ingest(s, HashEmbeddings())
        assert retried.id == failed.id
        assert (retried.status, retried.error, retried.page_count) == ("ready", None, 1)


# --- search ACL ---------------------------------------------------------------------------------


async def test_engineer_search_respects_acl(docs: dict[str, Document], session: AsyncSession) -> None:
    engineer = await _ctx(session, "an.nguyen")
    forbidden = {docs[SALARY].id, docs[SAFETY_B].id}
    seen: set[uuid.UUID] = set()
    for query in ("cốt thép nối buộc", "lương phụ cấp", "an toàn lao động giàn giáo", "nghỉ phép năm"):
        seen |= set(await _search(session, engineer, query))
    assert docs[REBAR].id in seen and docs[LEAVE].id in seen
    assert not seen & forbidden

    hits = await hybrid_search(session, engineer, "biện pháp thi công cốt thép", embeddings=HashEmbeddings())
    await session.rollback()
    assert hits and hits[0].document_id == docs[REBAR].id
    top = hits[0]
    assert top.title == "Biện pháp thi công cốt thép – Dự án MHC-A"
    assert top.vector_rank is not None and top.score > 0 and top.snippet
    assert len(top.snippet) <= 302


async def test_hr_search_never_returns_project_documents(
    docs: dict[str, Document], session: AsyncSession
) -> None:
    hr = await _ctx(session, "lan.tran")
    seen: set[uuid.UUID] = set()
    for query in ("cốt thép", "an toàn lao động", "lương phụ cấp", "bê tông móng nghiệm thu"):
        seen |= set(await _search(session, hr, query))
    assert docs[SALARY].id in seen
    project_docs = {d.id for d in docs.values() if d.project_code is not None}
    assert not seen & project_docs


async def test_admin_sees_everything_and_filters_apply(
    docs: dict[str, Document], session: AsyncSession
) -> None:
    admin = await _ctx(session, "minh.le")
    seen: set[uuid.UUID] = set()
    for query in (
        "cốt thép",
        "an toàn lao động",
        "lương phụ cấp",
        "nghỉ phép năm",
        "bê tông móng nghiệm thu",
    ):
        seen |= set(await _search(session, admin, query))
    assert {d.id for d in docs.values()} <= seen

    only_b = await _search(session, admin, "an toàn cốt thép", project_code="MHC-B")
    assert only_b and set(only_b) == {docs[SAFETY_B].id}
    policies = await _search(session, admin, "lương nghỉ phép", doc_type="policy")
    assert set(policies) <= {docs[LEAVE].id, docs[SALARY].id} and policies


@needs_tesseract
async def test_scanned_spec_is_ocrd_and_found_by_engineer(
    docs: dict[str, Document], session: AsyncSession
) -> None:
    spec = docs[SPEC_SCAN]
    assert (spec.status, spec.page_count, spec.ocr_used) == ("ready", 8, True)
    page7 = await session.get(DocumentPage, (spec.id, 7))
    assert page7 is not None and page7.ocr_confidence is not None and 0.5 < page7.ocr_confidence <= 1
    assert "nghiệm thu" in page7.text.lower()

    engineer = await _ctx(session, "an.nguyen")
    hits = await hybrid_search(
        session, engineer, "tiêu chí nghiệm thu bê tông móng", embeddings=HashEmbeddings(), k=8
    )
    await session.rollback()
    assert any(h.document_id == spec.id and h.page_no == 7 for h in hits[:3])

    hr = await _ctx(session, "lan.tran")
    assert spec.id not in await _search(session, hr, "tiêu chí nghiệm thu bê tông móng")


# --- API ----------------------------------------------------------------------------------------


async def _auth(client: AsyncClient, username: str) -> dict[str, str]:
    response = await client.post("/auth/demo-login", json={"username": username})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


async def test_documents_api_reads_are_acl_filtered(client: AsyncClient, docs: dict[str, Document]) -> None:
    engineer = await _auth(client, "an.nguyen")
    hr = await _auth(client, "lan.tran")

    listed = await client.get("/documents", headers=engineer)
    assert listed.status_code == 200
    ids = {item["id"] for item in listed.json()}
    assert {str(docs[REBAR].id), str(docs[LEAVE].id)} <= ids
    assert not {str(docs[SALARY].id), str(docs[SAFETY_B].id)} & ids
    item = next(i for i in listed.json() if i["id"] == str(docs[REBAR].id))
    assert set(item) == set(
        [
            "id",
            "title",
            "project_code",
            "doc_type",
            "acl_group",
            "page_count",
            "ocr_used",
            "status",
            "error",
            "created_at",
        ]
    )
    assert item["error"] is None

    hr_ids = {item["id"] for item in (await client.get("/documents", headers=hr)).json()}
    assert str(docs[SALARY].id) in hr_ids and str(docs[REBAR].id) not in hr_ids

    rebar = docs[REBAR].id
    detail = await client.get(f"/documents/{rebar}", headers=engineer)
    assert detail.status_code == 200 and detail.json()["filename"] == REBAR
    page = await client.get(f"/documents/{rebar}/pages/2", headers=engineer)
    assert page.status_code == 200
    assert page.json()["page_no"] == 2 and page.json()["ocr_confidence"] is None and page.json()["text"]
    image = await client.get(f"/documents/{rebar}/pages/2/image", headers=engineer)
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    assert image.content.startswith(b"\x89PNG")
    # No browser may show it again without asking: the next person at it may not be allowed to.
    assert image.headers["cache-control"] == "no-store"
    assert (await client.get(f"/documents/{rebar}/pages/99", headers=engineer)).status_code == 404

    for path in ("", "/pages/1", "/pages/1/image"):
        assert (await client.get(f"/documents/{docs[SALARY].id}{path}", headers=engineer)).status_code == 404
        assert (await client.get(f"/documents/{rebar}{path}", headers=hr)).status_code == 404
    assert (await client.get(f"/documents/{uuid.uuid4()}", headers=engineer)).status_code == 404
    assert (await client.get("/documents")).status_code == 401


async def test_upload_flow(
    client: AsyncClient, docs: dict[str, Document], session: AsyncSession, data_dir: Path
) -> None:
    engineer = await _auth(client, "an.nguyen")
    pdf = _pdf_bytes(
        ["Nhat ky cong truong MHC-A ngay 10/12/2026.", "Do be tong dai coc truc 5, khoi luong 42 m3."]
    )
    form = {"doc_type": "site_diary", "acl_group": "project-MHC-A", "project_code": "MHC-A"}
    files = {"file": ("nhat-ky.pdf", pdf, "application/pdf")}

    response = await client.post("/documents", headers=engineer, data=form, files=files)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["title"] == "nhat-ky" and body["status"] == "processing" and body["mime"] == "application/pdf"
    # ASGITransport runs the background task before returning.
    processed = await client.get(f"/documents/{body['id']}", headers=engineer)
    assert processed.json()["status"] == "ready" and processed.json()["page_count"] == 1
    assert (data_dir / "uploads" / body["id"] / "nhat-ky.pdf").read_bytes() == pdf

    duplicate = await client.post("/documents", headers=engineer, data=form, files=files)
    assert duplicate.status_code == 200 and duplicate.json()["id"] == body["id"]

    audit = (
        (await session.execute(select(AuditLog).where(AuditLog.event == "upload").order_by(AuditLog.ts)))
        .scalars()
        .all()
    )
    assert any(row.detail == f"document_id={body['id']}" for row in audit)

    # Permission checks on the chosen ACL group / project.
    for bad_form in (
        {"doc_type": "policy", "acl_group": "hr-confidential"},
        {"doc_type": "plan", "acl_group": "project-MHC-B", "project_code": "MHC-B"},
        {"doc_type": "plan", "acl_group": "all-staff", "project_code": "MHC-B"},
    ):
        denied = await client.post("/documents", headers=engineer, data=bad_form, files=files)
        assert denied.status_code == 403, bad_form

    # Same bytes as a document the uploader cannot read → an ordinary new upload, nothing revealed.
    salary_bytes = (get_settings().seed_dir / SALARY).read_bytes()
    own_copy = await client.post(
        "/documents",
        headers=engineer,
        data={"doc_type": "policy", "acl_group": "all-staff"},
        files={"file": ("x.pdf", salary_bytes, "application/pdf")},
    )
    assert own_copy.status_code == 202, own_copy.text
    assert own_copy.json()["id"] != str(docs[SALARY].id)
    assert str(docs[SALARY].id) not in own_copy.text
    await session.execute(delete(Document).where(Document.id == uuid.UUID(own_copy.json()["id"])))
    await session.commit()

    bad_type = await client.post(
        "/documents",
        headers=engineer,
        data={"doc_type": "note", "acl_group": "all-staff"},
        files={"file": ("x.txt", b"just text, not a pdf", "application/pdf")},
    )
    assert bad_type.status_code == 415
    bad_acl = await client.post(
        "/documents", headers=engineer, data={"doc_type": "note", "acl_group": "everyone"}, files=files
    )
    assert bad_acl.status_code == 422


async def test_an_admin_upload_takes_over_a_copy_somebody_else_stored_first(
    client: AsyncClient, docs: dict[str, Document], session: AsyncSession
) -> None:
    engineer, admin = await _auth(client, "an.nguyen"), await _auth(client, "minh.le")
    pdf = _pdf_bytes(["Mau hop dong thau phu son ba, ban sua doi nam 2027."])
    files = {"file": ("mau.pdf", pdf, "application/pdf")}
    first = await client.post(
        "/documents",
        headers=engineer,
        data={"title": "nhap", "doc_type": "other", "acl_group": "all-staff"},
        files=files,
    )
    assert first.status_code == 202, first.text
    published_in_between = datetime.now(UTC)

    form = {"title": "Mẫu hợp đồng thầu phụ 2027", "doc_type": "contract_template", "acl_group": "all-staff"}
    again = await client.post("/documents", headers=admin, data=form, files=files)
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"]
    assert (again.json()["title"], again.json()["doc_type"]) == (form["title"], "contract_template")
    stored = await session.get(Document, uuid.UUID(first.json()["id"]))
    assert stored is not None
    admin_id = await session.scalar(select(User.id).where(User.username == "minh.le"))
    assert stored.uploaded_by == admin_id
    [row] = (await session.scalars(select(AuditLog).where(AuditLog.event == "admin_action"))).all()
    assert row.user_id == admin_id and row.detail is not None and str(stored.id) in row.detail
    # It counts as uploaded now: a template the admin published in between does not outrank it.
    assert stored.created_at > published_in_between

    # A non-admin re-uploading changes nothing, and neither does an admin's copy of an admin's document.
    await client.post("/documents", headers=engineer, data={**form, "title": "khác"}, files=files)
    await client.post("/documents", headers=admin, data={**form, "title": "khác"}, files=files)
    await session.refresh(stored)
    assert (stored.title, stored.uploaded_by) == (form["title"], admin_id)


async def test_an_admin_template_is_not_answered_with_a_copy_from_another_scope(
    client: AsyncClient, docs: dict[str, Document], session: AsyncSession
) -> None:
    engineer, admin = await _auth(client, "an.nguyen"), await _auth(client, "minh.le")
    pdf = _pdf_bytes(["Mau hop dong thau phu son ba, ban rieng cua du an."])
    files = {"file": ("mau.pdf", pdf, "application/pdf")}
    project = {"doc_type": "other", "acl_group": "project-MHC-A", "project_code": "MHC-A"}
    first = await client.post("/documents", headers=engineer, data=project, files=files)
    assert first.status_code == 202, first.text

    form = {"doc_type": "contract_template", "acl_group": "all-staff"}
    own = await client.post("/documents", headers=admin, data=form, files=files)
    assert own.status_code == 202, own.text
    assert own.json()["id"] != first.json()["id"] and own.json()["acl_group"] == "all-staff"


async def test_login_is_rate_limited(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RATE_LIMIT_LOGIN", "2")
    get_settings.cache_clear()
    for _ in range(2):
        assert (await client.post("/auth/demo-login", json={"username": "an.nguyen"})).status_code == 200
    blocked = await client.post("/auth/demo-login", json={"username": "an.nguyen"})
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0


async def test_interrupted_documents_become_retryable(seeded: None, session: AsyncSession) -> None:
    stuck = Document(
        title="stuck",
        filename="stuck.pdf",
        mime="application/pdf",
        sha256="0" * 64,
        doc_type="note",
        acl_group="all-staff",
        status="processing",
    )
    session.add(stuck)
    await session.commit()
    assert await fail_interrupted_documents(session) >= 1
    await session.refresh(stuck)
    assert stuck.status == "failed" and stuck.error is not None
    await session.execute(delete(Document).where(Document.id == stuck.id))
    await session.commit()
