"""Meeting endpoints (SPEC §7): upload a recording (processed in a background task), list, detail.

`engineer` and `admin` only, for projects they may access; a meeting the caller may not read is a 404.
Uploading is a direct user action (audited as `upload`); acting on the minutes goes through the chat and
its approvals.
"""

import asyncio
import unicodedata
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any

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
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import CurrentUser, DbSession, SessionFactory
from app.api.documents import (
    MAX_UPLOAD_BYTES,
    MULTIPART_OVERHEAD,
    TOO_LARGE,
    check_title_length,
    enforce_demo_upload_count,
    lock_demo_uploads,
    spool_upload,
)
from app.api.limits import limit_upload
from app.audit import DAILY_BUDGET_BLOCKED, daily_budget_spent, record
from app.audit.cost import BUDGET_TZ
from app.core.errors import AccessDenied, DomainError
from app.core.settings import get_settings
from app.core.text import one_line
from app.ingestion import SYSTEM_FAILURE, safe_filename
from app.meetings.schema import Minutes
from app.meetings.service import (
    audio_path,
    current_minutes,
    failed_because_of_the_file,
    find_meeting,
    list_meetings,
    process_meeting,
    processing_count,
    readable_meeting,
    register_meeting,
    try_lock_uploads,
)
from app.models import Meeting, Project
from app.policy import UserContext, check_meeting_access
from app.transcription import sniff_audio, too_long, wav_duration

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/meetings", tags=["meetings"])

_UNSUPPORTED = "Chỉ hỗ trợ tệp ghi âm WAV, MP3, M4A, OGG hoặc WebM."
_NOT_FOUND = "Không tìm thấy biên bản họp."
_BUSY = "Bạn đang có một bản ghi được xử lý; vui lòng chờ xong rồi tải tiếp."
_BAD_PROJECT = "Mã dự án không hợp lệ."
_BAD_DATE = "Ngày họp phải trong khoảng từ năm 2000 đến năm 2100."
_MEETING_DATES = (date(2000, 1, 1), date(2100, 12, 31))


class MeetingOut(BaseModel):
    id: uuid.UUID
    project_code: str
    title: str
    meeting_date: date
    status: str
    error: str | None
    duration_s: float | None
    transcriber: str | None
    decision_count: int
    action_count: int
    created_at: datetime

    @classmethod
    def from_row(cls, meeting: Meeting) -> "MeetingOut":
        minutes: dict[str, Any] = meeting.minutes or {}
        return cls(
            id=meeting.id,
            project_code=meeting.project_code,
            title=meeting.title,
            meeting_date=meeting.meeting_date,
            status=meeting.status,
            error=meeting.error,
            duration_s=meeting.duration_s,
            transcriber=meeting.transcriber,
            decision_count=len(minutes.get("decisions", [])),
            action_count=len(minutes.get("action_items", [])),
            created_at=meeting.created_at,
        )


class SegmentOut(BaseModel):
    start: float
    end: float
    text: str


class MeetingDetailOut(MeetingOut):
    transcript: list[SegmentOut]
    minutes: Minutes | None


def _check_project_code(code: str) -> None:
    if any(unicodedata.category(ch) == "Cc" for ch in code):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, _BAD_PROJECT)


async def _denied(session: AsyncSession, ctx: UserContext, detail: str) -> None:
    await record(session, source="api", ctx=ctx, event="access_denied", detail=detail)
    await session.commit()


async def _require_access(session: AsyncSession, ctx: UserContext, project_code: str | None = None) -> None:
    decision = check_meeting_access(ctx, project_code)
    if not decision.allowed:
        # The value is what the caller typed, so it is clipped in the audit row.
        route = "/meetings" + (f" project={project_code[:80]}" if project_code else "")
        await _denied(session, ctx, route)
        raise HTTPException(status.HTTP_403_FORBIDDEN, decision.reason)


async def _process_in_background(
    session_factory: async_sessionmaker[AsyncSession],
    meeting_id: uuid.UUID,
    audio: Path,
    ctx: UserContext,
) -> None:
    await process_meeting(session_factory, meeting_id, audio, ctx)


@router.post("", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(limit_upload)])
async def upload_meeting(
    request: Request,
    response: Response,
    background: BackgroundTasks,
    ctx: CurrentUser,
    session: DbSession,
    session_factory: SessionFactory,
    file: Annotated[UploadFile, File()],
    project_code: Annotated[str, Form()],
    title: Annotated[str | None, Form()] = None,
    meeting_date: Annotated[date | None, Form()] = None,
) -> MeetingOut:
    """202 for a new (or retried) recording; 200 with the existing meeting for the same bytes."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES + MULTIPART_OVERHEAD:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, TOO_LARGE)
    check_title_length(title)
    project = project_code.strip()
    _check_project_code(project)
    if meeting_date is not None and not _MEETING_DATES[0] <= meeting_date <= _MEETING_DATES[1]:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, _BAD_DATE)
    await _require_access(session, ctx, project)
    if await session.get(Project, project) is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Dự án {project} không tồn tại.")

    await session.commit()  # no connection held while the file is copied

    settings = get_settings()
    filename = safe_filename(file.filename or "ban-ghi")
    tmp_path, sha256, mime = await spool_upload(
        file, settings.data_dir / "tmp", sniff=sniff_audio, unsupported=_UNSUPPORTED
    )
    audio: Path | None = None
    try:
        if not await try_lock_uploads(session, ctx.user_id):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, _BUSY)
        existing = await find_meeting(session, project, sha256)
        # As for documents: in a public demo a retry is not counted, so a file that was itself the reason
        # is not processed again.
        if existing is not None and (
            existing.status != "failed" or (settings.public_demo and failed_because_of_the_file(existing))
        ):
            response.status_code = status.HTTP_200_OK
            return MeetingOut.from_row(existing)
        if existing is None:
            await lock_demo_uploads(session)
            await enforce_demo_upload_count(session)
        max_seconds = settings.meeting_max_seconds
        if settings.public_demo:
            max_seconds = min(max_seconds, settings.demo_max_audio_seconds)
        # Only WAV can be measured here; the transcriber enforces the limit for the other formats.
        duration = await asyncio.to_thread(wav_duration, tmp_path)
        if duration is not None and duration > max_seconds:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(too_long(max_seconds)))
        if await processing_count(session, ctx.user_id):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, _BUSY)
        if await daily_budget_spent(session):
            await record(session, source="api", ctx=ctx, event="budget_block", detail="daily budget; meeting")
            await session.commit()
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, DAILY_BUDGET_BLOCKED)

        meeting, created = await register_meeting(
            session,
            project_code=project,
            title=one_line(title or "") or Path(filename).stem,
            meeting_date=meeting_date or datetime.now(UTC).astimezone(BUDGET_TZ).date(),
            filename=filename,
            mime=mime,
            sha256=sha256,
            created_by=ctx.user_id,
        )
        if created:
            audio = audio_path(meeting.id)
            try:
                audio.parent.mkdir(parents=True, exist_ok=True)
                tmp_path.replace(audio)
            except OSError as exc:  # a full disk, say: the row must not stay in `processing`
                log.exception("meeting_audio_not_stored", meeting_id=str(meeting.id))
                meeting.status, meeting.error = "failed", SYSTEM_FAILURE
                await session.commit()
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, SYSTEM_FAILURE) from exc
    finally:
        await asyncio.to_thread(tmp_path.unlink, True)

    await record(
        session,
        source="api",
        ctx=ctx,
        event="upload",
        args={"filename": filename, "title": meeting.title, "project_code": project, "sha256": sha256},
        detail=f"meeting_id={meeting.id}" + ("" if created else " duplicate"),
    )
    await session.commit()
    if audio is not None:
        background.add_task(_process_in_background, session_factory, meeting.id, audio, ctx)
    else:
        response.status_code = status.HTTP_200_OK
    return MeetingOut.from_row(meeting)


@router.get("")
async def get_meetings(
    ctx: CurrentUser, session: DbSession, project_code: str | None = None
) -> list[MeetingOut]:
    if project_code is not None:
        _check_project_code(project_code)
    await _require_access(session, ctx, project_code)
    return [MeetingOut.from_row(m) for m in await list_meetings(session, ctx, project_code)]


@router.get("/{meeting_id}")
async def get_meeting(meeting_id: uuid.UUID, ctx: CurrentUser, session: DbSession) -> MeetingDetailOut:
    try:
        meeting = await readable_meeting(session, ctx, meeting_id)
    except AccessDenied as exc:  # answered like a missing one, but recorded
        await _denied(session, ctx, f"meeting_id={meeting_id}")
        raise HTTPException(status.HTTP_404_NOT_FOUND, _NOT_FOUND) from exc
    except DomainError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _NOT_FOUND) from exc
    return MeetingDetailOut(
        **MeetingOut.from_row(meeting).model_dump(),
        transcript=[SegmentOut.model_validate(s) for s in meeting.transcript],
        minutes=await current_minutes(session, meeting),
    )
