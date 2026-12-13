"""Demo authentication (SPEC §7): `POST /auth/demo-login {username}` → `{token, user}` and `GET /me`."""

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession, user_context_from_row
from app.api.limits import limit_login
from app.audit import record
from app.core.security import create_user_token
from app.models import Department, User
from app.policy import Role, UserContext

router = APIRouter(tags=["auth"])


class DemoLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)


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
    await record(session, source="api", ctx=ctx, event="login", detail="demo-login")
    await session.commit()
    return LoginResponse(token=create_user_token(ctx), user=UserOut.from_context(ctx))


@router.get("/me")
async def me(ctx: CurrentUser) -> UserOut:
    return UserOut.from_context(ctx)
