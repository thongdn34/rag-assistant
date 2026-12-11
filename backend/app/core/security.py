"""HS256 JWTs: user tokens for the web portal and short-lived service tokens for the MCP servers (SPEC §4)."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

from app.core.settings import Settings, get_settings
from app.policy import UserContext

ALGORITHM = "HS256"
ISSUER = "mhc-api"
USER_AUDIENCE = "mhc-web"
SERVICE_AUDIENCE = "mhc-mcp"
_REQUIRED_CLAIMS = ["exp", "iat", "aud", "iss", "sub"]


class TokenError(Exception):
    """Raised for any invalid, expired or wrong-audience token. The message is safe to log."""


@dataclass(frozen=True, slots=True)
class ServiceIdentity:
    ctx: UserContext
    run_id: uuid.UUID


def _context_claims(ctx: UserContext) -> dict[str, Any]:
    return {
        "sub": str(ctx.user_id),
        "username": ctx.username,
        "full_name": ctx.full_name,
        "role": ctx.role,
        "department": ctx.department_code,
        "employee_id": str(ctx.employee_id) if ctx.employee_id else None,
        "project_codes": list(ctx.project_codes),
        "acl_groups": list(ctx.acl_groups),
    }


def _encode(claims: dict[str, Any], audience: str, ttl: timedelta, settings: Settings) -> str:
    now = datetime.now(UTC)
    payload = {**claims, "aud": audience, "iss": ISSUER, "iat": now, "exp": now + ttl}
    return jwt.encode(payload, settings.jwt_secret.get_secret_value(), algorithm=ALGORITHM)


def _decode(token: str, audience: str, settings: Settings) -> dict[str, Any]:
    try:
        return jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[ALGORITHM],
            audience=audience,
            issuer=ISSUER,
            options={"require": _REQUIRED_CLAIMS},
        )
    except jwt.PyJWTError as exc:
        raise TokenError(f"invalid token: {type(exc).__name__}") from exc


def _context_from_claims(claims: dict[str, Any]) -> UserContext:
    try:
        employee_id = claims.get("employee_id")
        return UserContext(
            user_id=uuid.UUID(str(claims["sub"])),
            username=claims["username"],
            full_name=claims.get("full_name") or "",
            role=claims["role"],
            department_code=claims["department"],
            employee_id=uuid.UUID(str(employee_id)) if employee_id else None,
            project_codes=tuple(claims.get("project_codes") or ()),
            acl_groups=tuple(claims.get("acl_groups") or ()),
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise TokenError("invalid token claims") from exc


def create_user_token(ctx: UserContext, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    return _encode(_context_claims(ctx), USER_AUDIENCE, timedelta(minutes=settings.jwt_ttl_minutes), settings)


def create_service_token(ctx: UserContext, run_id: uuid.UUID, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    claims = {**_context_claims(ctx), "run_id": str(run_id)}
    return _encode(claims, SERVICE_AUDIENCE, timedelta(seconds=settings.service_jwt_ttl_seconds), settings)


def decode_user_token(token: str, settings: Settings | None = None) -> UserContext:
    """Validate a portal token and return the identity it carries. Raises TokenError."""
    return _context_from_claims(_decode(token, USER_AUDIENCE, settings or get_settings()))


def decode_service_token(token: str, settings: Settings | None = None) -> ServiceIdentity:
    """Validate an api→mcp service token (audience `mhc-mcp`, carries `run_id`). Raises TokenError."""
    claims = _decode(token, SERVICE_AUDIENCE, settings or get_settings())
    try:
        run_id = uuid.UUID(str(claims["run_id"]))
    except (KeyError, ValueError) as exc:
        raise TokenError("invalid token claims") from exc
    return ServiceIdentity(ctx=_context_from_claims(claims), run_id=run_id)
