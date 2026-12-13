"""Just-in-time provisioning: a validated ID token becomes (or updates) an app user (SPEC §7).

Users are keyed on issuer and object id, never on an e-mail address or a name. Every sign-in overwrites what
the directory says (name, role, department, projects, ACL groups).
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import user_context_from_row
from app.audit import record
from app.auth.sessions import delete_user_sessions
from app.core.logging import get_logger
from app.core.ratelimit import limiter
from app.core.text import storable
from app.models import Department, Employee, User
from app.policy import Grants, Refusal, UserContext

log = get_logger(__name__)

MAX_NAME_CHARS = 200
REFUSALS_PER_MINUTE = 5
_ATTEMPTS = 3


class SignInRefused(Exception):
    def __init__(self, code: str) -> None:
        """`code` is what the login page shows: `no_role` or `disabled`."""
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Identity:
    issuer: str
    object_id: str
    username: str
    full_name: str
    employee_code: str | None


def _clean(value: object) -> str:
    """One line of printable text, or nothing."""
    if not isinstance(value, str):
        return ""
    text = "".join(char if char.isprintable() else " " for char in str(storable(value)))
    return " ".join(text.split())[:MAX_NAME_CHARS]


def identity_from_claims(issuer: str, claims: Mapping[str, Any], employee_claim: str | None) -> Identity:
    object_id = str(claims["oid"])
    username = _clean(claims.get("preferred_username")).lower() or f"user-{object_id[:8]}"
    return Identity(
        issuer=issuer,
        object_id=object_id,
        username=username,
        full_name=_clean(claims.get("name")) or username,
        employee_code=_clean(claims.get(employee_claim)) or None if employee_claim else None,
    )


async def _existing(session: AsyncSession, identity: Identity) -> User | None:
    return await session.scalar(
        select(User)
        .where(User.external_issuer == identity.issuer, User.external_id == identity.object_id)
        .execution_options(populate_existing=True)
    )


async def _refuse(session: AsyncSession, identity: Identity, code: str, reason: str) -> None:
    """Audit a refused sign-in (capped, so retries cannot flood the log) and raise."""
    if limiter.hit(f"sso-refused:{identity.object_id}", REFUSALS_PER_MINUTE) is None:
        await record(
            session,
            source="api",
            ctx=None,
            event="access_denied",
            detail=f"oidc: {reason}; object id {identity.object_id}",
        )
    await session.commit()
    raise SignInRefused(code)


async def _withdraw(session: AsyncSession, identity: Identity) -> None:
    """The directory no longer gives this person a role: take away what an earlier sign-in gave."""
    user = await _existing(session, identity)
    if user is None:
        return
    user.project_codes = []
    user.acl_groups = []
    user.directory_synced_at = None
    await delete_user_sessions(session, user.id)


async def _username_for(session: AsyncSession, identity: Identity) -> str:
    taken = await session.scalar(select(User.id).where(User.username == identity.username))
    return identity.username if taken is None else f"{identity.username}#{identity.object_id[:8]}"


async def _employee_for(
    session: AsyncSession, identity: Identity, user_id: uuid.UUID | None
) -> uuid.UUID | None:
    """The employee record named by the directory's claim, unless another account holds it."""
    if identity.employee_code is None:
        return None
    employee_id = await session.scalar(select(Employee.id).where(Employee.code == identity.employee_code))
    if employee_id is None:
        return None
    holder = await session.scalar(select(User.id).where(User.employee_id == employee_id))
    if holder is not None and holder != user_id:
        log.warning("sso_employee_taken", object_id=identity.object_id)
        return None
    return employee_id


async def _upsert(
    session: AsyncSession, identity: Identity, grants: Grants, department_id: uuid.UUID
) -> None:
    user = await _existing(session, identity)
    now = datetime.now(UTC)
    directory = {
        "full_name": identity.full_name,
        "role": grants.role,
        "department_id": department_id,
        "employee_id": await _employee_for(session, identity, user.id if user else None),
        "project_codes": list(grants.project_codes),
        "acl_groups": list(grants.acl_groups),
        "last_login_at": now,
        "directory_synced_at": now,
    }
    if user is not None:
        await session.execute(update(User).where(User.id == user.id).values(**directory))
        return
    await session.execute(
        insert(User)
        .values(
            username=await _username_for(session, identity),
            external_issuer=identity.issuer,
            external_id=identity.object_id,
            **directory,
        )
        # Two first sign-ins of one person at the same moment: the second updates the first's row.
        .on_conflict_do_update(index_elements=["external_issuer", "external_id"], set_=directory)
    )


async def sign_in(session: AsyncSession, identity: Identity, grants: Grants | Refusal) -> UserContext:
    """Create or update the user and audit the sign-in.

    The caller creates the web session and commits. Raises `SignInRefused` (committed here) without a role,
    and for a disabled account; nothing is created for a person who never had access.
    """
    if isinstance(grants, str):
        await _withdraw(session, identity)
        await _refuse(session, identity, "no_role", grants)
    assert isinstance(grants, Grants)
    department_id = await session.scalar(
        select(Department.id).where(Department.code == grants.department_code)
    )
    if department_id is None:
        await _withdraw(session, identity)
        await _refuse(session, identity, "no_role", "unknown_department")
    assert department_id is not None

    old_role: str | None = None
    for attempt in range(1, _ATTEMPTS + 1):
        before = await _existing(session, identity)
        if before is not None and before.disabled_at is not None:
            await _refuse(session, identity, "disabled", "disabled")
        old_role = before.role if before else None
        try:
            async with session.begin_nested():
                await _upsert(session, identity, grants, department_id)
            break
        except IntegrityError:
            # Another sign-in took the username or the employee record in between: read again.
            if attempt == _ATTEMPTS:
                raise
    user = await _existing(session, identity)
    assert user is not None
    ctx = user_context_from_row(user, grants.department_code)
    detail = "oidc"
    if old_role is not None and old_role != grants.role:
        detail = f"oidc; role {old_role} -> {grants.role}"
    await record(session, source="api", ctx=ctx, event="login", detail=detail)
    return ctx
