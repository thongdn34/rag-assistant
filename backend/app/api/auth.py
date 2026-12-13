"""Who is signed in (SPEC §7): `GET /me`, in both sign-on modes.

Demo sign-on is in `demo_auth.py`, the company directory (OIDC) in `sso.py`; `app/main.py` mounts one of them.
"""

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.deps import CurrentUser
from app.policy import Role, UserContext

router = APIRouter(tags=["auth"])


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


@router.get("/me")
async def me(ctx: CurrentUser) -> UserOut:
    return UserOut.from_context(ctx)
