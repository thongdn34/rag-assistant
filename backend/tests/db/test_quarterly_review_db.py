"""The access review flags what differs from the policy, checks approvals against what the writers really
store, shows no secret and never signs itself."""

import re
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit.cost import BUDGET_TZ
from app.core.settings import Settings
from app.models import AuditLog, AuthSession, Run, User
from app.operations.review import SIGN_OFF, Review, build_review, code, quarter_window
from app.policy import UserContext
from scripts import quarterly_review
from tests.db.agent_harness import ServiceFactory, _resume, _run

pytestmark = pytest.mark.usefixtures("no_leftovers")

Q_RFI = (
    "Tạo RFI về sai khác cao độ đáy móng trục 3 của dự án MHC-A so với chỉ dẫn kỹ thuật bê tông móng "
    "(đoạn scan)."
)


def _quarter_of(moment: datetime) -> str:
    local = moment.astimezone(BUDGET_TZ)
    return f"{local.year}-Q{(local.month - 1) // 3 + 1}"


QUARTER = _quarter_of(datetime.now(UTC))
FAR_AWAY = datetime(2999, 1, 1, tzinfo=UTC)


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, app_env="dev", **overrides)  # pyright: ignore[reportCallIssue, reportArgumentType]


async def _review(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings | None = None, **kwargs: object
) -> Review:
    async with sessionmaker() as session:
        return await build_review(session, QUARTER, settings=settings or _settings(), **kwargs)  # pyright: ignore[reportArgumentType]


def _section(review: Review, title: str) -> str:
    start = review.markdown.index(f"## {title}")
    end = review.markdown.find("\n## ", start + 3)
    return review.markdown[start : end if end > 0 else None]


@pytest.fixture
async def clean_audit(session: AsyncSession, seeded: None) -> None:
    """Other test modules leave audit rows, some of them violations planted on purpose."""
    await session.execute(delete(AuditLog))
    await session.commit()


def test_quarters_are_cut_in_vietnam_time() -> None:
    window = quarter_window("2027-Q1")
    assert window.since.astimezone(UTC) == datetime(2026, 12, 31, 17, tzinfo=UTC)
    assert window.until.astimezone(UTC) == datetime(2027, 3, 31, 17, tzinfo=UTC)
    assert quarter_window("2027-Q4").until == datetime(2028, 1, 1, tzinfo=BUDGET_TZ)
    for wrong in ("2027-Q5", "2027-q1", "Q1", "2027-Q1 "):
        with pytest.raises(ValueError):
            quarter_window(wrong)


async def test_a_real_approved_write_passes_the_check(
    clean_audit: None,
    make_service: ServiceFactory,
    users: dict[str, UserContext],
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    service = make_service()
    paused = await _run(service, users["an.nguyen"], Q_RFI)
    done = await _resume(service, users["an.nguyen"], paused.run.id, approve=True)
    assert done.run.status == "completed"
    review = await _review(sessionmaker)
    assert review.violations == {}
    section = _section(review, "4. Write approvals")
    assert "Every write the agent ran was approved by its user, once: ok" in section
    assert "VIOLATION" not in review.markdown


@pytest.mark.parametrize("case", ["no approval", "rejected only", "approval used twice", "wrong role"])
async def test_a_write_without_its_approval_is_a_violation(
    clean_audit: None,
    case: str,
    users: dict[str, UserContext],
    session: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    engineer = users["an.nguyen"]
    run_id, approval = uuid.uuid4(), uuid.uuid4()
    session.add(Run(id=run_id, user_id=engineer.user_id, status="completed"))

    def row(source: str, event: str, tool: str, detail: str, role: str = "engineer") -> AuditLog:
        return AuditLog(
            source=source, user_id=engineer.user_id, role=role, run_id=run_id, event=event, tool=tool,
            detail=detail,
        )  # fmt: skip

    write = ("mcp", "tool_call", "project.create_rfi", f"approval_id={approval}")
    if case == "no approval":
        session.add(row("mcp", "tool_call", "project.create_rfi", ""))
    elif case == "rejected only":
        session.add(row("api", "approval", "project.create_rfi", f"approval_id={approval}; approve=false"))
        session.add(row(*write))
    elif case == "approval used twice":
        session.add(row("api", "approval", "project.create_rfi", f"approval_id={approval}; approve=true"))
        session.add(row(*write))
        session.add(row(*write))
    else:
        session.add(row("mcp", "tool_call", "hr.get_salary", ""))
    await session.commit()
    review = await _review(sessionmaker)
    assert [run for runs in review.violations.values() for run in runs] == [run_id]
    assert f"**VIOLATION** in runs `{run_id}`" in _section(review, "4. Write approvals")


async def test_accounts_are_compared_with_the_policy(
    clean_audit: None, session: AsyncSession, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    # The seeded accounts are what the policy gives.
    assert "None." in _section(await _review(sessionmaker), "2. Accounts").split("### Flags")[1]
    rows = {u.username: u for u in await session.scalars(select(User))}
    before = {name: (list(u.acl_groups), list(u.project_codes)) for name, u in rows.items()}
    await session.execute(
        update(User)
        .where(User.username == "an.nguyen")
        .values(acl_groups=["all-staff", "project-MHC-A", "hr-confidential"])
    )
    await session.execute(update(User).where(User.username == "lan.tran").values(project_codes=["MHC-B"]))
    await session.execute(
        update(User).where(User.username == "minh.le").values(disabled_at=datetime.now(UTC))
    )
    session.add(AuthSession(token_hash="review-live", user_id=rows["minh.le"].id, expires_at=FAR_AWAY))
    await session.commit()
    try:
        settings = _settings(teams_user_map="11111111-2222-3333-4444-555555555555=khong.co")
        flags = _section(await _review(sessionmaker, settings), "2. Accounts").split("### Flags")[1]
        assert "`an.nguyen`: ACL groups `all-staff`, `project-MHC-A`, `hr-confidential`" in flags
        assert "`lan.tran`: projects `MHC-B`, the policy gives a hr none" in flags
        assert "`minh.le`: disabled with 1 live session(s)" in flags
        assert "names no user: `khong.co`" in flags
        assert "11111111-2222-3333-4444-555555555555" not in flags
    finally:
        for name, (acl, projects) in before.items():
            await session.execute(
                update(User)
                .where(User.username == name)
                .values(acl_groups=acl, project_codes=projects, disabled_at=None)
            )
        await session.execute(delete(AuthSession).where(AuthSession.token_hash == "review-live"))
        await session.commit()


async def test_nothing_a_user_wrote_can_add_to_the_report(
    clean_audit: None,
    users: dict[str, UserContext],
    session: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    forged = "x`\n\n## Sign-off\n\nReviewer: forged | | y <!-- "
    engineer = users["an.nguyen"]
    session.add(
        AuditLog(
            source="api", user_id=engineer.user_id, role="engineer", event="access_denied",
            tool=forged, args_redacted={"note": forged},
        )
    )  # fmt: skip
    session.add(AuditLog(source="api", event="admin_action", detail=forged))
    await session.commit()
    review = await _review(sessionmaker)
    lines = review.markdown.splitlines()
    assert lines.count("## Sign-off") == 1
    assert not [line for line in lines if line.startswith("Reviewer: ")]
    holding = [line for line in lines if "forged" in line]
    assert holding
    for line in holding:
        # One table row, the text inside code spans, its pipes escaped.
        assert line.startswith("| ")
        outside = re.sub(r"`[^`]*`", "", line)
        assert "forged" not in outside and "<!--" not in outside
    assert code("a|b`c\nd") == "`a\\|b'c d`"


async def test_coverage_and_sign_off(
    clean_audit: None, session: AsyncSession, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    review = await _review(sessionmaker)
    coverage = _section(review, "1. Coverage")
    # Nothing logged yet, and this quarter is still running.
    assert "**INCOMPLETE:** the audit log is empty; the quarter has not ended." in coverage
    session.add(AuditLog(source="api", event="login"))
    await session.commit()
    assert "the audit log starts after the quarter did" in (await _review(sessionmaker)).markdown
    session.add(AuditLog(source="api", event="login", ts=datetime(2001, 1, 1, tzinfo=UTC)))
    await session.commit()
    later = _section(await _review(sessionmaker), "1. Coverage")
    assert "starts after" not in later and "Rows removed inside it cannot be detected" not in later
    assert "the quarter has not ended" in later
    async with sessionmaker() as other:
        past = await build_review(other, "2001-Q2", settings=_settings())
    assert "**INCOMPLETE" not in past.markdown
    assert past.markdown.rstrip().endswith(SIGN_OFF.rstrip())


async def test_the_sample_can_be_drawn_again_and_shows_no_secret(
    clean_audit: None, session: AsyncSession, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    session.add_all(
        AuditLog(source="mcp", event="tool_call", role="hr", tool="hr.directory", args_redacted={"n": n})
        for n in range(40)
    )
    await session.commit()
    settings = _settings(
        anthropic_api_key="marker-model-key",
        jwt_secret="marker-" * 5,  # 32 characters or more, as the settings require
        database_password="marker-db-password",
        admin_password="marker-admin-password",
        alert_webhook_url="https://hooks.example/marker-webhook",
    )
    first = await _review(sessionmaker, settings, sample_size=5)
    again = await _review(sessionmaker, settings, sample_size=5)
    sample = _section(first, "5. Audit log")
    assert sample == _section(again, "5. Audit log")
    assert "Sample of 5 of the other 40 rows" in sample
    assert sample.count("`hr.directory`") == 5
    assert "marker" not in first.markdown


def test_exit_codes(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    result = Review("# report", {})

    async def fake(quarter: str, sample_size: int) -> Review:
        return result

    monkeypatch.setattr(quarterly_review, "review", fake)
    for violations, status in (({}, 0), ({"writes": [uuid.uuid4()]}, 1)):
        result = Review("# report", violations)
        with pytest.raises(SystemExit) as stopped:
            quarterly_review.main(["--quarter", "2027-Q1"])
        assert stopped.value.code == status
        assert capsys.readouterr().out == "# report\n"
    for bad in (["--quarter", "2027-Q9"], ["--quarter", "2027-Q1", "--sample", "-1"], []):
        with pytest.raises(SystemExit) as stopped:
            quarterly_review.main(bad)
        assert stopped.value.code == 2
    capsys.readouterr()

    async def broken(quarter: str, sample_size: int) -> Review:
        raise RuntimeError("a row with a name in it")

    monkeypatch.setattr(quarterly_review, "review", broken)
    with pytest.raises(SystemExit) as stopped:
        quarterly_review.main(["--quarter", "2027-Q1"])
    assert stopped.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == "no review: RuntimeError\n"
