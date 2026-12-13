"""What a caller can send with an upload or a message (SPEC §7): NUL characters, files that cannot be read,
and retries of those in a public demo. No database error, no stray files, reasons in Vietnamese."""

import sys
import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.service import AgentService
from app.api.chat import ApprovalDecision, FeedbackIn, RunCreate
from app.core.settings import get_settings
from app.ingestion import PageContent, pipeline, register_document, safe_filename, sandbox
from app.models import Document
from tests.db.agent_harness import _auth  # pyright: ignore[reportPrivateUsage]
from tests.test_extract_limits import _pdf_with_images  # pyright: ignore[reportPrivateUsage]

FORM = {"doc_type": "note", "acl_group": "all-staff"}


def _broken_pdf() -> bytes:
    """Bytes of their own for every test: documents dedupe on their hash."""
    return b"%PDF-1.7\nnot a pdf " + uuid.uuid4().hex.encode()


def _upload_folders(data_dir: Path) -> set[str]:
    return {p.name for p in (data_dir / "uploads").glob("*")}


def test_nul_is_removed_from_request_bodies() -> None:
    assert RunCreate.model_validate({"message": "xin chào \x00 bạn"}).message == "xin chào  bạn"
    decision = {"approval_id": "a", "approve": True, "comment": "không\x00 gửi"}
    assert ApprovalDecision.model_validate(decision).comment == "không gửi"
    assert FeedbackIn.model_validate({"rating": "down", "comment": "sai\x00"}).comment == "sai"
    with pytest.raises(ValueError, match="at least 1 character"):
        RunCreate.model_validate({"message": "\x00"})


def test_lone_surrogates_are_removed_from_request_bodies() -> None:
    assert RunCreate.model_validate({"message": "chào \ud800 bạn 😀"}).message == "chào  bạn 😀"
    decision = {"approval_id": "a", "approve": True, "comment": "không\udfff gửi"}
    assert ApprovalDecision.model_validate(decision).comment == "không gửi"


async def test_lone_surrogates_in_a_json_body_are_not_a_server_error(
    api: tuple[AsyncClient, AgentService],
) -> None:
    client = api[0]
    json_body = {"content-type": "application/json"}
    content = '{"username": "an.nguyen\\ud800"}'  # valid JSON that is not valid text
    login = await client.post("/auth/demo-login", content=content, headers=json_body)
    assert login.status_code == 200, login.text
    engineer = await _auth(client, "an.nguyen")
    run = await client.post("/chat/runs", content='{"message": "\\ud800"}', headers={**engineer, **json_body})
    assert run.status_code == 422, run.text


@pytest.mark.parametrize("depth", [200, 1000, 5000])
async def test_a_deeply_nested_json_body_is_not_a_server_error(client: AsyncClient, depth: int) -> None:
    deep = "[" * depth + "]" * depth
    for content, expected in (
        (f'{{"username": "an.nguyen", "x": {deep}}}', 200),  # an ignored key
        (f'{{"username": {deep}}}', 422),  # the refusal quotes the value back
        (f'{{"x": {deep}}}', 422),  # and here the whole body
    ):
        response = await client.post(
            "/auth/demo-login", content=content, headers={"content-type": "application/json"}
        )
        assert response.status_code == expected, response.text[:200]


@pytest.mark.parametrize("filename", ["ệ" * 100 + ".pdf", "a." + "ệ" * 150, "😀" * 80 + ".jpeg"])
def test_a_long_filename_fits_the_file_system(tmp_path: Path, filename: str) -> None:
    name = safe_filename(filename)
    assert len(name.encode()) <= 200 and name.startswith(filename[:1])
    assert Path(name).suffix == Path(filename).suffix or len(Path(filename).suffix.encode()) > 20
    (tmp_path / name).write_bytes(b"x")  # Linux allows 255 bytes, not characters


async def test_nul_in_login_and_admin_filters_is_not_a_server_error(client: AsyncClient) -> None:
    login = await client.post("/auth/demo-login", json={"username": "an.nguyen\x00"})
    assert login.status_code == 200, login.text
    admin = await _auth(client, "minh.le")
    for path in ("/admin/audit?user=a%00&tool=b%00&event=c%00", "/admin/runs?user=a%00"):
        assert (await client.get(path, headers=admin)).status_code == 200, path


async def test_control_characters_in_a_title_are_removed(
    client: AsyncClient, session: AsyncSession, offline_env: Path
) -> None:
    engineer = await _auth(client, "an.nguyen")
    files = {"file": ("a.pdf", _broken_pdf(), "application/pdf")}
    data = {**FORM, "title": "ab\x00cd\x07\nef"}
    response = await client.post("/documents", headers=engineer, data=data, files=files)
    assert response.status_code == 202, response.text
    assert response.json()["title"] == "abcd ef"
    files = {"file": ("b.pdf", _broken_pdf(), "application/pdf")}
    only_control = {**FORM, "title": "\x00\x00"}
    response = await client.post("/documents", headers=engineer, data=only_control, files=files)
    assert response.status_code == 202 and response.json()["title"] == "b", response.text


async def test_a_failed_commit_leaves_no_uploaded_file(
    sessionmaker: async_sessionmaker[AsyncSession],
    offline_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "a.pdf"
    path.write_bytes(_broken_pdf())
    before = _upload_folders(offline_env)

    async def register(session: AsyncSession) -> pipeline.Registration:
        return await register_document(
            session,
            file_path=path,
            title="a",
            filename="a.pdf",
            mime="application/pdf",
            project_code=None,
            doc_type="note",
            acl_group="all-staff",
            uploaded_by=None,
        )

    async def lost() -> None:
        raise ConnectionError("database went away")

    async with sessionmaker() as s:
        monkeypatch.setattr(s, "commit", lost)
        with pytest.raises(ConnectionError):
            await register(s)
    assert _upload_folders(offline_env) == before

    # The file of an already stored (failed) document is kept: its row still points at it.
    async with sessionmaker() as s:
        document = (await register(s)).document
        document.status = "failed"
        await s.commit()
    async with sessionmaker() as s:
        monkeypatch.setattr(s, "commit", lost)
        with pytest.raises(ConnectionError):
            await register(s)
    assert pipeline.original_path(document).is_file()


async def test_an_unreadable_file_says_why_in_vietnamese(
    client: AsyncClient, offline_env: Path, tmp_path: Path
) -> None:
    engineer = await _auth(client, "an.nguyen")
    large = _pdf_with_images(tmp_path / "large.pdf", [(30000, 30000)]).read_bytes()
    for content, reason in ((_broken_pdf(), sandbox.UNREADABLE), (large, sandbox.IMAGE_TOO_LARGE)):
        files = {"file": ("a.pdf", content, "application/pdf")}
        created = await client.post("/documents", headers=engineer, data=FORM, files=files)
        assert created.status_code == 202, created.text
        stored = (await client.get(f"/documents/{created.json()['id']}", headers=engineer)).json()
        assert (stored["status"], stored["error"]) == ("failed", reason)
    files = {"file": ("b.pdf", large + b"%" + uuid.uuid4().hex.encode(), "application/pdf")}
    extracted = await client.post("/extract/acceptance-record", headers=engineer, files=files)
    assert extracted.status_code == 422 and extracted.json()["detail"] == sandbox.IMAGE_TOO_LARGE


async def test_a_public_demo_does_not_reparse_a_file_that_cannot_be_read(
    client: AsyncClient,
    session: AsyncSession,
    offline_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parsed: list[Path] = []
    real = pipeline.extract_pages

    async def counting(path: Path, image_dir: Path) -> list[PageContent]:
        parsed.append(path)
        return await real(path, image_dir)

    monkeypatch.setattr(pipeline, "extract_pages", counting)
    engineer = await _auth(client, "an.nguyen")
    monkeypatch.setenv("PUBLIC_DEMO", "true")
    monkeypatch.setenv("DEMO_MAX_UPLOADS", "1000")
    get_settings.cache_clear()
    # A public demo counts the pages first, so this file has to open and then fail while it is read.
    large = _pdf_with_images(tmp_path / "large.pdf", [(30000, 30000)]).read_bytes()
    files = {"file": ("a.pdf", large + b"%" + uuid.uuid4().hex.encode(), "application/pdf")}
    first = await client.post("/documents", headers=engineer, data=FORM, files=files)
    assert first.status_code == 202, first.text
    again = await client.post("/documents", headers=engineer, data=FORM, files=files)
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"], again.text
    assert again.json()["status"] == "failed" and len(parsed) == 1

    # A failure that is not the file's fault (restart, embedder down) can still be retried.
    row = (await session.execute(select(Document).where(Document.id == first.json()["id"]))).scalar_one()
    row.error = "Interrupted: the server stopped while processing the file."
    await session.commit()
    retried = await client.post("/documents", headers=engineer, data=FORM, files=files)
    assert retried.status_code == 202 and len(parsed) == 2


@pytest.mark.parametrize("number", ["NaN", "1e400", "-Infinity"])
async def test_a_number_that_is_not_finite_is_not_a_server_error(
    api: tuple[AsyncClient, AgentService], number: str
) -> None:
    login = await api[0].post(
        "/auth/demo-login",
        content=f'{{"username": {number}}}',
        headers={"content-type": "application/json"},
    )
    assert login.status_code == 422, login.text


def test_a_full_disk_is_not_blamed_on_the_file() -> None:
    message = pipeline._error_message(OSError(28, "No space left on device", "/data/pages/1.png"))  # pyright: ignore[reportPrivateUsage]
    assert message == sandbox.SYSTEM_FAILURE


async def test_a_public_demo_does_not_blame_the_file_when_counting_pages_fails(
    api: tuple[AsyncClient, AgentService], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = api[0]
    engineer = await _auth(client, "an.nguyen")
    monkeypatch.setattr(get_settings(), "public_demo", True)
    monkeypatch.setattr(sandbox, "_command", lambda *_: [sys.executable, "-c", "raise SystemExit(1)"])
    files = {"file": ("a.pdf", _broken_pdf(), "application/pdf")}
    answer = await client.post("/documents", data=FORM, files=files, headers=engineer)
    assert (answer.status_code, answer.json()["detail"]) == (503, sandbox.SYSTEM_FAILURE), answer.text
