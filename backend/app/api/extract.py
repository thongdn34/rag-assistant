"""Acceptance-record mini-app endpoints (SPEC §7).

- `POST /extract/acceptance-record` (multipart `file`, optional `project_code`, default the user's first
  project): the scan is ingested **synchronously** as `doc_type=acceptance_record`,
  `acl_group=project-<code>` (same bytes → the existing document), then extracted →
  `{document_id, record, confidences, warnings}`.
- `POST /extract/acceptance-record/{document_id}/save {record}`: the user saves the reviewed record. A
  direct user action needs no approval card; it is audited as a `tool_call` of
  `project.save_acceptance_record` with `source="api"`. Same service function as the MCP tool.
"""

import asyncio
import uuid
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, DbSession
from app.api.documents import (
    MAX_UPLOAD_BYTES,
    enforce_demo_limits,
    enforce_demo_upload_count,
    lock_demo_uploads,
    spool_upload,
)
from app.api.inputs import RequestBody
from app.api.limits import limit_upload
from app.audit import DAILY_BUDGET_BLOCKED, daily_budget_spent
from app.audit import record as audit_record
from app.core.errors import AccessDenied, Conflict, DomainError, InvalidInput, NotFound
from app.core.settings import get_settings
from app.extraction.schema import AcceptanceRecord, ExtractionResult
from app.extraction.service import (
    ACCEPTANCE_DOC_TYPE,
    extract_acceptance_record,
    save_acceptance_record,
)
from app.ingestion import (
    FILE_ERRORS,
    SYSTEM_FAILURE,
    process_document,
    register_document,
    safe_filename,
)
from app.llm.structured import LLMError
from app.models import Project
from app.policy import (
    ACL_GROUPS,
    UserContext,
    can_access_project,
    can_read_acl,
    can_read_document,
    check_tool,
    project_denied_reason,
)

router = APIRouter(prefix="/extract", tags=["extract"])

EXTRACT_TOOL = "extract.acceptance_record"
SAVE_TOOL = "project.save_acceptance_record"
_MULTIPART_OVERHEAD = 64 * 1024

_STATUS: dict[type[DomainError], int] = {
    AccessDenied: status.HTTP_403_FORBIDDEN,
    NotFound: status.HTTP_404_NOT_FOUND,
    InvalidInput: status.HTTP_422_UNPROCESSABLE_CONTENT,
    Conflict: status.HTTP_409_CONFLICT,
}


class SaveRequest(RequestBody):
    record: AcceptanceRecord


class SaveResponse(BaseModel):
    id: uuid.UUID
    project_code: str
    document_id: uuid.UUID
    created: bool


def _http(exc: DomainError) -> HTTPException:
    return HTTPException(
        status_code=_STATUS.get(type(exc), status.HTTP_422_UNPROCESSABLE_CONTENT), detail=exc.message
    )


async def _audit(
    session: AsyncSession,
    ctx: UserContext,
    event: Literal["tool_call", "tool_denied", "upload"],
    tool: str | None,
    args: dict[str, Any],
    *,
    result: Any = None,
    detail: str | None = None,
) -> None:
    await audit_record(
        session, source="api", ctx=ctx, event=event, tool=tool, args=args, result=result, detail=detail
    )
    await session.commit()


async def _require_tool(session: AsyncSession, ctx: UserContext, tool: str, args: dict[str, Any]) -> None:
    decision = check_tool(ctx, tool)
    if not decision.allowed:
        await _audit(session, ctx, "tool_denied", tool, args, detail=decision.reason)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=decision.reason)


async def _refuse_project(session: AsyncSession, ctx: UserContext, project: str) -> HTTPException:
    reason = project_denied_reason(project)
    args = {"project_code": project[:40]}
    await _audit(session, ctx, "tool_denied", EXTRACT_TOOL, args, detail=reason[:200])
    return HTTPException(status.HTTP_403_FORBIDDEN, reason)


async def _target_project(session: AsyncSession, ctx: UserContext, project_code: str | None) -> str:
    project = (project_code or "").strip() or (ctx.project_codes[0] if ctx.project_codes else None)
    if project is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Vui lòng chọn dự án cho biên bản.")
    if not can_access_project(ctx, project):
        raise await _refuse_project(session, ctx, project)
    # A NUL byte cannot even be looked up in the database.
    if not project.isprintable() or await session.get(Project, project) is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Dự án {project} không tồn tại.")
    acl_group = f"project-{project}"
    if acl_group not in ACL_GROUPS or not can_read_acl(ctx, acl_group):
        raise await _refuse_project(session, ctx, project)
    return project


@router.post("/acceptance-record", dependencies=[Depends(limit_upload)])
async def upload_and_extract(
    request: Request,
    ctx: CurrentUser,
    session: DbSession,
    file: Annotated[UploadFile, File()],
    project_code: Annotated[str | None, Form()] = None,
) -> ExtractionResult:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES + _MULTIPART_OVERHEAD:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Tệp vượt quá dung lượng cho phép (25 MB).")
    await _require_tool(session, ctx, EXTRACT_TOOL, {"filename": file.filename, "project_code": project_code})
    project = await _target_project(session, ctx, project_code)
    await session.commit()  # no connection held while the file is copied and measured

    filename = safe_filename(file.filename or "bien-ban.pdf")
    tmp_path, sha256, mime = await spool_upload(file, get_settings().data_dir / "tmp")
    try:
        await enforce_demo_limits(tmp_path, mime)
        await lock_demo_uploads(session)
        registration = await register_document(
            session,
            file_path=tmp_path,
            title=f"Biên bản nghiệm thu – {Path(filename).stem}",
            filename=filename,
            mime=mime,
            project_code=project,
            doc_type=ACCEPTANCE_DOC_TYPE,
            acl_group=f"project-{project}",
            uploaded_by=ctx.user_id,
            sha256=sha256,
            readable=lambda existing: can_read_document(
                ctx, acl_group=existing.acl_group, project_code=existing.project_code
            ),
            before_create=lambda: enforce_demo_upload_count(session),
            retry_file_errors=not get_settings().public_demo,
        )
    finally:
        await asyncio.to_thread(tmp_path.unlink, True)

    document = registration.document
    await _audit(
        session,
        ctx,
        "upload",
        None,
        {
            "filename": filename,
            "doc_type": ACCEPTANCE_DOC_TYPE,
            "acl_group": document.acl_group,
            "project_code": project,
            "sha256": sha256,
        },
        detail=f"document_id={document.id}" + ("" if registration.created else " duplicate"),
    )
    if registration.created:
        document = await process_document(session, document.id)
    if document.status == "failed":
        # Say why when the reason is one written for the user; other errors are not.
        known = document.error in FILE_ERRORS or document.error == SYSTEM_FAILURE
        reason = document.error if known else "Không đọc được nội dung tệp tải lên."
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, reason)
    if document.status != "ready":
        raise HTTPException(status.HTTP_409_CONFLICT, "Tài liệu đang được xử lý; vui lòng thử lại sau.")

    args = {"document_id": str(document.id)}
    if await daily_budget_spent(session):
        await audit_record(
            session, source="api", ctx=ctx, event="budget_block", tool=EXTRACT_TOOL, detail="daily budget"
        )
        await session.commit()
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, DAILY_BUDGET_BLOCKED)
    try:
        result = await extract_acceptance_record(session, ctx, document.id)
    except DomainError as exc:
        await session.rollback()
        await _audit(session, ctx, "tool_call", EXTRACT_TOOL, args, detail=f"error: {exc.message}")
        raise _http(exc) from exc
    except LLMError as exc:
        await session.rollback()
        await _audit(session, ctx, "tool_call", EXTRACT_TOOL, args, detail=f"error: llm ({exc})")
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "Không trích xuất được biên bản lúc này; vui lòng thử lại sau."
        ) from exc
    await _audit(session, ctx, "tool_call", EXTRACT_TOOL, args, result=result.model_dump(mode="json"))
    return result


@router.post("/acceptance-record/{document_id}/save")
async def save_record(
    document_id: uuid.UUID, body: SaveRequest, ctx: CurrentUser, session: DbSession
) -> SaveResponse:
    record = body.record
    args: dict[str, Any] = {
        "project_code": record.project_code,
        "document_id": str(document_id),
        "record": record.model_dump(mode="json"),
    }
    await _require_tool(session, ctx, SAVE_TOOL, args)
    try:
        saved = await save_acceptance_record(
            session, ctx, project_code=record.project_code, document_id=document_id, record=record
        )
    except AccessDenied as exc:
        await session.rollback()
        await _audit(session, ctx, "tool_denied", SAVE_TOOL, args, detail=exc.message)
        raise _http(exc) from exc
    except DomainError as exc:
        await session.rollback()
        await _audit(session, ctx, "tool_call", SAVE_TOOL, args, detail=f"error: {exc.message}")
        raise _http(exc) from exc
    response = SaveResponse(
        id=saved.id, project_code=saved.project_code, document_id=saved.document_id, created=saved.created
    )
    await _audit(
        session,
        ctx,
        "tool_call",
        SAVE_TOOL,
        args,
        result=response.model_dump(mode="json"),
        detail="direct user action (no approval needed)",
    )
    return response
