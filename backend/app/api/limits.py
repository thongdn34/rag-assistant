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


def client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def limit_login(request: Request) -> None:
    _enforce(f"login:{client_address(request)}", get_settings().rate_limit_login)


def over_login_limit(request: Request, step: str) -> bool:
    """The login limit for a page the browser navigates to, which answers with a redirect instead of a 429.
    Each `step` is counted on its own, so that one sign-in does not use up two of an office's requests."""
    key = f"{step}:{client_address(request)}"
    return limiter.hit(key, get_settings().rate_limit_login) is not None


async def limit_chat(ctx: CurrentUser) -> None:
    _enforce(f"chat:{ctx.user_id}", get_settings().rate_limit_chat)


async def limit_upload(ctx: CurrentUser) -> None:
    _enforce(f"upload:{ctx.user_id}", get_settings().rate_limit_upload)
