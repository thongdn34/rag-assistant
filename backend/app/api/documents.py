"""Document endpoints (SPEC §7): upload (ingested in a background task), ACL-filtered list, detail,
page text and page image.

Every read applies `app.policy` document rules; a document the caller may not read is a 404 (its
existence is not revealed). Uploads are limited to PDF/PNG/JPEG (sniffed from the bytes) up to 25 MB.
"""

import asyncio
import hashlib
import re
import tempfile
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, BinaryIO

import structlog
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import CurrentUser, DbSession, SessionFactory
from app.api.limits import limit_upload
from app.audit import record
from app.contracts.service import TEMPLATE_DOC_TYPE
from app.core.settings import get_settings
from app.core.text import one_line
from app.ingestion import (
    MAX_IMAGE_PIXELS,
    PDF_MIME,
    SUPPORTED_MIMES,
    SYSTEM_FAILURE,
    ImageTooLargeError,
    SandboxError,
    check_image_size,
    count_pdf_pages,
    process_document,
    register_document,
    resolve_data_path,
    safe_filename,
    sniff_mime,
)
from app.models import Document, DocumentPage, Meeting, Project, User
from app.policy import (
    ACL_GROUPS,
    UserContext,
    acl_denied_reason,
    can_access_project,
    can_read_acl,
    can_read_document,
    project_denied_reason,
    readable_acl_groups,
    readable_project_codes,
)

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/documents", tags=["documents"])

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MULTIPART_OVERHEAD = 64 * 1024
MAX_TITLE_CHARS = 300  # same as the upload form
_DEMO_UPLOAD_LOCK = 0x4D48_4355  # advisory lock key: one demo upload is counted and stored at a time
_DOC_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
_NOT_FOUND = "Không tìm thấy tài liệu."
TOO_LARGE = "Tệp vượt quá dung lượng cho phép (25 MB)."


class DocumentOut(BaseModel):
    id: uuid.UUID
    title: str
    project_code: str | None
    doc_type: str
    acl_group: str
    page_count: int
    ocr_used: bool
    status: str
    error: str | None
    created_at: datetime

    @classmethod
    def from_row(cls, doc: Document) -> "DocumentOut":
        return cls(
            id=doc.id,
            title=doc.title,
            project_code=doc.project_code,
            doc_type=doc.doc_type,
            acl_group=doc.acl_group,
            page_count=doc.page_count,
            ocr_used=doc.ocr_used,
            status=doc.status,
            error=doc.error,
            created_at=doc.created_at,
        )


class DocumentDetailOut(DocumentOut):
    filename: str
    mime: str

    @classmethod
    def from_row(cls, doc: Document) -> "DocumentDetailOut":
        return cls(
            **DocumentOut.from_row(doc).model_dump(),
            filename=doc.filename,
            mime=doc.mime,
        )


class PageOut(BaseModel):
    page_no: int
    text: str
    ocr_confidence: float | None


def readable_documents_clause(ctx: UserContext) -> ColumnElement[bool]:
    """ORM form of `can_read_document` (any status) for list queries."""
    conditions: list[ColumnElement[bool]] = [Document.acl_group.in_(readable_acl_groups(ctx))]
    codes = readable_project_codes(ctx)
    if codes is not None:
        conditions.append(or_(Document.project_code.is_(None), Document.project_code.in_(codes)))
    return and_(*conditions)


def _can_read(ctx: UserContext, doc: Document) -> bool:
    return can_read_document(ctx, acl_group=doc.acl_group, project_code=doc.project_code)


async def _readable_document(session: AsyncSession, ctx: UserContext, document_id: uuid.UUID) -> Document:
    doc = await session.get(Document, document_id)
    if doc is None or not _can_read(ctx, doc):
        if doc is not None:  # answered like a missing one, but recorded
            await record(
                session, source="api", ctx=ctx, event="access_denied", detail=f"document_id={document_id}"
            )
            await session.commit()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)
    return doc


async def _process_in_background(
    session_factory: async_sessionmaker[AsyncSession], document_id: uuid.UUID
) -> None:
    try:
        async with session_factory() as session:
            await process_document(session, document_id)
    except Exception:
        log.exception("background ingestion crashed", document_id=str(document_id))


def _error(code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=code, detail=detail)


class _UploadRejected(Exception):
    def __init__(self, code: int, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _max_upload_bytes() -> int:
    settings = get_settings()
    if settings.public_demo:
        return min(MAX_UPLOAD_BYTES, settings.demo_max_upload_mb * 1024 * 1024)
    return MAX_UPLOAD_BYTES


def _reject_huge_image(path: Path) -> None:
    try:
        check_image_size(path)
    except ImageTooLargeError as exc:
        raise _UploadRejected(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Ảnh có kích thước quá lớn (tối đa {MAX_IMAGE_PIXELS // 1_000_000} triệu điểm ảnh).",
        ) from exc
    except (OSError, SyntaxError, ValueError):
        pass  # not a readable image: ingestion reports it on the document


UNSUPPORTED_DOCUMENT = "Chỉ hỗ trợ tệp PDF, PNG hoặc JPEG."


def _sniff_document(head: bytes) -> str | None:
    mime = sniff_mime(head)
    return mime if mime in SUPPORTED_MIMES else None


def _spool_sync(
    source: BinaryIO, directory: Path, sniff: Callable[[bytes], str | None], unsupported: str
) -> tuple[Path, str, str]:
    """Copy the received upload to a temp file (≤ the size limit) → (path, sha256, sniffed mime)."""
    limit = _max_upload_bytes()
    directory.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    head = b""
    fd, name = tempfile.mkstemp(prefix="upload-", dir=directory)
    path = Path(name)
    try:
        with open(fd, "wb") as out:
            source.seek(0)
            while block := source.read(1 << 20):
                size += len(block)
                if size > limit:
                    raise _UploadRejected(
                        status.HTTP_413_CONTENT_TOO_LARGE,
                        f"Tệp vượt quá dung lượng cho phép ({limit // (1024 * 1024)} MB).",
                    )
                if len(head) < 12:
                    head += block[: 12 - len(head)]
                digest.update(block)
                out.write(block)
        if size == 0:
            raise _UploadRejected(status.HTTP_422_UNPROCESSABLE_CONTENT, "Tệp tải lên rỗng.")
        mime = sniff(head)
        if mime is None:
            raise _UploadRejected(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, unsupported)
        if mime.startswith("image/"):
            _reject_huge_image(path)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path, digest.hexdigest(), mime


async def spool_upload(
    upload: UploadFile,
    directory: Path,
    *,
    sniff: Callable[[bytes], str | None] = _sniff_document,
    unsupported: str = UNSUPPORTED_DOCUMENT,
) -> tuple[Path, str, str]:
    """Spool an upload to `directory` (≤ 25 MB, by default PDF/PNG/JPEG) → (temp path, sha256, mime).

    Raises HTTP errors. `sniff` maps the first 12 bytes to a mime type (None = not accepted).
    """
    try:
        return await asyncio.to_thread(_spool_sync, upload.file, directory, sniff, unsupported)
    except _UploadRejected as exc:
        raise _error(exc.code, exc.detail) from exc


async def enforce_demo_limits(path: Path, mime: str) -> None:
    """Public demo: page count of an upload (SPEC §7). Deletes nothing. It can wait its turn, so the caller
    must not hold a database connection."""
    settings = get_settings()
    if not settings.public_demo:
        return
    try:
        pages = await count_pdf_pages(path) if mime == PDF_MIME else 1
    except SandboxError as exc:
        failed = (
            status.HTTP_503_SERVICE_UNAVAILABLE
            if exc.user_message == SYSTEM_FAILURE
            else status.HTTP_422_UNPROCESSABLE_CONTENT
        )
        raise _error(failed, exc.user_message) from exc
    except OSError as exc:
        raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, SYSTEM_FAILURE) from exc
    if pages > settings.demo_max_pages:
        raise _error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Bản demo chỉ nhận tài liệu tối đa {settings.demo_max_pages} trang.",
        )


def check_title_length(title: str | None) -> None:
    if title is not None and len(title.strip()) > MAX_TITLE_CHARS:
        raise _error(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"Tiêu đề quá dài (tối đa {MAX_TITLE_CHARS} ký tự)."
        )


async def lock_demo_uploads(session: AsyncSession) -> None:
    """Public demo: hold a lock until this transaction ends, so concurrent uploads cannot all pass the
    count check before any of them is stored. Call it right before `register_document`."""
    if get_settings().public_demo:
        await session.execute(select(func.pg_advisory_xact_lock(_DEMO_UPLOAD_LOCK)))


async def enforce_demo_upload_count(session: AsyncSession) -> None:
    """Public demo: documents and meeting recordings uploaded by non-admins share one cap (SPEC §7).
    `register_document` calls it only when it is about to add a row, so re-uploading a stored file still
    returns that document at the cap. Call `lock_demo_uploads` first."""
    settings = get_settings()
    if not settings.public_demo:
        return
    uploaded = 0
    for owner in (Document.uploaded_by, Meeting.created_by):
        query = select(func.count()).select_from(owner.class_).join(User, User.id == owner)
        uploaded += await session.scalar(query.where(User.role != "admin")) or 0
    if uploaded >= settings.demo_max_uploads:
        await session.rollback()  # release the upload lock
        raise _error(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Bản demo đã đủ số tài liệu tải lên; dữ liệu được xoá hằng đêm.",
        )


async def _refuse_upload(session: AsyncSession, ctx: UserContext, target: str, reason: str) -> HTTPException:
    """Audit a refused upload scope (the value is what the caller typed, so it is clipped)."""
    await record(session, source="api", ctx=ctx, event="access_denied", detail=f"upload {target[:80]}")
    await session.commit()
    return _error(status.HTTP_403_FORBIDDEN, reason)


async def _take_over(
    session: AsyncSession,
    ctx: UserContext,
    doc: Document,
    acl_group: str,
    project: str | None,
    *,
    title: str | None,
    doc_type: str,
) -> None:
    """An admin uploading bytes that a non-admin stored in the same scope gets what they asked for, so that a
    copy uploaded first cannot keep a document (a contract template) from becoming official."""
    if (doc.acl_group, doc.project_code) != (acl_group, project) or doc.uploaded_by is None:
        return
    previous = doc.uploaded_by
    if await session.scalar(select(User.role).where(User.id == previous)) == "admin":
        return
    doc.title = one_line((title or "").strip()) or Path(doc.filename).stem
    doc.doc_type = doc_type
    doc.uploaded_by = ctx.user_id
    doc.created_at = datetime.now(UTC)  # the newest template wins, and this is the admin's upload
    await record(
        session,
        source="api",
        ctx=ctx,
        event="admin_action",
        args={"title": doc.title, "doc_type": doc_type},
        detail=f"document_id={doc.id} taken over from uploader {previous}",
    )


@router.post("", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(limit_upload)])
async def upload_document(
    request: Request,
    response: Response,
    background: BackgroundTasks,
    ctx: CurrentUser,
    session: DbSession,
    session_factory: SessionFactory,
    file: Annotated[UploadFile, File()],
    doc_type: Annotated[str, Form()],
    acl_group: Annotated[str, Form()],
    title: Annotated[str | None, Form()] = None,
    project_code: Annotated[str | None, Form()] = None,
) -> DocumentDetailOut:
    """Store the file, register the document (`processing`) and ingest it in a background task.

    202 for a new document; 200 with the existing document when the same bytes were already uploaded
    and the caller may read that copy. Copies the caller may not read are never revealed.
    """
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES + MULTIPART_OVERHEAD:
        raise _error(status.HTTP_413_CONTENT_TOO_LARGE, TOO_LARGE)

    doc_type = doc_type.strip()
    if not _DOC_TYPE_RE.match(doc_type):
        raise _error(status.HTTP_422_UNPROCESSABLE_CONTENT, "Loại tài liệu không hợp lệ.")
    if acl_group not in ACL_GROUPS:
        raise _error(status.HTTP_422_UNPROCESSABLE_CONTENT, "Nhóm quyền truy cập không hợp lệ.")
    check_title_length(title)
    if not can_read_acl(ctx, acl_group):
        raise await _refuse_upload(session, ctx, f"acl_group={acl_group}", acl_denied_reason())
    project = (project_code or "").strip() or None
    if project is not None:
        if not can_access_project(ctx, project):
            raise await _refuse_upload(
                session, ctx, f"project_code={project}", project_denied_reason(project)
            )
        # A NUL byte cannot even be looked up in the database.
        if not project.isprintable() or await session.get(Project, project) is None:
            raise _error(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Dự án {project} không tồn tại.")
    await session.commit()  # no connection held while the file is copied and measured

    filename = safe_filename(file.filename or "upload")
    tmp_path, sha256, mime = await spool_upload(file, get_settings().data_dir / "tmp")
    try:
        await enforce_demo_limits(tmp_path, mime)
        await lock_demo_uploads(session)
        # An admin's contract template is the yardstick: it is never answered with somebody's copy elsewhere.
        own_copy = ctx.role == "admin" and doc_type == TEMPLATE_DOC_TYPE
        registration = await register_document(
            session,
            file_path=tmp_path,
            title=(title or "").strip() or Path(filename).stem,
            filename=filename,
            mime=mime,
            project_code=project,
            doc_type=doc_type,
            acl_group=acl_group,
            uploaded_by=ctx.user_id,
            sha256=sha256,
            readable=lambda existing: not own_copy and _can_read(ctx, existing),
            before_create=lambda: enforce_demo_upload_count(session),
            retry_file_errors=not get_settings().public_demo,
        )
    finally:
        await asyncio.to_thread(tmp_path.unlink, True)

    doc = registration.document
    await record(
        session,
        source="api",
        ctx=ctx,
        event="upload",
        args={
            "filename": filename,
            "title": doc.title,
            "doc_type": doc_type,
            "acl_group": acl_group,
            "project_code": project,
            "sha256": sha256,
        },
        detail=f"document_id={doc.id}" + ("" if registration.created else " duplicate"),
    )
    if ctx.role == "admin" and not registration.created:
        await _take_over(session, ctx, doc, acl_group, project, title=title, doc_type=doc_type)
    await session.commit()
    if registration.created:
        background.add_task(_process_in_background, session_factory, doc.id)
    else:
        response.status_code = status.HTTP_200_OK
    return DocumentDetailOut.from_row(doc)


@router.get("")
async def list_documents(ctx: CurrentUser, session: DbSession) -> list[DocumentOut]:
    rows = (
        await session.execute(
            select(Document)
            .where(readable_documents_clause(ctx))
            .order_by(Document.created_at.desc(), Document.title)
        )
    ).scalars()
    return [DocumentOut.from_row(doc) for doc in rows]


@router.get("/{document_id}")
async def get_document(document_id: uuid.UUID, ctx: CurrentUser, session: DbSession) -> DocumentDetailOut:
    return DocumentDetailOut.from_row(await _readable_document(session, ctx, document_id))


async def _readable_page(
    session: AsyncSession, ctx: UserContext, document_id: uuid.UUID, page_no: int
) -> DocumentPage:
    await _readable_document(session, ctx, document_id)
    page = await session.get(DocumentPage, (document_id, page_no))
    if page is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy trang.")
    return page


@router.get("/{document_id}/pages/{page_no}")
async def get_page(document_id: uuid.UUID, page_no: int, ctx: CurrentUser, session: DbSession) -> PageOut:
    page = await _readable_page(session, ctx, document_id, page_no)
    return PageOut(page_no=page.page_no, text=page.text, ocr_confidence=page.ocr_confidence)


@router.get("/{document_id}/pages/{page_no}/image", response_class=FileResponse)
async def get_page_image(
    document_id: uuid.UUID, page_no: int, ctx: CurrentUser, session: DbSession
) -> FileResponse:
    page = await _readable_page(session, ctx, document_id, page_no)
    path = resolve_data_path(page.image_path) if page.image_path else None
    if path is None or not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy ảnh trang.")
    # `no-store`: a cached copy would be shown to the next person at the browser without the access check.
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})
