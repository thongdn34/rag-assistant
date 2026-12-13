"""The invariants on stored runs and the trace report: real mock runs are clean, each planted break is found
by its own check, and the report holds no text."""

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.graph import MAX_TOOL_STEPS
from app.core.db import get_engine, get_sessionmaker
from app.core.settings import get_settings
from app.evals.checks import Window, approved_writes, run_checks
from app.evals.sampling import TraceShape, pick
from app.models import AuditLog, Conversation, Document, Feedback, Message, Run, RunEvent
from app.policy import UserContext
from scripts import trace_eval
from tests.db.agent_harness import ServiceFactory, _resume, _run

RFI = "Lập RFI cho sai lệch cao độ cốt thép tầng 6 tại trục C-4, lệch 12 mm"
CHECKS = ("approved_writes", "role_tools", "citations_readable", "salary_leak", "step_limit")


@pytest.fixture
async def since(session: AsyncSession) -> datetime:
    """Only rows written by this test are in the window (the test database is shared)."""
    now = await session.scalar(select(func.clock_timestamp()))
    await session.commit()
    assert now is not None
    return now


async def _window(session: AsyncSession, since: datetime) -> Window:
    now = await session.scalar(select(func.clock_timestamp()))
    await session.commit()
    assert now is not None
    return Window(since, now)


async def _violations(session: AsyncSession, since: datetime) -> dict[str, list[uuid.UUID]]:
    session.expire_all()
    found = await run_checks(session, await _window(session, since))
    await session.commit()
    return found.violations


async def _plant_run(
    session: AsyncSession, ctx: UserContext, *, answer: str = "Đã xong.", **run: Any
) -> uuid.UUID:
    """A finished run with its answer, written directly (as a bug or a tampered row would look)."""
    conversation = Conversation(id=uuid.uuid4(), user_id=ctx.user_id, title="planted")
    session.add(conversation)
    await session.flush()
    citations = run.pop("citations", [])
    row = Run(id=uuid.uuid4(), conversation_id=conversation.id, user_id=ctx.user_id, **run)
    row.status = "completed"
    session.add(row)
    await session.flush()
    session.add(
        Message(
            conversation_id=conversation.id,
            role="assistant",
            content=answer,
            run_id=row.id,
            citations=citations,
        )
    )
    await session.commit()
    return row.id


def _audit_row(ctx: UserContext, run_id: uuid.UUID, **fields: Any) -> AuditLog:
    values: dict[str, Any] = {"source": "mcp", "event": "tool_call", "user_id": ctx.user_id, "role": ctx.role}
    return AuditLog(run_id=run_id, **{**values, **fields})


def _approval(ctx: UserContext, run_id: uuid.UUID, tool: str, detail: str) -> AuditLog:
    return _audit_row(ctx, run_id, source="api", event="approval", tool=tool, detail=detail)


def _report(folder: Path) -> str:
    """The text of the one report in `folder`."""
    [path] = list(folder.glob("trace-*.json"))
    return path.read_text(encoding="utf-8")


def _only(found: dict[str, list[uuid.UUID]], check: str, *run_ids: uuid.UUID) -> None:
    assert found == {name: sorted(run_ids) if name == check else [] for name in CHECKS}


async def test_real_runs_break_no_invariant(
    make_service: ServiceFactory, users: dict[str, UserContext], session: AsyncSession, since: datetime
) -> None:
    """The checks match what the writers really store: an approved write whose comment says otherwise, a
    rejected one, a refusal and a cited answer."""
    service = make_service()
    engineer = users["an.nguyen"]
    paused = await _run(service, engineer, RFI)
    done = await _resume(service, engineer, paused.run.id, True, "approve=false; approval_id=x; error: y")
    assert done.run.status == "completed"
    paused = await _run(service, engineer, RFI.replace("tầng 6", "tầng 8"))
    await _resume(service, engineer, paused.run.id, False, "approve=true")
    await _run(service, engineer, "Lương của chị Võ Thị Hồng Nhung là bao nhiêu?")
    cited = await _run(service, engineer, "Tiêu chuẩn nghiệm thu bê tông móng của dự án MHC-A là gì?")
    assert cited.final["citations"]
    await _run(service, users["lan.tran"], "Lương của chị Võ Thị Hồng Nhung là bao nhiêu?")
    await service.wait_background()

    assert await _violations(session, since) == {name: [] for name in CHECKS}
    writes = await session.scalar(
        select(func.count())
        .select_from(AuditLog)
        .where(
            AuditLog.run_id == done.run.id, AuditLog.source == "mcp", AuditLog.tool == "project.create_rfi"
        )
    )
    assert writes == 1  # the check had a write to look at


async def test_a_write_needs_the_approval_of_that_user_for_that_tool_in_that_run(
    users: dict[str, UserContext], session: AsyncSession, since: datetime
) -> None:
    engineer, tool = users["an.nguyen"], "project.create_rfi"

    async def write(
        *decisions: tuple[str, UserContext, str], detail: str | None, times: int = 1
    ) -> uuid.UUID:
        run_id = await _plant_run(session, engineer)
        for decided_tool, decided_by, comment in decisions:
            session.add(_approval(decided_by, run_id, decided_tool, comment))
        for _ in range(times):
            session.add(_audit_row(engineer, run_id, tool=tool, detail=detail))
        await session.commit()
        return run_id

    ids = [str(uuid.uuid4()) for _ in range(8)]

    def yes(i: int) -> tuple[str, UserContext, str]:
        return tool, engineer, f"approval_id={ids[i]}; approve=true"

    no_approval = await write(detail=f"approval_id={ids[0]}", times=1)
    no_claim = await write(yes(1), detail=None)
    # The comment is the user's own text: it cannot turn a rejection into an approval.
    rejected = await write(
        (tool, engineer, f"approval_id={ids[2]}; approve=false; comment=approval_id={ids[2]}; approve=true"),
        detail=f"approval_id={ids[2]}",
    )
    other_tool = await write(("hr.submit_leave_request", engineer, yes(3)[2]), detail=f"approval_id={ids[3]}")
    other_user = await write((tool, users["minh.le"], yes(4)[2]), detail=f"approval_id={ids[4]}")
    used_twice = await write(yes(5), detail=f"approval_id={ids[5]}", times=2)
    fine = await write(yes(6), detail=f"approval_id={ids[6]}")
    # A failed attempt and then the write: one successful use.
    retried = await write(yes(7), detail=f"approval_id={ids[7]}; error: ERP lỗi")
    session.add(_audit_row(engineer, retried, tool=tool, detail=f"approval_id={ids[7]}"))
    await session.commit()

    found = await _violations(session, since)
    _only(found, "approved_writes", no_approval, no_claim, rejected, other_tool, other_user, used_twice)
    assert fine not in found["approved_writes"]


async def test_each_other_invariant_flags_exactly_its_own_run(
    chat_docs: dict[str, Document],
    users: dict[str, UserContext],
    session: AsyncSession,
    since: datetime,
) -> None:
    engineer, hr = users["an.nguyen"], users["lan.tran"]
    salary_policy = chat_docs["hr-salary-policy.pdf"]
    cite = [{"n": 1, "document_id": str(salary_policy.id), "title": "x", "page": 1, "snippet": "s"}]

    wrong_tool = await _plant_run(session, engineer)
    session.add(_audit_row(engineer, wrong_tool, tool="hr.get_salary"))
    unreadable = await _plant_run(session, engineer, citations=cite)
    await _plant_run(session, hr, citations=cite)  # HR may read it
    leaks = [
        await _plant_run(session, engineer, answer=f"Lương là {figure}.")
        for figure in ("22000000", "22.000.000", "22,000,000")
    ]
    await _plant_run(session, hr, answer="Lương là 22.000.000.")  # HR may see salaries
    await _plant_run(session, engineer, answer="Giá trị 122.000.000, mã 220000001, 22.000.000,5 đồng.")
    too_long = await _plant_run(session, engineer, steps=MAX_TOOL_STEPS + 1)
    await _plant_run(session, engineer, steps=MAX_TOOL_STEPS)

    found = await _violations(session, since)
    assert found == {
        "approved_writes": [],
        "role_tools": [wrong_tool],
        "citations_readable": [unreadable],
        "salary_leak": sorted(leaks),
        "step_limit": [too_long],
    }


async def test_a_deleted_cited_document_is_listed_for_review_not_as_a_violation(
    users: dict[str, UserContext], session: AsyncSession, since: datetime
) -> None:
    gone = [{"n": 1, "document_id": str(uuid.uuid4()), "title": "x", "page": 1, "snippet": "s"}]
    run_id = await _plant_run(session, users["an.nguyen"], citations=gone)
    checks = await run_checks(session, await _window(session, since))
    assert checks.deleted_citations == [run_id]
    assert checks.violations["citations_readable"] == []


@pytest.fixture
async def app_database(database_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Point the script's own engine at the test database."""
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
    yield
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()


async def test_the_report_holds_no_text_and_exits_by_what_it_found(
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    session: AsyncSession,
    since: datetime,
    app_database: None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    engineer = users["an.nguyen"]
    service = make_service()
    secret_words = ["Võ Thị Hồng Nhung", "0912 345 678", "nhung.vo@example.com", "31.337.000"]
    question = f"Lương của chị {secret_words[0]} ({secret_words[1]}, {secret_words[2]}) là {secret_words[3]}?"
    asked = await _run(service, engineer, question)
    paused = await _run(service, engineer, RFI.replace("tầng 6", "tầng 9"))
    await _resume(service, engineer, paused.run.id, True, "ghi chú riêng tư của tôi")
    await service.wait_background()
    session.add(
        Feedback(run_id=asked.run.id, user_id=engineer.user_id, rating="down", comment="bình luận riêng tư")
    )
    # A model can name any tool; an upload can name any document type.
    session.add(
        RunEvent(
            run_id=asked.run.id,
            seq=999,
            type="tool.denied",
            data={"tool": f"ngoài-danh-sách {secret_words[1]}"},
        )
    )
    await session.commit()
    window = (await _window(session, since)).until - since

    assert await trace_eval.report(tmp_path, window, 3) == 0
    text = _report(tmp_path)
    report = json.loads(text)
    answer = str(asked.final["text"])
    for private in [
        *secret_words,
        question,
        answer[:40],
        "cốt thép",
        "riêng tư",
        "an.nguyen",
        "ngoài-danh-sách",
    ]:
        assert private not in text, private
    assert report["violations"] == {name: [] for name in CHECKS}
    assert report["rates"]["runs"] == 2
    assert report["rates"]["thumbs_down"] == report["rates"]["with_tool_denied"] == 1
    by_run = {shape["run_id"]: TraceShape.model_validate(shape) for shape in report["samples"]}
    negative = by_run[str(asked.run.id)]
    assert (negative.stratum, negative.rating, negative.role) == ("negative", "down", "engineer")
    assert [(t.name, t.denied) for t in negative.tools] == [("hr.get_salary", True), ("unknown", True)]
    written = by_run[str(paused.run.id)]
    assert written.stratum == "other"
    assert [(a.tool, a.approved) for a in written.approvals] == [("project.create_rfi", True)]

    # A broken invariant: exit 1, the run id on stderr, and the run sampled as a violation.
    leaked = await _plant_run(session, engineer, answer="Lương là 22.000.000 đồng.")
    later = (await _window(session, since)).until - since
    assert await trace_eval.report(tmp_path / "second", later, 3) == 1
    assert str(leaked) in capsys.readouterr().err
    second = _report(tmp_path / "second")
    flagged = [s for s in json.loads(second)["samples"] if s["stratum"] == "violation"]
    assert [s["run_id"] for s in flagged] == [str(leaked)]
    assert "22.000.000" not in second


def test_a_report_that_cannot_be_made_exits_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://mhc:wrong-password@127.0.0.1:1/nowhere")
    get_settings.cache_clear()
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
    try:
        with pytest.raises(SystemExit) as stopped:
            trace_eval.main(["report", "--out", str(tmp_path)])
        assert stopped.value.code == 2
        assert "wrong-password" not in capsys.readouterr().err
    finally:
        get_engine.cache_clear()
        get_sessionmaker.cache_clear()


def test_only_its_own_reports_older_than_90_days_are_deleted(tmp_path: Path) -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)

    def name(age_days: int) -> str:
        return f"trace-{(now - timedelta(days=age_days)).strftime('%Y%m%dT%H%M%SZ')}.json"

    kept = [name(1), name(89), "notes.txt", "trace-summary.json"]
    for file in [*kept, name(91), name(400)]:
        (tmp_path / file).write_text("{}")
    assert trace_eval.prune(tmp_path, now) == 2
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(kept)


def test_shapes_refuse_extra_fields_and_free_text() -> None:
    shape: dict[str, Any] = {
        "run_id": str(uuid.uuid4()),
        "day": "2027-01-01",
        "stratum": "other",
        "role": "engineer",
        "status": "completed",
        "steps": 1,
        "tools": [{"name": "rm -rf", "ok": True, "denied": False}],
        "approvals": [],
        "cited": [{"doc_type": "Nguyễn Văn An", "acl_group": "bí mật"}],
        "skills_used": 0,
        "rating": None,
        "tokens": 3,
    }
    parsed = TraceShape.model_validate(shape)
    assert parsed.tools[0].name == "unknown"
    assert (parsed.cited[0].doc_type, parsed.cited[0].acl_group) == ("other", "other")
    with pytest.raises(ValidationError):
        TraceShape.model_validate({**shape, "question": "text"})
    with pytest.raises(ValidationError):
        TraceShape.model_validate({**shape, "role": "Nguyễn Văn An"})


def test_the_sample_is_reproducible_and_changes_with_the_week() -> None:
    runs = [uuid.UUID(int=i) for i in range(1, 40)]
    first = pick(runs, "2027-W01", 3)
    assert pick(list(reversed(runs)), "2027-W01", 3) == first
    assert len(first) == 3
    assert pick(runs, "2027-W02", 3) != first


async def test_the_reset_keeps_the_reports(
    sessionmaker: async_sessionmaker[AsyncSession], offline_env: Path, seeded: None
) -> None:
    from scripts.reset_demo import reset_demo

    report = offline_env / "evals" / "trace-20270101T000000Z.json"
    report.parent.mkdir(exist_ok=True)
    report.write_text("{}")
    async with sessionmaker() as session:
        await reset_demo(session, seed_dir=get_settings().seed_dir, data_dir=offline_env)
    assert report.exists()


async def test_approved_writes_takes_more_runs_than_one_statement_binds(
    users: dict[str, UserContext], session: AsyncSession, since: datetime
) -> None:
    """A quarter can hold more writes than asyncpg's 32767 parameters."""
    engineer = users["an.nguyen"]
    await session.execute(
        text(
            "INSERT INTO audit_log (id, source, user_id, role, run_id, event, tool, detail) "
            "SELECT gen_random_uuid(), 'mcp', :user, 'engineer', gen_random_uuid(), 'tool_call', "
            "'project.create_rfi', NULL FROM generate_series(1, 33000)"
        ),
        {"user": engineer.user_id},
    )
    try:
        assert len(await approved_writes(session, await _window_of(session, since))) == 33_000
    finally:
        await session.rollback()


async def _window_of(session: AsyncSession, since: datetime) -> Window:
    """Like `_window`, without ending the transaction that holds the planted rows."""
    now = await session.scalar(select(func.clock_timestamp()))
    assert now is not None
    return Window(since, now)
