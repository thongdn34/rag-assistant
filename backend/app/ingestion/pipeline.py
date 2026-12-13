"""Document ingestion: store original → extract pages (text layer / OCR) → chunk → embed → write rows.

Idempotent by content hash (`documents.sha256`, unique). Write order keeps a partial run safe:

1. `register_document` saves the original under `DATA_DIR/uploads/<id>/<filename>` and commits the
   `documents` row with status `processing` (or returns the existing row for the same bytes).
2. `process_document` extracts, renders page PNGs to `DATA_DIR/pages/<id>/<page_no>.png`, chunks, embeds,
   then writes pages + chunks and flips the status to `ready` in **one** transaction. Any failure rolls that
   back and commits status `failed` with an `error`, so there is never a half-written `ready` document.

`document_pages.image_path` is stored relative to `DATA_DIR` (e.g. `pages/<id>/3.png`); resolve it with
`resolve_data_path`.
"""

import asyncio
import hashlib
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import structlog
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import get_settings
from app.core.text import nfc, one_line
from app.embeddings import Embeddings, get_embeddings
from app.ingestion.chunking import chunk_pages, embedding_text
from app.ingestion.sandbox import FILE_ERRORS, SYSTEM_FAILURE, SandboxError, extract_pages
from app.models import Chunk as ChunkRow
from app.models import Document, DocumentPage

log = structlog.get_logger(__name__)

ERROR_MAX_CHARS = 500
MAX_FILENAME_BYTES = 200
"""A file system limits a name in bytes (255 on Linux), and a Vietnamese letter takes up to 3 of them."""
_UNSAFE_FILENAME_CHARS = str.maketrans({c: "_" for c in '/\\:*?"<>|\x00'})


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def safe_filename(filename: str) -> str:
    """Basename only, no path separators or control characters; never empty or a dot-name; at most
    `MAX_FILENAME_BYTES` in UTF-8, keeping the extension."""
    name = nfc(Path(filename.replace("\\", "/")).name).translate(_UNSAFE_FILENAME_CHARS).strip()
    name = "".join(ch for ch in name if ch.isprintable())
    if not name or name.startswith("."):
        name = f"upload{Path(name).suffix}" if name else "upload"
    suffix = Path(name).suffix
    if len(suffix.encode()) > 20:
        suffix = ""  # not an extension
    stem = name.removesuffix(suffix).encode()[: MAX_FILENAME_BYTES - len(suffix.encode())]
    return stem.decode(errors="ignore") + suffix  # "ignore" drops a letter cut in half


def data_dir() -> Path:
    return get_settings().data_dir.resolve()


def resolve_data_path(relative: str) -> Path | None:
    """Absolute path for a `DATA_DIR`-relative path, or None if it escapes `DATA_DIR`."""
    root = data_dir()
    candidate = (root / relative).resolve()
    return candidate if candidate.is_relative_to(root) else None


@dataclass(frozen=True, slots=True)
class Registration:
    document: Document
    created: bool
    """False when an existing document with the same content is returned."""


async def register_document(
    session: AsyncSession,
    *,
    file_path: Path,
    title: str,
    filename: str,
    mime: str,
    project_code: str | None,
    doc_type: str,
    acl_group: str,
    uploaded_by: uuid.UUID | None,
    sha256: str | None = None,
    readable: Callable[[Document], bool] | None = None,
    before_create: Callable[[], Awaitable[None]] | None = None,
    retry_file_errors: bool = True,
) -> Registration:
    """Store the original and commit a `processing` document row (or return an existing one).

    The same bytes are stored once per access scope (ACL group + project). An existing document is
    returned when it is in the requested scope, or in another scope that `readable` accepts, so a
    caller never learns about a copy they may not read. A previous `failed` attempt in the requested
    scope is reused: its metadata is refreshed and it is returned with `created=True` so the caller
    processes it again. With `retry_file_errors=False` (a public demo) an attempt that failed because of
    the file itself (`FILE_ERRORS`) is returned as it is: the same bytes would only hold the parsing slot
    again, and a retry is not counted by `before_create`.

    `before_create` is awaited only when a new row is about to be added (not for an existing document
    or a retried `failed` one); raising from it stores nothing.
    """
    digest = sha256 or sha256_file(file_path)
    copies = (await session.execute(select(Document).where(Document.sha256 == digest))).scalars().all()
    same_scope = next(
        (d for d in copies if d.acl_group == acl_group and d.project_code == project_code), None
    )
    if same_scope is not None and (
        same_scope.status != "failed" or (not retry_file_errors and same_scope.error in FILE_ERRORS)
    ):
        return Registration(same_scope, created=False)
    if same_scope is None:
        for copy in copies:
            if copy.status != "failed" and (readable is None or readable(copy)):
                return Registration(copy, created=False)

    if same_scope is None and before_create is not None:
        await before_create()
    document = same_scope or Document(id=uuid.uuid4(), sha256=digest)
    clean_name = safe_filename(filename)
    document.title = one_line(title) or Path(clean_name).stem
    document.filename = clean_name
    document.mime = mime
    document.project_code = project_code
    document.doc_type = doc_type
    document.acl_group = acl_group
    document.uploaded_by = uploaded_by
    document.status = "processing"
    document.error = None

    upload_dir = data_dir() / "uploads" / str(document.id)
    stored = False
    try:
        await asyncio.to_thread(_store_original, file_path, upload_dir / clean_name)
        session.add(document)
        await session.commit()
        stored = True
    except IntegrityError:
        # Lost a race with a concurrent upload of the same bytes into the same scope.
        await session.rollback()
        winner = (
            await session.execute(
                select(Document).where(
                    Document.sha256 == digest,
                    Document.acl_group == acl_group,
                    Document.project_code.is_not_distinct_from(project_code),
                )
            )
        ).scalar_one()
        return Registration(winner, created=False)
    finally:
        # Whatever stopped a new row from being written, its file must not stay: nothing would count or
        # delete it. (A retried document keeps its folder, its row still points there.)
        if not stored and same_scope is None:
            shutil.rmtree(upload_dir, ignore_errors=True)
    return Registration(document, created=True)


async def fail_interrupted_documents(session: AsyncSession) -> int:
    """Mark documents left in `processing` by a previous process as failed, so a re-upload retries."""
    result = await session.execute(
        update(Document)
        .where(Document.status == "processing")
        .values(status="failed", error="Interrupted: the server stopped while processing the file.")
        .returning(Document.id)
    )
    interrupted = len(result.all())
    await session.commit()
    return interrupted


def _store_original(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() != target.resolve():
        shutil.copyfile(source, target)


def original_path(document: Document) -> Path:
    return data_dir() / "uploads" / str(document.id) / document.filename


def _error_message(exc: BaseException) -> str:
    if isinstance(exc, SandboxError):
        return exc.user_message  # the technical message is in the log
    if isinstance(exc, OSError) and exc.errno is not None:  # a full disk, say: not the file's fault
        return SYSTEM_FAILURE
    message = f"{type(exc).__name__}: {exc}".strip()
    return message[:ERROR_MAX_CHARS]


async def process_document(
    session: AsyncSession, document_id: uuid.UUID, *, embeddings: Embeddings | None = None
) -> Document:
    """Extract, chunk, embed and store a registered document. Never raises for processing errors:
    the document ends `ready` or `failed` (with `error`)."""
    document = await session.get(Document, document_id)
    if document is None:
        raise LookupError(f"document {document_id} not found")
    title, source = document.title, original_path(document)
    await session.commit()  # no transaction held open during OCR / embedding
    embedder = embeddings or get_embeddings()
    started = time.perf_counter()
    try:
        pages = await extract_pages(source, data_dir() / "pages" / str(document_id))
        chunks = chunk_pages(pages)
        vectors = await embedder.embed([embedding_text(title, c.text) for c in chunks], "passage")

        document = await session.get(Document, document_id, populate_existing=True)
        if document is None:
            raise LookupError(f"document {document_id} was deleted during ingestion")
        await session.execute(delete(ChunkRow).where(ChunkRow.document_id == document.id))
        await session.execute(delete(DocumentPage).where(DocumentPage.document_id == document.id))
        session.add_all(
            DocumentPage(
                document_id=document.id,
                page_no=page.page_no,
                text=page.text,
                ocr_confidence=page.ocr_confidence,
                image_path=f"pages/{document_id}/{page.page_no}.png",
            )
            for page in pages
        )
        session.add_all(
            ChunkRow(document_id=document.id, page_no=c.page_no, ord=c.ord, text=c.text, embedding=vector)
            for c, vector in zip(chunks, vectors, strict=True)
        )
        document.page_count = len(pages)
        document.ocr_used = any(page.ocr_used for page in pages)
        document.status = "ready"
        document.error = None
        await session.commit()
    except Exception as exc:
        await session.rollback()
        log.exception("document ingestion failed", document_id=str(document_id))
        failed = await session.get(Document, document_id)
        if failed is None:
            raise
        failed.status = "failed"
        failed.error = _error_message(exc)
        await session.commit()
        return failed
    log.info(
        "document ingested",
        document_id=str(document.id),
        pages=document.page_count,
        chunks=len(chunks),
        ocr_used=document.ocr_used,
        seconds=round(time.perf_counter() - started, 2),
    )
    return document


async def ingest_document(
    session: AsyncSession,
    *,
    file_path: Path,
    title: str,
    filename: str,
    mime: str,
    project_code: str | None,
    doc_type: str,
    acl_group: str,
    uploaded_by: uuid.UUID | None,
    embeddings: Embeddings | None = None,
) -> Document:
    """Register + process in one call (seed, scripts, tests). Same bytes → the existing document."""
    registration = await register_document(
        session,
        file_path=file_path,
        title=title,
        filename=filename,
        mime=mime,
        project_code=project_code,
        doc_type=doc_type,
        acl_group=acl_group,
        uploaded_by=uploaded_by,
    )
    if not registration.created:
        return registration.document
    return await process_document(session, registration.document.id, embeddings=embeddings)
