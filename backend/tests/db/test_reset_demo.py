"""`scripts.reset_demo`: demo activity is deleted, seed data and manifest documents are kept."""

import uuid
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import (
    AuditLog,
    Conversation,
    Document,
    Employee,
    ErpRun,
    LeaveBalance,
    LeaveRequest,
    Meeting,
    Message,
    Rfi,
    Run,
    RunEvent,
    RunStep,
    Skill,
    User,
)
from scripts import reset_demo as reset_script
from scripts.reset_demo import main, reset_demo, seed_keys
from scripts.seed import SeedSummary, seed_all


def _write_manifest(seed_dir: Path) -> bytes:
    content = b"%PDF-1.4 seed document"
    (seed_dir / "kept.pdf").write_bytes(content)
    (seed_dir / "manifest.yaml").write_text(
        "documents:\n  - file: kept.pdf\n    title: Kept\n    doc_type: spec\n    acl_group: all-staff\n",
        encoding="utf-8",
    )
    return content


async def _count(session: AsyncSession, model: type) -> int:
    return int((await session.execute(select(func.count()).select_from(model))).scalar_one())


def _document(sha256: str, uploaded_by: uuid.UUID) -> Document:
    return Document(
        id=uuid.uuid4(),
        title="Doc",
        filename="doc.pdf",
        mime="application/pdf",
        sha256=sha256,
        doc_type="spec",
        acl_group="all-staff",
        page_count=1,
        ocr_used=False,
        status="ready",
        uploaded_by=uploaded_by,
    )


async def test_reset_demo_deletes_activity_and_keeps_seed(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None, tmp_path: Path
) -> None:
    seed_dir = tmp_path / "seed"
    seed_dir.mkdir()
    _write_manifest(seed_dir)
    ((kept_hash, _, _),) = seed_keys(seed_dir)
    data_dir = tmp_path / "data"

    async with sessionmaker() as s:
        user = (await s.execute(select(User).where(User.username == "an.nguyen"))).scalar_one()
        employee = (await s.execute(select(Employee).where(Employee.id == user.employee_id))).scalar_one()
        admin = (await s.execute(select(User).where(User.username == "minh.le"))).scalar_one()
        conversation = Conversation(id=uuid.uuid4(), user_id=user.id, title="Demo")
        run = Run(id=uuid.uuid4(), conversation_id=conversation.id, user_id=user.id, status="completed")
        kept = _document(kept_hash, admin.id)
        extra = _document("f" * 64, user.id)
        # A visitor's upload of the seed file's own bytes: into another scope, or as the seeded scope's
        # row (when the seeded one had failed and was retried).
        elsewhere = _document(kept_hash, user.id)
        elsewhere.acl_group, elsewhere.title = "project-MHC-A", "visitor title"
        elsewhere.project_code = "MHC-A"
        other_project = _document(kept_hash, user.id)
        other_project.project_code, other_project.title = "MHC-B", "visitor title"
        s.add_all([conversation, kept, extra, elsewhere, other_project])
        await s.flush()
        s.add(run)
        await s.flush()
        s.add_all(
            [
                Message(conversation_id=conversation.id, role="user", content="Xin chào", run_id=run.id),
                RunStep(run_id=run.id, ord=1, kind="llm"),
                RunEvent(run_id=run.id, seq=1, type="run.started", data={}),
                Rfi(
                    project_code="MHC-A",
                    number=99,
                    title="Demo",
                    description="Demo",
                    status="open",
                    created_by_run=run.id,
                ),
                LeaveRequest(
                    employee_id=employee.id,
                    from_date=date(2026, 12, 1),
                    to_date=date(2026, 12, 2),
                    reason="Demo",
                    status="pending",
                    created_by_run=run.id,
                ),
                Skill(
                    name="Demo", description="d", when_to_use="w", steps_md="1. x", tools=[], status="draft"
                ),
                AuditLog(source="api", user_id=user.id, role="engineer", event="login"),
            ]
        )
        balance = (
            await s.execute(select(LeaveBalance).where(LeaveBalance.employee_id == employee.id))
        ).scalar_one()
        balance.used = 11
        await s.commit()
        extra_id = str(extra.id)
        kept_id = kept.id

    (data_dir / "uploads" / extra_id).mkdir(parents=True)
    (data_dir / "pages" / extra_id).mkdir(parents=True)
    (data_dir / "pages" / extra_id / "1.png").write_bytes(b"png")
    # Left by an upload that wrote its file but never its row; the kept document's folder stays.
    orphan = data_dir / "uploads" / str(uuid.uuid4())
    orphan.mkdir(parents=True)
    (orphan / "visitor.pdf").write_bytes(b"pdf")
    (data_dir / "pages" / str(uuid.uuid4())).mkdir(parents=True)
    (data_dir / "uploads" / str(kept_id)).mkdir(parents=True)
    # What Phase D keeps outside those folders: a recording, a screenshot, an upload cut off mid-way.
    leftovers = [data_dir / name for name in ("meeting-audio", "erp", "tmp")]
    for folder in leftovers:
        folder.mkdir()
        (folder / "visitor").write_bytes(b"visitor data")
    async with sessionmaker() as s:
        visitor = (await s.execute(select(User).where(User.username == "an.nguyen"))).scalar_one()
        s.add_all(
            [
                Meeting(
                    project_code="MHC-A",
                    title="Demo",
                    meeting_date=date(2026, 12, 10),
                    filename="demo.wav",
                    mime="audio/wav",
                    sha256="e" * 64,
                    status="ready",
                    created_by=visitor.id,
                ),
                ErpRun(
                    user_id=visitor.id,
                    kind="timesheet",
                    action="draft",
                    status="drafted",
                    entry={},
                    entry_sha256="e" * 64,
                ),
            ]
        )
        await s.commit()

    async with sessionmaker() as s:
        deleted = await reset_demo(s, seed_dir=seed_dir, data_dir=data_dir)
        await seed_all(s, documents=False)

    assert deleted["runs"] == 1 and deleted["conversations"] == 1 and deleted["messages"] == 1
    assert deleted["rfis"] == 1 and deleted["leave_requests"] == 1 and deleted["skills"] == 1
    assert deleted["documents"] == 3 and deleted["document_folders"] == 2
    assert deleted["audit_log"] >= 1
    assert deleted["erp_runs"] == 1 and deleted["meetings"] >= 1
    assert not [folder for folder in leftovers if folder.exists()]
    assert not (data_dir / "pages" / extra_id).exists()
    assert deleted["orphan_folders"] == 2
    assert [p.name for p in (data_dir / "uploads").iterdir()] == [str(kept_id)]
    assert list((data_dir / "pages").iterdir()) == []

    async with sessionmaker() as s:
        for model in (Run, Conversation, Message, RunStep, RunEvent, Skill, LeaveRequest, AuditLog, ErpRun):
            assert await _count(s, model) == 0, model
        assert await s.scalar(select(func.count()).where(Meeting.title == "Demo")) == 0
        assert await _count(s, Rfi) == 6  # seeded RFIs survive
        assert [d.id for d in (await s.execute(select(Document))).scalars()] == [kept_id]
        balance = (
            await s.execute(
                select(LeaveBalance)
                .join(User, User.employee_id == LeaveBalance.employee_id)
                .where(User.username == "an.nguyen")
            )
        ).scalar_one()
        assert balance.used == 4  # restored by the seed


async def test_reset_demo_deletes_a_visitor_copy_of_a_seed_file_in_the_seeded_scope(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None, tmp_path: Path
) -> None:
    seed_dir = tmp_path / "seed"
    seed_dir.mkdir()
    _write_manifest(seed_dir)
    ((kept_hash, _, _),) = seed_keys(seed_dir)
    async with sessionmaker() as s:
        await s.execute(delete(Document))
        user = (await s.execute(select(User).where(User.username == "an.nguyen"))).scalar_one()
        s.add(_document(kept_hash, user.id))
        await s.commit()
    async with sessionmaker() as s:
        deleted = await reset_demo(s, seed_dir=seed_dir, data_dir=tmp_path / "data")
        await seed_all(s, documents=False)
    assert deleted["documents"] == 1


def test_the_reset_fails_when_the_seed_leaves_a_document_unindexed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def deleted(session: AsyncSession, *, seed_dir: Path, data_dir: Path) -> dict[str, int]:
        return {"runs": 2}

    async def seeded_without(session: AsyncSession) -> SeedSummary:
        return SeedSummary(counts={"users": 3}, unready=["spec.pdf: failed"])

    monkeypatch.setattr(reset_script, "reset_demo", deleted)
    monkeypatch.setattr(reset_script, "seed_all", seeded_without)
    with pytest.raises(SystemExit) as stopped:
        main(["--yes"])
    assert stopped.value.code == 1
    out, err = capsys.readouterr()
    assert "demo reset done" not in out
    assert "spec.pdf: failed" in err and "run the reset again" in err


def test_reset_demo_requires_yes() -> None:
    with pytest.raises(SystemExit) as excinfo:
        main([])
    assert excinfo.value.code == 2
