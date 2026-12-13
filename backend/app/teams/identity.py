"""Who a Teams sender is (SPEC §7). Only the activity's Entra object id is used, never a name or an address.

Demo sign-on: the configured map. SSO: the directory user with that object id, who must have signed in on the
web recently, because Teams brings no group claims of its own.
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import load_user_context
from app.models import User
from app.policy import UserContext, directory_fresh


@dataclass(frozen=True, slots=True)
class Lookup:
    ctx: UserContext | None
    reason: str = ""
    """Why there is no identity, for the audit row."""
    stale: bool = False
    """Known and active, but the person has to sign in on the web again."""


SenderLookup = Callable[[AsyncSession, str], Awaitable[Lookup]]
"""`(session, Entra object id, lowercase)`."""


def mapped_sender(user_map: Mapping[str, str]) -> SenderLookup:
    mapping = dict(user_map)

    async def lookup(session: AsyncSession, object_id: str) -> Lookup:
        username = mapping.get(object_id)
        user_id = None
        if username is not None:
            user_id = await session.scalar(select(User.id).where(User.username == username))
        ctx = None if user_id is None else await load_user_context(session, user_id)
        return Lookup(ctx) if ctx else Lookup(None, "no user mapped")

    return lookup


def directory_sender(issuer: str, max_age: timedelta) -> SenderLookup:
    async def lookup(session: AsyncSession, object_id: str) -> Lookup:
        row = None
        if object_id:
            row = (
                await session.execute(
                    select(User.id, User.disabled_at, User.directory_synced_at).where(
                        User.external_issuer == issuer, User.external_id == object_id
                    )
                )
            ).one_or_none()
        if row is None:
            return Lookup(None, "no active user")
        user_id, disabled_at, synced_at = row
        # Never read, or read too long ago (also after `revoke`, or `disable` then `enable`): sign in again.
        if disabled_at is None and not directory_fresh(synced_at, now=datetime.now(UTC), max_age=max_age):
            return Lookup(None, "web sign-in too old", stale=True)
        ctx = await load_user_context(session, user_id)
        return Lookup(ctx) if ctx else Lookup(None, "no active user")

    return lookup
