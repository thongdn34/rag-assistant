"""Rate-limit dependencies: login is keyed by client IP, everything else by user.

Behind the reverse proxy the client IP comes from `X-Forwarded-For`, which uvicorn only trusts for the
addresses in `FORWARDED_ALLOW_IPS`.
"""

from fastapi import HTTPException, Request, status

from app.api.deps import CurrentUser
from app.core.ratelimit import limiter
from app.core.settings import get_settings

_TOO_MANY = "Bạn thao tác quá nhanh. Vui lòng thử lại sau ít phút."


def _enforce(key: str, limit: int) -> None:
    retry_after = limiter.hit(key, limit)
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=_TOO_MANY,
            headers={"Retry-After": str(retry_after)},
        )


async def limit_login(request: Request) -> None:
    host = request.client.host if request.client else "unknown"
    _enforce(f"login:{host}", get_settings().rate_limit_login)


async def limit_chat(ctx: CurrentUser) -> None:
    _enforce(f"chat:{ctx.user_id}", get_settings().rate_limit_chat)


async def limit_upload(ctx: CurrentUser) -> None:
    _enforce(f"upload:{ctx.user_id}", get_settings().rate_limit_upload)
