"""Server-side web sessions of SSO users. The cookie holds a random value; the database holds its sha256, so
neither a database copy nor a backup gives anyone a session. Callers commit."""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuthSession

MAX_TOKEN_CHARS = 200


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


async def create_session(session: AsyncSession, user_id: uuid.UUID, lifetime: timedelta) -> str:
    """A new session (the returned value goes into the cookie). The user's expired ones are removed."""
    now = datetime.now(UTC)
    await session.execute(
        delete(AuthSession).where(AuthSession.user_id == user_id, AuthSession.expires_at <= now)
    )
    token = secrets.token_urlsafe(32)
    session.add(AuthSession(token_hash=token_hash(token), user_id=user_id, expires_at=now + lifetime))
    await session.flush()
    return token


async def session_user_id(session: AsyncSession, token: str) -> uuid.UUID | None:
    """The user of a session that has not expired."""
    if not token or len(token) > MAX_TOKEN_CHARS:
        return None
    return await session.scalar(
        select(AuthSession.user_id).where(
            AuthSession.token_hash == token_hash(token), AuthSession.expires_at > datetime.now(UTC)
        )
    )


async def delete_session(session: AsyncSession, token: str) -> None:
    if token and len(token) <= MAX_TOKEN_CHARS:
        await session.execute(delete(AuthSession).where(AuthSession.token_hash == token_hash(token)))


async def delete_user_sessions(session: AsyncSession, user_id: uuid.UUID) -> None:
    await session.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
