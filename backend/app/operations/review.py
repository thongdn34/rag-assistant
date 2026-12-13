"""The quarterly access review and audit check (SPEC §13; `scripts/quarterly_review.py`).

Markdown for a person to read, decide on and sign: who has access and whether it is what `app/policy` would
give, whether every write that ran was approved (the checks of `app/evals/checks.py`), a sample of the audit
log, and the settings in force. It compares stored rows with the current policy; it is not tamper evidence.
The report holds names and redacted arguments. Everything a user or a model could have written is put in a
code span on one line, so none of it can add a heading, a row or a signature to the report.
"""

import random
import re
import unicodedata
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import canonical_json
from app.audit.cost import BUDGET_TZ
from app.core.settings import Settings
from app.evals.checks import APPROVAL_TOOLS, Window, approved_writes, role_tools
from app.learning.gate import content_sha256
from app.models import AuditLog, AuthSession, Department, Experience, Skill, SkillEval, User
from app.operations.retention import Periods
from app.policy import (
    ROLES,
    TOOL_NAMES,
    Role,
    UserContext,
    acl_groups_for,
    allowed_tools,
    project_codes_for,
    readable_acl_groups,
    readable_project_codes,
    requires_approval,
)

SAMPLE_SIZE = 25
_QUARTER = re.compile(r"(\d{4})-Q([1-4])")
_CELL_CHARS = 200
SIGN_OFF = """## Sign-off

Reviewer:

Date:

Decisions on each flag and violation:
"""


def quarter_window(quarter: str) -> Window:
    """The calendar quarter `YYYY-Qn` in Vietnam time, as a half-open window."""
    found = _QUARTER.fullmatch(quarter)
    if not found:
        raise ValueError("use a quarter such as 2027-Q1")
    year, number = int(found.group(1)), int(found.group(2))
    since = datetime(year, 3 * number - 2, 1, tzinfo=BUDGET_TZ)
    next_year, next_month = (year + 1, 1) if number == 4 else (year, 3 * number + 1)
    return Window(since, datetime(next_year, next_month, 1, tzinfo=BUDGET_TZ))


def code(value: object) -> str:
    """`value` as an inline code span that stays one line and inside its table cell."""
    if value is None or value == "":
        return "-"
    flat = "".join(" " if unicodedata.category(char)[0] in "CZ" else char for char in str(value))
    flat = " ".join(flat.split()).replace("`", "'").replace("|", "\\|")
    if len(flat) > _CELL_CHARS:
        flat = flat[:_CELL_CHARS] + "…"
    return f"`{flat}`" if flat else "-"


def _when(value: datetime | None, missing: str = "-") -> str:
    return missing if value is None else value.astimezone(BUDGET_TZ).strftime("%Y-%m-%d %H:%M")


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    if not rows:
        return ["None.", ""]
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return [*lines, ""]


def _listed(values: Sequence[str]) -> str:
    return ", ".join(code(value) for value in values) or "none"


@dataclass(frozen=True, slots=True)
class Review:
    markdown: str
    violations: dict[str, list[uuid.UUID]]
    """Failed checks of section 4; empty when nothing failed."""


async def _coverage(session: AsyncSession, window: Window, now: datetime) -> list[str]:
    first: datetime | None = await session.scalar(select(func.min(AuditLog.ts)))
    last: datetime | None = await session.scalar(select(func.max(AuditLog.ts)))
    reasons: list[str] = []
    if first is None:
        reasons.append("the audit log is empty")
    elif first > window.since:
        reasons.append("the audit log starts after the quarter did (a reset or retention removed rows)")
    if now < window.until:
        reasons.append("the quarter has not ended")
    lines = [
        "## 1. Coverage",
        "",
        f"Audit rows from {_when(first, 'none')} to {_when(last, 'none')}.",
        "",
    ]
    if reasons:
        lines += [f"**INCOMPLETE:** {'; '.join(reasons)}. This is not a review of the whole quarter.", ""]
    else:
        lines += ["The log starts before the quarter. Rows removed inside it cannot be detected.", ""]
    return lines


async def _accounts(session: AsyncSession, window: Window, settings: Settings, now: datetime) -> list[str]:
    users = (
        await session.execute(
            select(User, Department.code)
            .join(Department, Department.id == User.department_id)
            .order_by(User.role, User.username)
        )
    ).all()
    sessions = dict(
        (
            await session.execute(
                select(AuthSession.user_id, func.count())
                .where(AuthSession.expires_at > now)
                .group_by(AuthSession.user_id)
            )
        ).all()
    )
    logins = dict(
        (
            await session.execute(
                select(AuditLog.user_id, func.max(AuditLog.ts))
                .where(AuditLog.event == "login")
                .group_by(AuditLog.user_id)
            )
        ).all()
    )
    events = Counter(
        {
            (user_id, event): number
            for user_id, event, number in (
                await session.execute(
                    select(AuditLog.user_id, AuditLog.event, func.count())
                    .where(AuditLog.ts >= window.since, AuditLog.ts < window.until)
                    .group_by(AuditLog.user_id, AuditLog.event)
                )
            ).all()
        }
    )
    accounts: list[list[str]] = []
    reach: list[list[str]] = []
    flags: list[str] = []
    for user, department in users:
        role = cast(Role, user.role)
        ctx = UserContext(
            user_id=user.id,
            username=user.username,
            role=role,
            department_code=department,
            project_codes=tuple(user.project_codes),
            acl_groups=tuple(user.acl_groups),
        )
        seen = [found for found in (user.last_login_at, logins.get(user.id)) if found is not None]
        live = sessions.get(user.id, 0)
        accounts.append(
            [
                code(user.username),
                code(user.full_name),
                role,
                code(department),
                f"sso {code(user.external_id[:8])}" if user.external_id else "demo",
                f"since {_when(user.disabled_at)}" if user.disabled_at else "no",
                _when(max(seen) if seen else None, "none recorded"),
                _when(user.directory_synced_at),
                str(live),
            ]
        )
        projects = readable_project_codes(ctx)
        reach.append(
            [
                code(user.username),
                _listed(user.project_codes),
                _listed(user.acl_groups),
                "every project" if projects is None else _listed(projects),
                _listed(readable_acl_groups(ctx)),
                str(events[user.id, "approval"]),
                str(events[user.id, "tool_denied"] + events[user.id, "access_denied"]),
            ]
        )
        given = project_codes_for(role, user.project_codes)
        if set(user.project_codes) != set(given):
            flags.append(
                f"{code(user.username)}: projects {_listed(user.project_codes)}, "
                f"the policy gives a {role} {_listed(given)}"
            )
        expected = acl_groups_for(role, user.project_codes)
        if set(user.acl_groups) != set(expected):
            flags.append(
                f"{code(user.username)}: ACL groups {_listed(user.acl_groups)}, "
                f"the policy gives {_listed(expected)}"
            )
        if user.disabled_at and live:
            flags.append(f"{code(user.username)}: disabled with {live} live session(s)")

    by_name = {user.username: user for user, _ in users}
    teams: list[list[str]] = []
    for object_id, username in sorted(settings.teams_user_map.items()):
        mapped = by_name.get(username)
        teams.append([code(f"{object_id[:8]}…"), code(username)])
        if mapped is None:
            flags.append(f"Teams map entry {code(f'{object_id[:8]}…')} names no user: {code(username)}")
        elif mapped.disabled_at:
            flags.append(f"Teams map entry names a disabled account: {code(username)}")

    admins = [user.username for user, _ in users if user.role == "admin" and not user.disabled_at]
    lines = ["## 2. Accounts", "", f"Admin accounts that are not disabled: {_listed(admins)}.", ""]
    lines += _table(
        [
            "user",
            "name",
            "role",
            "department",
            "sign-on",
            "disabled",
            "last login",
            "directory read",
            "sessions",
        ],
        accounts,
    )
    lines += _table(
        ["user", "projects", "ACL groups", "reads projects", "reads ACL", "approvals", "denials"], reach
    )
    lines += ["Approvals and denials are counted in the quarter. Times are Vietnam time.", ""]
    if settings.sign_on == "oidc":
        lines += ["With company sign-on an account without `sso` cannot sign in.", ""]
    lines += ["### Teams map", ""] + _table(["Entra object id", "user"], teams)
    lines += ["### Flags", ""]
    lines += [f"- [ ] {flag}" for flag in flags] or ["None."]
    return [*lines, ""]


def _matrix() -> list[str]:
    rows = [
        [
            code(tool),
            "yes" if requires_approval(tool) else "",
            *("x" if tool in allowed_tools(role) else "" for role in ROLES),
        ]
        for tool in TOOL_NAMES
    ]
    return ["## 3. Role to tool matrix", ""] + _table(["tool", "needs approval", *ROLES], rows)


async def _checks(session: AsyncSession, window: Window) -> tuple[list[str], dict[str, list[uuid.UUID]]]:
    failed = {
        "Every write the agent ran was approved by its user, once": await approved_writes(session, window),
        "Every tool the MCP server ran was allowed for the role": await role_tools(session, window),
    }
    lines = ["## 4. Write approvals and roles", "", "Every audit row of the quarter is checked.", ""]
    for name, run_ids in failed.items():
        lines.append(
            f"- {name}: {'**VIOLATION** in runs ' + _listed([str(r) for r in run_ids]) if run_ids else 'ok'}"
        )
    direct = (
        await session.execute(
            select(AuditLog.ts, User.username, AuditLog.tool)
            .outerjoin(User, User.id == AuditLog.user_id)
            .where(
                AuditLog.source == "api",
                AuditLog.event == "tool_call",
                AuditLog.tool.in_(APPROVAL_TOOLS),
                AuditLog.ts >= window.since,
                AuditLog.ts < window.until,
            )
            .order_by(AuditLog.ts)
        )
    ).all()
    lines += ["", "Saved directly by a user in the portal (their own action, no approval step):", ""]
    lines += _table(
        ["time", "user", "tool"], [[_when(ts), code(user), code(tool)] for ts, user, tool in direct]
    )
    return lines, {name: run_ids for name, run_ids in failed.items() if run_ids}


async def _audit_sample(session: AsyncSession, quarter: str, window: Window, size: int) -> list[str]:
    in_window = (AuditLog.ts >= window.since, AuditLog.ts < window.until)
    counts = dict(
        (
            await session.execute(
                select(AuditLog.event, func.count()).where(*in_window).group_by(AuditLog.event)
            )
        ).all()
    )
    lines = [
        "## 5. Audit log",
        "",
        "Rows in the quarter: "
        + (", ".join(f"{name} {n}" for name, n in sorted(counts.items())) or "none")
        + ".",
        f"Refused: {counts.get('access_denied', 0)} access_denied, "
        f"{counts.get('tool_denied', 0)} tool_denied.",
        "",
        "### Every admin action",
        "",
    ]
    admin = (
        await session.execute(
            select(AuditLog.ts, User.username, AuditLog.detail)
            .outerjoin(User, User.id == AuditLog.user_id)
            .where(*in_window, AuditLog.event == "admin_action")
            .order_by(AuditLog.ts, AuditLog.id)
        )
    ).all()
    lines += _table(
        ["time", "by", "what"],
        [
            [_when(ts), code(user) if user else "command line or job", code(detail)]
            for ts, user, detail in admin
        ],
    )
    ids = list(
        await session.scalars(
            select(AuditLog.id)
            .where(*in_window, AuditLog.event != "admin_action")
            .order_by(AuditLog.ts, AuditLog.id)
        )
    )
    # Seeded by the quarter, so the same rows can be drawn again while they exist.
    drawn = random.Random(quarter).sample(ids, min(size, len(ids)))
    rows = (
        await session.execute(
            select(AuditLog, User.username)
            .outerjoin(User, User.id == AuditLog.user_id)
            .where(AuditLog.id.in_(drawn))
            .order_by(AuditLog.ts, AuditLog.id)
        )
    ).all()
    lines += [f"### Sample of {len(drawn)} of the other {len(ids)} rows", ""]
    lines += _table(
        ["time", "user", "source", "event", "tool", "arguments (redacted)", "run"],
        [
            [
                _when(row.ts),
                code(username),
                row.source,
                row.event,
                code(row.tool),
                code(None if row.args_redacted is None else canonical_json(row.args_redacted)),
                code(row.run_id),
            ]
            for row, username in rows
        ],
    )
    return lines


async def _learned(session: AsyncSession) -> list[str]:
    skills = (
        await session.execute(
            select(Skill, User.username)
            .outerjoin(User, User.id == Skill.approved_by)
            .where(Skill.status == "approved")
            .order_by(Skill.name, Skill.version)
        )
    ).all()
    rows: list[list[str]] = []
    for skill, approver in skills:
        replay = (
            await session.execute(
                select(SkillEval.passed, SkillEval.model, SkillEval.created_at)
                .where(SkillEval.skill_id == skill.id, SkillEval.content_sha256 == content_sha256(skill))
                .order_by(SkillEval.created_at.desc())
                .limit(1)
            )
        ).first()
        said = "none for this content"
        if replay is not None:
            outcome = "passed" if replay.passed else "failed"
            said = f"{outcome} on {code(replay.model)}, {_when(replay.created_at)}"
        rows.append(
            [code(skill.name), str(skill.version), code(skill.department_scope), code(approver), said]
        )
    experiences = await session.scalar(
        select(func.count()).select_from(Experience).where(Experience.status == "approved")
    )
    lines = ["## 6. Learned content in use", "", "Approved skills (put into prompts):", ""]
    lines += _table(["skill", "version", "department", "approved by", "latest replay"], rows)
    return [*lines, f"Approved experiences: {experiences or 0}.", ""]


def _settings_in_force(settings: Settings) -> list[str]:
    previous = "no"
    if settings.accepted_previous_jwt_secret is not None:
        previous = f"until {_when(settings.jwt_secret_previous_expires_at)}"
    values = [
        ("APP_ENV", settings.app_env),
        ("sign-on", settings.sign_on),
        ("PUBLIC_DEMO", settings.public_demo),
        ("retention, days", Periods.from_settings(settings).describe()),
        ("previous JWT key accepted", previous),
        ("JWT_TTL_MINUTES", settings.jwt_ttl_minutes),
        ("SSO_SESSION_MINUTES", settings.sso_session_minutes),
        ("TEAMS_ENABLED", settings.teams_enabled),
        ("TEAMS_DIRECTORY_MAX_AGE_HOURS", settings.teams_directory_max_age_hours),
        ("SKILL_EVAL_REQUIRED", settings.skill_eval_required),
        ("LANGFUSE_CAPTURE_CONTENT", settings.langfuse_capture_content),
    ]
    lines = [
        "## 7. Settings in force",
        "",
        "As this process read them today; they may have been different during the quarter.",
        "",
    ]
    return lines + _table(["setting", "value"], [[name, str(value)] for name, value in values])


async def build_review(
    session: AsyncSession, quarter: str, *, settings: Settings, sample_size: int = SAMPLE_SIZE
) -> Review:
    window = quarter_window(quarter)
    now: datetime = await session.scalar(select(func.clock_timestamp()))  # pyright: ignore[reportAssignmentType]
    now = now.astimezone(UTC)
    checks, violations = await _checks(session, window)
    lines = [
        f"# Access review and audit check, {quarter}",
        "",
        f"Generated {_when(now)} (Vietnam time). It holds names and redacted arguments: keep it out of git",
        "and out of public issues. A consistency check, not tamper evidence: anyone with write access to the",
        "database can change what it reads.",
        "",
        *await _coverage(session, window, now),
        *await _accounts(session, window, settings, now),
        *_matrix(),
        *checks,
        *await _audit_sample(session, quarter, window, sample_size),
        *await _learned(session),
        *_settings_in_force(settings),
        SIGN_OFF,
    ]
    return Review("\n".join(lines), violations)
