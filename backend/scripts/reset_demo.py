"""Reset the demo database to its freshly seeded state, then re-run the (idempotent) seed.

Deletes every conversation, message, run (+ steps, events, feedback, LangGraph checkpoints), learned
skill and experience, acceptance record, meeting minutes, browser agent run (+ screenshot), the leave
requests and RFIs created by runs (`created_by_run IS NOT NULL`), documents that are not in the seed
manifest (+ their files under `DATA_DIR`) and the audit log. The seed then restores reference rows (leave
balances, …). Folders under
`DATA_DIR/uploads` and `DATA_DIR/pages` that belong to no document (an upload cut off before its row was
written) are deleted too, and so are temporary upload copies (`DATA_DIR/tmp`), recordings and screenshots.

A document is kept only when it is a manifest entry as the seed stores it: same bytes, same ACL group and
project, uploaded by an admin (or no uploader). Anyone can download a seed file from the repository and
upload it elsewhere under their own title; that copy is deleted like any other upload.

It refuses a database that holds SSO users (`users.external_id`), and exits 1 when the re-seed leaves a seed
document unindexed.

Run: `uv run python -m scripts.reset_demo --yes` (host, from backend/) or
`python -m scripts.reset_demo --yes` (api container); `make reset-demo` wraps the latter.
"""

import argparse
import asyncio
import shutil
import sys
import uuid
from pathlib import Path

from sqlalchemy import Delete, delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.accounts import has_sso_users
from app.core.db import dispose_engine, get_sessionmaker
from app.core.settings import get_settings
from app.erp.service import SCREENSHOT_DIR
from app.ingestion.pipeline import data_dir as default_data_dir
from app.ingestion.pipeline import sha256_file
from app.meetings.service import AUDIO_DIR
from app.models import (
    AcceptanceRecord,
    AuditLog,
    Conversation,
    Document,
    ErpRun,
    Experience,
    Feedback,
    LeaveRequest,
    Meeting,
    Message,
    Rfi,
    Run,
    RunEvent,
    RunStep,
    Skill,
    UsedApproval,
    User,
)
from scripts.seed import load_manifest, seed_all, unready_message

CHECKPOINT_SCHEMA = "langgraph"
CHECKPOINT_KEEP = {"checkpoint_migrations"}


def seed_keys(seed_dir: Path) -> set[tuple[str, str, str | None]]:
    """(sha256, ACL group, project) of every document listed in the seed manifest (what a reset keeps)."""
    return {
        (sha256_file(seed_dir / entry.file), entry.acl_group, entry.project_code)
        for entry in load_manifest(seed_dir)
        if (seed_dir / entry.file).is_file()
    }


async def _uploaded_documents(session: AsyncSession, seed_dir: Path) -> list[uuid.UUID]:
    """Ids of the documents a reset deletes: everything that is not a seeded manifest entry."""
    keep = seed_keys(seed_dir)
    admins = set((await session.execute(select(User.id).where(User.role == "admin"))).scalars())
    rows = await session.execute(
        select(Document.id, Document.sha256, Document.acl_group, Document.project_code, Document.uploaded_by)
    )
    return [
        row.id
        for row in rows
        if (row.sha256, row.acl_group, row.project_code) not in keep
        or (row.uploaded_by is not None and row.uploaded_by not in admins)
    ]


async def _count_delete(session: AsyncSession, statement: Delete) -> int:
    result = await session.execute(statement)
    return int(getattr(result, "rowcount", 0) or 0)


async def _clear_checkpoints(session: AsyncSession) -> int:
    tables = (
        await session.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = :schema AND table_type = 'BASE TABLE'"
            ),
            {"schema": CHECKPOINT_SCHEMA},
        )
    ).scalars()
    total = 0
    for table in sorted(set(tables) - CHECKPOINT_KEEP):
        result = await session.execute(text(f'DELETE FROM "{CHECKPOINT_SCHEMA}"."{table}"'))
        total += int(getattr(result, "rowcount", 0) or 0)
    return total


def _remove_files(root: Path, document_ids: list[str]) -> int:
    removed = 0
    for document_id in document_ids:
        for folder in (root / "uploads" / document_id, root / "pages" / document_id):
            if folder.is_dir():
                shutil.rmtree(folder, ignore_errors=True)
                removed += 1
    return removed


def _remove_orphans(root: Path, document_ids: set[str]) -> int:
    removed = 0
    for parent in (root / "uploads", root / "pages"):
        for folder in parent.iterdir() if parent.is_dir() else ():
            if folder.is_dir() and folder.name not in document_ids:
                shutil.rmtree(folder, ignore_errors=True)
                removed += 1
    return removed


class NotADemoDatabase(Exception):
    """The database holds SSO users: this is not demo data, and the reset would delete its audit log."""


async def reset_demo(session: AsyncSession, *, seed_dir: Path, data_dir: Path) -> dict[str, int]:
    """Delete demo-created rows (one transaction) and files; returns deleted counts per item.

    Raises `NotADemoDatabase` before deleting anything when an SSO user exists, however it was started.
    """
    if await has_sso_users(session):
        raise NotADemoDatabase("this database holds SSO users; reset_demo only resets demo data")
    counts: dict[str, int] = {}
    # Rows pointing at runs with ON DELETE SET NULL go first, while `created_by_run` is still set.
    counts["rfis"] = await _count_delete(session, delete(Rfi).where(Rfi.created_by_run.is_not(None)))
    counts["leave_requests"] = await _count_delete(
        session, delete(LeaveRequest).where(LeaveRequest.created_by_run.is_not(None))
    )
    counts["acceptance_records"] = await _count_delete(session, delete(AcceptanceRecord))
    counts["meetings"] = await _count_delete(session, delete(Meeting))
    counts["erp_runs"] = await _count_delete(session, delete(ErpRun))
    counts["feedback"] = await _count_delete(session, delete(Feedback))
    counts["skills"] = await _count_delete(session, delete(Skill))
    counts["experiences"] = await _count_delete(session, delete(Experience))
    counts["run_events"] = await _count_delete(session, delete(RunEvent))
    counts["run_steps"] = await _count_delete(session, delete(RunStep))
    counts["messages"] = await _count_delete(session, delete(Message))
    counts["runs"] = await _count_delete(session, delete(Run))
    counts["conversations"] = await _count_delete(session, delete(Conversation))
    counts["checkpoint_rows"] = await _clear_checkpoints(session)
    extra = await _uploaded_documents(session, seed_dir)
    extra_ids = [str(document_id) for document_id in extra]
    counts["documents"] = await _count_delete(session, delete(Document).where(Document.id.in_(extra)))
    counts["audit_log"] = await _count_delete(session, delete(AuditLog))
    counts["used_approvals"] = await _count_delete(session, delete(UsedApproval))
    await session.commit()
    counts["document_folders"] = _remove_files(data_dir, extra_ids)
    remaining = (await session.execute(select(Document.id))).scalars()
    counts["orphan_folders"] = _remove_orphans(data_dir, {str(document_id) for document_id in remaining})
    shutil.rmtree(data_dir / AUDIO_DIR, ignore_errors=True)  # recordings a stopped server left behind
    shutil.rmtree(data_dir / SCREENSHOT_DIR, ignore_errors=True)  # browser agent screenshots
    shutil.rmtree(data_dir / "tmp", ignore_errors=True)  # uploads cut off before they were stored anywhere
    return counts


async def _main() -> None:
    settings = get_settings()
    try:
        async with get_sessionmaker()() as session:
            deleted = await reset_demo(session, seed_dir=settings.seed_dir, data_dir=default_data_dir())
            print("deleted:", ", ".join(f"{name}={count}" for name, count in deleted.items()))
            print("re-seeding…")
            summary = await seed_all(session)
    except NotADemoDatabase as exc:
        print(f"refusing to reset: {exc}", file=sys.stderr)
        sys.exit(2)
    finally:
        await dispose_engine()
    print("seed complete:", ", ".join(f"{name}={count}" for name, count in summary.counts.items()))
    if summary.unready:
        # The demo is left without documents to search: the nightly job and `make eval --reset` must know.
        print(unready_message(summary.unready, "the reset"), file=sys.stderr)
        sys.exit(1)
    print("demo reset done")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--yes", action="store_true", help="confirm deleting all demo activity")
    args = parser.parse_args(argv)
    if not args.yes:
        print(
            "refusing to reset without --yes (this deletes all conversations, runs, learning and audit rows)"
        )
        sys.exit(2)
    asyncio.run(_main())


if __name__ == "__main__":
    main()
