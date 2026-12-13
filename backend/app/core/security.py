"""HS256 JWTs: user tokens of demo sign-on, short-lived service tokens for the MCP servers (SPEC §4) and the
SSO flow cookie (SPEC §7)."""

import hashlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import jwt

from app.core.settings import Settings, get_settings
from app.policy import UserContext

ALGORITHM = "HS256"
ISSUER = "mhc-api"
USER_AUDIENCE = "mhc-web"
SERVICE_AUDIENCE = "mhc-mcp"
FLOW_AUDIENCE = "mhc-login"
FLOW_TTL = timedelta(minutes=10)
_REQUIRED_CLAIMS = ["exp", "iat", "aud", "iss", "sub"]


class TokenError(Exception):
    """Raised for any invalid, expired or wrong-audience token. The message is safe to log."""


@dataclass(frozen=True, slots=True)
class LoginFlow:
    """What the browser carries through one SSO sign-in, in a signed cookie."""

    state: str
    nonce: str
    verifier: str
    """PKCE code verifier."""


@dataclass(frozen=True, slots=True)
class ServiceIdentity:
    ctx: UserContext
    run_id: uuid.UUID
    approved_tool: str | None = None
    """Canonical `server.tool` name the user approved for this call (write tools need it), else None."""
    approval_id: uuid.UUID | None = None
    """Id of the approval decision (recorded in the audit detail); set exactly when `approved_tool` is."""
    approved_args_sha256: str | None = None
    """`args_sha256` of the exact arguments the user approved; set exactly when `approved_tool` is."""


def create_flow_token(flow: LoginFlow, settings: Settings | None = None) -> str:
    claims = {"sub": "login", "state": flow.state, "nonce": flow.nonce, "verifier": flow.verifier}
    return _encode(claims, FLOW_AUDIENCE, FLOW_TTL, settings or get_settings())


def decode_flow_token(token: str, settings: Settings | None = None) -> LoginFlow:
    """Raises TokenError. Another kind of our tokens has another audience and is refused."""
    claims = _decode(token, FLOW_AUDIENCE, settings or get_settings())
    values = tuple(claims.get(name) for name in ("state", "nonce", "verifier"))
    if not all(isinstance(value, str) and value for value in values):
        raise TokenError("invalid token claims")
    return LoginFlow(*cast("tuple[str, str, str]", values))


def args_sha256(args: Mapping[str, Any]) -> str:
    """sha256 hex of the canonical JSON of tool-call arguments (sorted keys, compact, UTF-8).

    Binds an approval to the exact arguments the user saw: the agent hashes the arguments it sends, the
    MCP server hashes the arguments it received (both are plain JSON). Non-JSON values raise TypeError.
    """
    canonical = json.dumps(dict(args), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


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


def _verify(token: str, key: str, audience: str) -> dict[str, Any]:
    return jwt.decode(
        token,
        key,
        algorithms=[ALGORITHM],
        audience=audience,
        issuer=ISSUER,
        options={"require": _REQUIRED_CLAIMS},
    )


def _decode(token: str, audience: str, settings: Settings) -> dict[str, Any]:
    """Verify with the signing key, and during a rotation with the previous one (SPEC §4). Only a signature
    that does not match moves on to the previous key: an expired or wrong-audience token is refused at once.
    """
    try:
        try:
            return _verify(token, settings.jwt_secret.get_secret_value(), audience)
        except jwt.InvalidSignatureError:
            previous = settings.accepted_previous_jwt_secret
            if previous is None:
                raise
            return _verify(token, previous, audience)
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


def create_service_token(
    ctx: UserContext,
    run_id: uuid.UUID,
    settings: Settings | None = None,
    *,
    approved_tool: str | None = None,
    approval_id: uuid.UUID | None = None,
    approved_args_sha256: str | None = None,
) -> str:
    """Short-lived api→mcp token for one run.

    Write tools (`TOOLS[...].requires_approval`) are rejected by the MCP servers unless the token carries
    `approved_tool` equal to the tool being called and `approved_args_sha256` equal to `args_sha256` of
    the call's arguments. The agent mints such a token only after the user approved that call, and only
    for that call (`approval_id` identifies the decision in the audit log).
    """
    approval = (approved_tool, approval_id, approved_args_sha256)
    if any(part is None for part in approval) and any(part is not None for part in approval):
        raise ValueError("approved_tool, approval_id and approved_args_sha256 must be given together")
    settings = settings or get_settings()
    claims: dict[str, Any] = {**_context_claims(ctx), "run_id": str(run_id)}
    if approved_tool is not None and approval_id is not None and approved_args_sha256 is not None:
        claims["approved_tool"] = approved_tool
        claims["approval_id"] = str(approval_id)
        claims["approved_args_sha256"] = approved_args_sha256
    return _encode(claims, SERVICE_AUDIENCE, timedelta(seconds=settings.service_jwt_ttl_seconds), settings)


def decode_user_token(token: str, settings: Settings | None = None) -> UserContext:
    """Validate a portal token and return the identity it carries. Raises TokenError."""
    return _context_from_claims(_decode(token, USER_AUDIENCE, settings or get_settings()))


def decode_service_token(token: str, settings: Settings | None = None) -> ServiceIdentity:
    """Validate an api→mcp service token (audience `mhc-mcp`, carries `run_id` and optionally an
    approval claim `approved_tool` + `approval_id` + `approved_args_sha256`). Raises TokenError."""
    claims = _decode(token, SERVICE_AUDIENCE, settings or get_settings())
    try:
        run_id = uuid.UUID(str(claims["run_id"]))
        approved_tool = claims.get("approved_tool")
        raw_approval_id = claims.get("approval_id")
        approved_args = claims.get("approved_args_sha256")
        approval = (approved_tool, raw_approval_id, approved_args)
        if any(part is None for part in approval) and any(part is not None for part in approval):
            raise ValueError("incomplete approval claim")
        if approved_tool is not None and not isinstance(approved_tool, str):
            raise ValueError("approved_tool must be a string")
        if approved_args is not None and not isinstance(approved_args, str):
            raise ValueError("approved_args_sha256 must be a string")
        approval_id = uuid.UUID(str(raw_approval_id)) if raw_approval_id is not None else None
    except (KeyError, ValueError) as exc:
        raise TokenError("invalid token claims") from exc
    return ServiceIdentity(
        ctx=_context_from_claims(claims),
        run_id=run_id,
        approved_tool=approved_tool,
        approval_id=approval_id,
        approved_args_sha256=approved_args,
    )
