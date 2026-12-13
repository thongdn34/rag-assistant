"""Demo authentication (SPEC §7): `POST /auth/demo-login {username, password?}` → `{token, user}` and
`GET /me`. The password only matters for the admin account of a public demo (`PUBLIC_DEMO=true`).
"""

import hmac
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession, user_context_from_row
from app.api.inputs import RequestBody
from app.api.limits import limit_login
from app.audit import record
from app.core.security import create_user_token
from app.core.settings import get_settings
from app.models import Department, User
from app.policy import Role, UserContext

router = APIRouter(tags=["auth"])


class DemoLoginRequest(RequestBody):
    username: str = Field(min_length=1, max_length=64)
    password: str | None = Field(default=None, max_length=200)


class UserOut(BaseModel):
    id: str
    username: str
    full_name: str
    role: Role
    department_code: str
    project_codes: list[str]
    acl_groups: list[str]

    @classmethod
    def from_context(cls, ctx: UserContext) -> "UserOut":
        return cls(
            id=str(ctx.user_id),
            username=ctx.username,
            full_name=ctx.full_name,
            role=ctx.role,
            department_code=ctx.department_code,
            project_codes=list(ctx.project_codes),
            acl_groups=list(ctx.acl_groups),
        )


class LoginResponse(BaseModel):
    token: str
    user: UserOut


class DemoConfig(BaseModel):
    public_demo: bool
    admin_login: Literal["open", "password", "disabled"]


def _admin_login_mode() -> Literal["open", "password", "disabled"]:
    settings = get_settings()
    if not settings.public_demo:
        return "open"
    return "password" if settings.admin_password else "disabled"


async def _check_admin_login(session: DbSession, ctx: UserContext, password: str | None) -> None:
    """Refuse (and audit) an admin login that a public demo does not allow."""
    mode = _admin_login_mode()
    if mode == "open":
        return
    expected = get_settings().admin_password
    if expected and hmac.compare_digest((password or "").encode(), expected.get_secret_value().encode()):
        return
    await record(session, source="api", ctx=ctx, event="access_denied", detail=f"admin login ({mode})")
    await session.commit()
    if mode == "disabled":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Bản demo công khai không mở tài khoản quản trị.")
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Tài khoản quản trị cần đúng mật khẩu.")


@router.get("/auth/demo-config")
async def demo_config() -> DemoConfig:
    return DemoConfig(public_demo=get_settings().public_demo, admin_login=_admin_login_mode())


@router.post("/auth/demo-login", dependencies=[Depends(limit_login)])
async def demo_login(body: DemoLoginRequest, session: DbSession) -> LoginResponse:
    row = (
        await session.execute(
            select(User, Department.code)
            .join(Department, Department.id == User.department_id)
            .where(User.username == body.username.strip().lower())
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy người dùng.")
    user, department_code = row
    ctx = user_context_from_row(user, department_code)
    if ctx.role == "admin":
        await _check_admin_login(session, ctx, body.password)
    await record(session, source="api", ctx=ctx, event="login", detail="demo-login")
    await session.commit()
    return LoginResponse(token=create_user_token(ctx), user=UserOut.from_context(ctx))


@router.get("/me")
async def me(ctx: CurrentUser) -> UserOut:
    return UserOut.from_context(ctx)
