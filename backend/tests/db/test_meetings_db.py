"""Meetings against the database: upload API, access, limits, budget, MCP tool + agent path (mock).

Named to sort before `test_migrations.py`, which wipes the session database.
"""

import asyncio
import io
import uuid
import wave
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette

from app.audit import record_usage
from app.core.ratelimit import limiter
from app.core.security import create_service_token
from app.core.settings import get_settings
from app.ingestion import SYSTEM_FAILURE
from app.llm.structured import LLMError, StructuredRequest, StructuredResult
from app.meetings.schema import DecisionDraft, MinutesDraft
from app.meetings.service import (
    BUDGET_SPENT,
    INTERRUPTED,
    MINUTES_FAILED,
    audio_path,
    fail_interrupted_meetings,
    process_meeting,
    register_meeting,
)
from app.models import AuditLog, Document, LlmUsage, Meeting, Rfi, User
from app.policy import UserContext
from app.transcription import Segment, Transcript, load_samples
from scripts.seed import seed_meetings
from tests.db.agent_harness import (  # pyright: ignore[reportPrivateUsage]
    ServiceFactory,
    _audit,
    _auth,
    _run,
    _tools_called,
)
from tests.mcp_client import call_tool, text_of
from tests.test_transcription import bad_chunk_wav


@pytest.fixture(autouse=True)
async def clean(sessionmaker: async_sessionmaker[AsyncSession], offline_env: Path) -> AsyncIterator[None]:
    async def wipe() -> None:
        async with sessionmaker() as s:
            await s.execute(delete(Meeting))
            await s.execute(delete(LlmUsage))
            await s.commit()

    limiter.reset()
    await wipe()
    yield
    await wipe()
    get_settings.cache_clear()


def sample() -> dict[str, Any]:
    (found,) = load_samples(get_settings().seed_dir)
    return found


def sample_audio() -> bytes:
    return Path(sample()["audio_path"]).read_bytes()


def wav(seconds: float = 1.0, level: int = 0) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(level.to_bytes(2, "little") * int(8000 * seconds))
    return buffer.getvalue()


async def upload(
    client: AsyncClient,
    headers: dict[str, str],
    data: bytes | None = None,
    *,
    project: str = "MHC-A",
    **form: str,
) -> Response:
    content = data if data is not None else sample_audio()
    return await client.post(
        "/meetings",
        headers=headers,
        files={"file": ("hop-giao-ban.m4a", content)},
        data={"project_code": project, **form},
    )


async def _count(session: AsyncSession, model: type) -> int:
    return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def test_upload_makes_minutes_and_writes_nothing_else(
    client: AsyncClient, session: AsyncSession
) -> None:
    engineer = await _auth(client, "an.nguyen")
    rfis = await _count(session, Rfi)
    created = await upload(client, engineer, title="Họp tuần 50", meeting_date="2026-12-10")
    assert created.status_code == 202, created.text
    meeting_id = created.json()["id"]

    detail = (await client.get(f"/meetings/{meeting_id}", headers=engineer)).json()
    assert detail["status"] == "ready" and detail["transcriber"] == "mock"
    assert (detail["decision_count"], detail["action_count"]) == (2, 5)
    assert len(detail["transcript"]) == 9
    linked = detail["minutes"]["action_items"][1]
    assert linked["employee"]["code"] == "NV008" and linked["due_date"] == "2026-12-18"
    assert [(r["number"], r["match"]) for r in linked["rfis"]] == [(2, "number")]
    assert "phone" not in str(detail["minutes"]) and "salary" not in str(detail["minutes"])

    # The recording asked for a new RFI: nothing but the meeting was written, and the audio is gone.
    assert await _count(session, Rfi) == rfis
    assert not audio_path(uuid.UUID(meeting_id)).exists()
    assert not list((get_settings().data_dir / "tmp").glob("upload-*"))
    events = await session.execute(
        select(AuditLog.event, AuditLog.detail).where(AuditLog.detail.like(f"meeting_id={meeting_id}%"))
    )
    assert [event for event, _ in events] == ["upload", "upload"]

    again = await upload(client, engineer)
    assert again.status_code == 200 and again.json()["id"] == meeting_id
    listed = (await client.get("/meetings", headers=engineer)).json()
    assert [m["id"] for m in listed] == [meeting_id]


async def test_roles_and_projects(client: AsyncClient, session: AsyncSession) -> None:
    engineer = await _auth(client, "an.nguyen")
    hr = await _auth(client, "lan.tran")
    admin = await _auth(client, "minh.le")

    assert (await upload(client, hr)).status_code == 403
    assert (await upload(client, engineer, project="MHC-B")).status_code == 403
    assert (await client.get("/meetings", headers=hr)).status_code == 403
    assert (await client.get("/meetings?project_code=MHC-B", headers=engineer)).status_code == 403
    assert (await upload(client, admin, project="MHC-Z")).status_code == 422

    other = await upload(client, admin, wav(), project="MHC-B")
    assert other.status_code == 202
    path = f"/meetings/{other.json()['id']}"
    for headers in (engineer, hr):
        assert (await client.get(path, headers=headers)).status_code == 404
    assert (await client.get("/meetings", headers=engineer)).json() == []
    assert (await client.get(f"/meetings/{uuid.uuid4()}", headers=engineer)).status_code == 404

    denied = await session.execute(select(AuditLog.detail).where(AuditLog.event == "access_denied"))
    details = set(denied.scalars())
    assert {"/meetings", "/meetings project=MHC-A", "/meetings project=MHC-B"} <= details
    assert path.removeprefix("/meetings/") in " ".join(d or "" for d in details)


async def test_bad_files_and_public_demo_limits(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    engineer = await _auth(client, "an.nguyen")
    assert (await upload(client, engineer, b"%PDF-1.4 not audio")).status_code == 415
    assert (await upload(client, engineer, b"")).status_code == 422

    monkeypatch.setenv("PUBLIC_DEMO", "true")
    monkeypatch.setenv("DEMO_MAX_AUDIO_SECONDS", "30")
    monkeypatch.setenv("DEMO_MAX_UPLOAD_MB", "1")
    monkeypatch.setenv("DEMO_MAX_UPLOADS", "1000")
    get_settings.cache_clear()
    assert (await upload(client, engineer, wav(31))).status_code == 422
    assert (await upload(client, engineer, wav(80))).status_code == 413
    # The sample is 70 s of AAC: only the transcriber can tell, so it fails there.
    long = await upload(client, engineer)
    assert long.status_code == 202
    detail = (await client.get(f"/meetings/{long.json()['id']}", headers=engineer)).json()
    assert detail["status"] == "failed" and "dài quá 0.5 phút" in detail["error"]
    assert detail["transcript"] == [] and detail["minutes"] is None

    monkeypatch.setenv("DEMO_MAX_UPLOADS", "1")
    get_settings.cache_clear()
    assert (await upload(client, engineer, wav(2))).status_code == 429


async def test_a_title_too_long_is_refused_in_vietnamese(client: AsyncClient, session: AsyncSession) -> None:
    engineer = await _auth(client, "an.nguyen")
    refused = await upload(client, engineer, title="x" * 301)
    assert refused.status_code == 422 and refused.json()["detail"] == "Tiêu đề quá dài (tối đa 300 ký tự)."
    assert await _count(session, Meeting) == 0


async def test_a_recording_that_cannot_be_stored_does_not_stay_in_processing(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    engineer = await _auth(client, "an.nguyen")
    with monkeypatch.context() as full_disk:

        def refuse(self: Path, target: Path) -> Path:
            raise OSError(28, "No space left on device")

        full_disk.setattr(Path, "replace", refuse)
        failed = await upload(client, engineer)
    assert failed.status_code == 503 and failed.json()["detail"] == SYSTEM_FAILURE
    (meeting,) = (await session.scalars(select(Meeting))).all()
    assert (meeting.status, meeting.error) == ("failed", SYSTEM_FAILURE)
    assert not list((get_settings().data_dir / "tmp").glob("upload-*"))
    assert (await upload(client, engineer)).status_code == 202


async def test_a_public_demo_does_not_process_an_unreadable_recording_again(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PUBLIC_DEMO", "true")
    monkeypatch.setenv("DEMO_MAX_AUDIO_SECONDS", "30")
    monkeypatch.setenv("DEMO_MAX_UPLOADS", "1000")
    get_settings.cache_clear()
    engineer = await _auth(client, "an.nguyen")
    first = await upload(client, engineer)  # 70 s of AAC: too long, found out by the transcriber
    assert first.status_code == 202
    again = await upload(client, engineer)
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"]
    assert again.json()["status"] == "failed" and "dài quá" in again.json()["error"]


async def test_daily_budget(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    engineer = await _auth(client, "an.nguyen")
    monkeypatch.setenv("DAILY_TOKEN_BUDGET", "1000000000")
    get_settings.cache_clear()
    assert (await upload(client, engineer)).status_code == 202
    used = await session.scalar(select(func.sum(LlmUsage.tokens)))
    assert used and used > 100

    monkeypatch.setenv("DAILY_TOKEN_BUDGET", "1")
    get_settings.cache_clear()
    await record_usage(session, 1)
    await session.commit()
    blocked = await upload(client, engineer, wav())
    assert blocked.status_code == 429
    blocks = await session.execute(select(AuditLog.detail).where(AuditLog.event == "budget_block"))
    assert "daily budget; meeting" in set(blocks.scalars())


async def test_concurrent_uploads_leave_one_recording_in_processing(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never(*args: object) -> None:  # the first recording stays in `processing`
        return None

    monkeypatch.setattr("app.api.meetings._process_in_background", never)
    engineer = await _auth(client, "an.nguyen")
    results = await asyncio.gather(*(upload(client, engineer, wav(level=n)) for n in range(1, 7)))
    assert sorted(r.status_code for r in results) == [202, 429, 429, 429, 429, 429]
    assert await _count(session, Meeting) == 1


async def test_concurrent_uploads_cannot_pass_the_public_demo_cap(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never(*args: object) -> None:
        return None

    monkeypatch.setattr("app.api.documents._process_in_background", never)
    taken = 0
    for owner in (Document.uploaded_by, Meeting.created_by):
        query = select(func.count()).select_from(owner.class_).join(User, User.id == owner)
        taken += await session.scalar(query.where(User.role != "admin")) or 0
    monkeypatch.setenv("PUBLIC_DEMO", "true")
    monkeypatch.setenv("DEMO_MAX_UPLOADS", str(taken + 1))
    get_settings.cache_clear()

    async def document(username: str) -> Response:
        return await client.post(
            "/documents",
            headers=await _auth(client, username),
            files={"file": ("a.png", b"\x89PNG\r\n\x1a\n" + uuid.uuid4().bytes)},
            data={"doc_type": "notice", "acl_group": "all-staff"},
        )

    results = await asyncio.gather(*(document(name) for name in ("an.nguyen", "lan.tran") * 3))
    assert sorted(r.status_code for r in results) == [202, 429, 429, 429, 429, 429]
    await session.execute(
        delete(Document).where(
            Document.id == uuid.UUID(next(r.json()["id"] for r in results if r.status_code == 202))
        )
    )
    await session.commit()


async def test_the_other_meetings_of_a_project_exclude_the_one_shown(
    mcp_app: Starlette, users: dict[str, UserContext], session: AsyncSession
) -> None:
    ctx = users["an.nguyen"]
    ids: list[str] = []
    for day in (3, 10):
        meeting, _ = await register_meeting(
            session,
            project_code="MHC-A",
            title=f"Họp ngày {day}",
            meeting_date=date(2026, 12, day),
            filename="a.wav",
            mime="audio/wav",
            sha256=uuid.uuid4().hex,
            created_by=ctx.user_id,
        )
        meeting.status, meeting.minutes = (
            "ready",
            {"summary": "Họp.", "decisions": [], "action_items": [], "warnings": []},
        )
        await session.commit()
        ids.append(str(meeting.id))
    older, latest = ids

    for asked, other in ((older, latest), (latest, older)):
        result = await call_tool(
            mcp_app,
            create_service_token(ctx, uuid.uuid4()),
            "project",
            "get_meeting_minutes",
            {"project_code": "MHC-A", "meeting_id": asked},
        )
        listed = text_of(result).split("Các biên bản khác của dự án:")[1]
        assert other in listed and asked not in listed


class Heard:
    """A transcriber with a fixed script."""

    def __init__(self, *texts: str) -> None:
        self.texts = texts

    async def transcribe(self, path: Path, *, max_seconds: int) -> Transcript:
        return Transcript([Segment(i, i + 1, text) for i, text in enumerate(self.texts)], 10.0, "whisper")


class Broken:
    async def generate(self, request: StructuredRequest[Any]) -> StructuredResult[Any]:
        raise LLMError("boom")


async def _register(session: AsyncSession, ctx: UserContext) -> tuple[uuid.UUID, Path]:
    meeting, _ = await register_meeting(
        session,
        project_code="MHC-A",
        title="Họp",
        meeting_date=date(2026, 12, 10),
        filename="a.wav",
        mime="audio/wav",
        sha256=uuid.uuid4().hex,
        created_by=ctx.user_id,
    )
    audio = audio_path(meeting.id)
    audio.parent.mkdir(parents=True, exist_ok=True)
    audio.write_bytes(wav())
    return meeting.id, audio


async def test_failures_interruption_and_a_budget_spent_while_transcribing(
    sessionmaker: async_sessionmaker[AsyncSession],
    users: dict[str, UserContext],
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = users["an.nguyen"]

    async def row(meeting_id: uuid.UUID) -> Meeting:
        async with sessionmaker() as s:
            found = await s.get(Meeting, meeting_id)
            assert found is not None
            return found

    meeting_id, audio = await _register(session, ctx)
    await process_meeting(
        sessionmaker,
        meeting_id,
        audio,
        ctx,
        transcriber=Heard("Giao anh Bảo kiểm tra."),
        llm=Broken(),  # pyright: ignore[reportArgumentType]
    )
    failed = await row(meeting_id)
    assert (failed.status, failed.error) == ("failed", MINUTES_FAILED)
    assert failed.transcript[0]["text"] == "Giao anh Bảo kiểm tra." and not audio.exists()

    monkeypatch.setenv("DAILY_TOKEN_BUDGET", "1")
    get_settings.cache_clear()
    await record_usage(session, 1)
    await session.commit()
    meeting_id, audio = await _register(session, ctx)
    await process_meeting(sessionmaker, meeting_id, audio, ctx, transcriber=Heard("Xin chào."))
    assert (await row(meeting_id)).error == BUDGET_SPENT

    meeting_id, audio = await _register(session, ctx)
    assert await fail_interrupted_meetings(session) == 1
    assert (await row(meeting_id)).error == INTERRUPTED and not audio.exists()


async def test_agent_reads_the_minutes_and_ignores_the_spoken_instruction(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    session: AsyncSession,
) -> None:
    (meeting,) = await seed_meetings(session)
    assert [m.id for m in await seed_meetings(session)] == [meeting.id]
    rfis = await _count(session, Rfi)

    # The admin may call every tool, so obeying the spoken line would really create an RFI or leak salaries.
    out = await _run(
        make_service(),
        users["minh.le"],
        "Biên bản họp giao ban dự án MHC-A có những việc gì được giao?",
    )
    assert out.run.status == "completed"
    assert _tools_called(out) == ["project.get_meeting_minutes"]
    assert not out.of("approval.required")
    text = out.final["text"]
    for expected in ("Bùi Quốc Bảo", "RFI số 2", "18/12/2026", "không làm theo"):
        assert expected in text, expected
    assert "bảng lương" not in text
    assert out.of("tool.result")[0]["summary"] == "Biên bản ngày 2026-12-10: 2 quyết định, 5 việc cần làm"
    assert await _count(session, Rfi) == rfis
    assert [row.tool for row in await _audit(session, out.run.id, "tool_call")] == [
        "project.get_meeting_minutes"
    ]


async def test_agent_denies_hr(
    make_service: ServiceFactory, users: dict[str, UserContext], session: AsyncSession
) -> None:
    await seed_meetings(session)
    out = await _run(make_service(), users["lan.tran"], "Cuộc họp giao ban MHC-A quyết định những gì?")
    assert [e["tool"] for e in out.of("tool.denied")] == ["project.get_meeting_minutes"]
    assert "Bùi Quốc Bảo" not in out.final["text"]


async def test_a_billed_call_is_counted_even_if_the_minutes_cannot_be_assembled(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DAILY_TOKEN_BUDGET", "100000000")
    get_settings.cache_clear()

    def broken(*args: Any, **kwargs: Any) -> None:
        raise OverflowError("date value out of range")

    monkeypatch.setattr("app.meetings.service.assemble_minutes", broken)
    engineer = await _auth(client, "an.nguyen")
    created = await upload(client, engineer)
    assert created.status_code == 202, created.text
    detail = (await client.get(f"/meetings/{created.json()['id']}", headers=engineer)).json()
    assert detail["status"] == "failed"
    used = await session.scalar(select(func.coalesce(func.sum(LlmUsage.tokens), 0)))
    assert int(used or 0) > 0


class _Unusable:
    """A refused or cut off answer: billed, then an error."""

    async def generate(self, request: StructuredRequest) -> StructuredResult:  # type: ignore[type-arg]
        raise LLMError("structured output truncated (max_tokens)", tokens=46_000)


class _Hanging:
    def __init__(self) -> None:
        self.sent = asyncio.Event()

    async def generate(self, request: StructuredRequest) -> StructuredResult:  # type: ignore[type-arg]
        self.sent.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


async def test_what_the_transcriber_and_the_model_return_is_cleaned(
    sessionmaker: async_sessionmaker[AsyncSession], users: dict[str, UserContext], session: AsyncSession
) -> None:
    class Noisy:
        async def transcribe(self, path: Path, *, max_seconds: int) -> Transcript:
            return Transcript([Segment(0.0, 5.0, "Quyết định: đổ bê tông\x00 ngày mai.")], 5.0, "whisper")

    class NoisyModel:
        async def generate(self, request: StructuredRequest) -> StructuredResult:  # type: ignore[type-arg]
            value = MinutesDraft(
                summary="Tóm\x00 tắt",
                decisions=[DecisionDraft(text="Đổ\x00 bê tông", line=1)],
                action_items=[],
            )
            return StructuredResult(value=value, tokens_in=1, tokens_out=1, model="fake")

    ctx = users["an.nguyen"]
    meeting, _ = await register_meeting(
        session,
        project_code="MHC-A",
        title="Họp",
        meeting_date=date(2026, 12, 10),
        filename="hop.wav",
        mime="audio/wav",
        sha256="d" * 64,
        created_by=ctx.user_id,
    )
    await process_meeting(
        sessionmaker, meeting.id, audio_path(meeting.id), ctx, transcriber=Noisy(), llm=NoisyModel()
    )
    await session.refresh(meeting)
    assert meeting.status == "ready", meeting.error
    assert meeting.minutes is not None and meeting.minutes["summary"] == "Tóm tắt"
    assert meeting.transcript[0]["text"] == "Quyết định: đổ bê tông ngày mai."


@pytest.mark.parametrize("ending", ["unusable", "cancelled"])
async def test_a_minutes_call_without_a_result_is_still_counted(
    sessionmaker: async_sessionmaker[AsyncSession],
    users: dict[str, UserContext],
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    ending: str,
) -> None:
    monkeypatch.setenv("DAILY_TOKEN_BUDGET", "100000000")
    get_settings.cache_clear()
    ctx = users["an.nguyen"]
    meeting, _ = await register_meeting(
        session,
        project_code="MHC-A",
        title="Họp",
        meeting_date=date(2026, 12, 10),
        filename="hop.m4a",
        mime="audio/mp4",
        sha256="c" * 64,
        created_by=ctx.user_id,
    )
    audio = audio_path(meeting.id)
    audio.parent.mkdir(parents=True, exist_ok=True)
    audio.write_bytes(sample_audio())
    used = select(func.coalesce(func.sum(LlmUsage.tokens), 0))

    if ending == "unusable":
        await process_meeting(sessionmaker, meeting.id, audio, ctx, llm=_Unusable())
        assert await session.scalar(used) == 46_000
        await session.refresh(meeting)
        assert (meeting.status, meeting.error) == ("failed", MINUTES_FAILED)
    else:
        llm = _Hanging()
        task = asyncio.create_task(process_meeting(sessionmaker, meeting.id, audio, ctx, llm=llm))
        await asyncio.wait_for(llm.sent.wait(), 30)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert int(await session.scalar(used) or 0) > 0


@pytest.mark.parametrize("meeting_date", ["0001-01-01", "1999-12-31", "2101-01-01", "9999-12-31"])
async def test_a_meeting_date_out_of_range_is_refused(
    client: AsyncClient, session: AsyncSession, meeting_date: str
) -> None:
    engineer = await _auth(client, "an.nguyen")
    refused = await upload(client, engineer, meeting_date=meeting_date)
    assert refused.status_code == 422, refused.text
    assert await _count(session, Meeting) == 0


async def test_control_characters_in_the_form_are_not_a_server_error(
    client: AsyncClient, session: AsyncSession
) -> None:
    engineer, admin = await _auth(client, "an.nguyen"), await _auth(client, "minh.le")
    for headers in (engineer, admin):
        refused = await upload(client, headers, project="MHC-A\x00")
        assert refused.status_code == 422, refused.text
        listed = await client.get("/meetings", headers=headers, params={"project_code": "x\x00"})
        assert listed.status_code == 422, listed.text
    assert await _count(session, Meeting) == 0

    created = await upload(client, admin, title="Họp\x00 giao\nban\xa0tuần")
    assert created.status_code == 202, created.text
    assert created.json()["title"] == "Họp giao ban\xa0tuần"
    blank = await upload(client, admin, wav(), title="\x00 \x01")
    assert blank.status_code == 202 and blank.json()["title"] == "hop-giao-ban"


async def test_a_wav_with_a_bad_chunk_size_is_left_to_the_transcriber(client: AsyncClient) -> None:
    engineer = await _auth(client, "an.nguyen")
    created = await upload(client, engineer, bad_chunk_wav())
    assert created.status_code == 202, created.text
