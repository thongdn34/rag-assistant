"""Shared FastAPI dependencies: DB session, authenticated user, role guard."""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import record
from app.core.db import get_session, get_sessionmaker
from app.core.security import TokenError, decode_user_token
from app.models import Department, User
from app.policy import Role, UserContext

_bearer = HTTPBearer(auto_error=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    async for session in get_session():
        yield session


DbSession = Annotated[AsyncSession, Depends(get_db)]


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Session factory for work that outlives the request (background tasks open their own session)."""
    return get_sessionmaker()


SessionFactory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]


def _unauthorized(detail: str = "Chưa đăng nhập hoặc phiên đã hết hạn.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def load_user_context(session: AsyncSession, user_id: uuid.UUID) -> UserContext | None:
    """Current identity from the DB (role/ACL changes apply without re-login)."""
    row = (
        await session.execute(
            select(User, Department.code)
            .join(Department, Department.id == User.department_id)
            .where(User.id == user_id)
        )
    ).one_or_none()
    if row is None:
        return None
    user, department_code = row
    return user_context_from_row(user, department_code)


def user_context_from_row(user: User, department_code: str) -> UserContext:
    return UserContext.model_validate(
        {
            "user_id": user.id,
            "username": user.username,
            "full_name": user.full_name,
            "role": user.role,
            "department_code": department_code,
            "employee_id": user.employee_id,
            "project_codes": tuple(user.project_codes),
            "acl_groups": tuple(user.acl_groups),
        }
    )


async def current_user(
    session: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> UserContext:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()
    try:
        token_ctx = decode_user_token(credentials.credentials)
    except TokenError as exc:
        raise _unauthorized() from exc
    ctx = await load_user_context(session, token_ctx.user_id)
    if ctx is None:
        raise _unauthorized()
    return ctx


CurrentUser = Annotated[UserContext, Depends(current_user)]


def require_role(*roles: Role) -> Callable[..., Awaitable[UserContext]]:
    """Dependency factory: 403 unless the current user has one of `roles`."""
    allowed = frozenset(roles)

    async def _guard(request: Request, ctx: CurrentUser, session: DbSession) -> UserContext:
        if ctx.role not in allowed:
            route = f"{request.method} {request.url.path}"
            await record(session, source="api", ctx=ctx, event="access_denied", detail=route)
            await session.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền thực hiện thao tác này.",
            )
        return ctx

    return _guard
