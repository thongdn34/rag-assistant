"""Sign-on with the company directory (SPEC §7, `AUTH_MODE=oidc`): authorization code flow with PKCE, run by
the api, then an opaque session cookie.

Failures send the browser back to the portal's login page with one of a fixed set of codes; nothing the
identity provider or the query string says is repeated. A refused callback is logged and audited with a fixed
reason of ours.
"""

import hmac
import secrets
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from app.api import cookies
from app.api.deps import DbSession, require_same_origin
from app.api.limits import client_address, over_login_limit
from app.audit import record
from app.auth.oidc import OidcClient, OidcError, OidcUnavailable
from app.auth.provision import REFUSALS_PER_MINUTE, SignInRefused, identity_from_claims, sign_in
from app.auth.sessions import create_session, delete_session
from app.core.logging import get_logger
from app.core.ratelimit import limiter
from app.core.security import FLOW_TTL, LoginFlow, TokenError, create_flow_token, decode_flow_token
from app.core.settings import get_settings
from app.policy import DirectoryMap, grants_from_claims

log = get_logger(__name__)

router = APIRouter(tags=["auth"])

LoginError = Literal["failed", "no_role", "disabled", "unavailable", "busy"]
MAX_PARAMETER_CHARS = 4096


def get_oidc(request: Request) -> OidcClient:
    return request.app.state.oidc


def get_directory(request: Request) -> DirectoryMap:
    return request.app.state.directory


Oidc = Annotated[OidcClient, Depends(get_oidc)]
Directory = Annotated[DirectoryMap, Depends(get_directory)]


class LogoutResponse(BaseModel):
    logout_url: str


def _portal(path: str) -> str:
    return f"{get_settings().web_origin}{path}"


def _redirect(url: str) -> RedirectResponse:
    response = RedirectResponse(url, status_code=302)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _failed(error: LoginError) -> RedirectResponse:
    response = _redirect(_portal(f"/login?error={error}"))
    cookies.clear_flow(response, get_settings())
    return response


async def _refused(session: DbSession, request: Request, reason: str) -> RedirectResponse:
    """A callback that cannot be trusted. Nobody is identified yet, so the audit rows are capped per client
    address; `reason` is one of our own strings, never a value that was sent."""
    log.warning("oidc_callback_refused", reason=reason)
    if limiter.hit(f"sso-callback-refused:{client_address(request)}", REFUSALS_PER_MINUTE) is None:
        detail = f"oidc callback: {reason}"
        await record(session, source="api", ctx=None, event="access_denied", detail=detail)
        await session.commit()
    return _failed("failed")


@router.get("/auth/oidc/login")
async def oidc_login(request: Request, oidc: Oidc) -> RedirectResponse:
    if over_login_limit(request, "sso-login"):
        return _failed("busy")
    flow = LoginFlow(
        state=secrets.token_urlsafe(32), nonce=secrets.token_urlsafe(32), verifier=secrets.token_urlsafe(64)
    )
    try:
        url = await oidc.authorization_url(state=flow.state, nonce=flow.nonce, verifier=flow.verifier)
    except OidcError as exc:
        log.warning("oidc_unavailable", reason=str(exc))
        return _failed("unavailable")
    response = _redirect(url)
    settings = get_settings()
    cookies.set_flow(response, create_flow_token(flow), int(FLOW_TTL.total_seconds()), settings)
    return response


@router.get("/auth/oidc/callback")
async def oidc_callback(
    request: Request, session: DbSession, oidc: Oidc, directory: Directory
) -> RedirectResponse:
    if over_login_limit(request, "sso-callback"):
        return _failed("busy")
    settings = get_settings()
    # Read by hand: a validation error would repeat the value in the response.
    state = request.query_params.get("state", "")
    code = request.query_params.get("code", "")
    try:
        flow = decode_flow_token(cookies.read_flow(request, settings))
    except TokenError:
        return await _refused(session, request, "no sign-in in progress")
    if not hmac.compare_digest(state.encode(), flow.state.encode()):
        return await _refused(session, request, "state")
    if not code or len(code) > MAX_PARAMETER_CHARS:
        return await _refused(session, request, "no code")
    try:
        token = await oidc.exchange_code(code, flow.verifier)
        claims = await oidc.validate_id_token(token, nonce=flow.nonce)
    except OidcUnavailable as exc:
        log.warning("oidc_unavailable", reason=str(exc))
        return _failed("unavailable")
    except OidcError as exc:
        return await _refused(session, request, str(exc))
    identity = identity_from_claims(oidc.issuer, claims, settings.oidc_employee_claim)
    try:
        ctx = await sign_in(session, identity, grants_from_claims(claims, directory))
    except SignInRefused as exc:
        return _failed("no_role" if exc.code == "no_role" else "disabled")
    # A new session at every sign-in; the one this browser had ends.
    await delete_session(session, cookies.read_session(request, settings))
    value = await create_session(session, ctx.user_id, timedelta(minutes=settings.sso_session_minutes))
    await session.commit()
    response = _redirect(_portal("/chat"))
    cookies.clear_flow(response, settings)
    cookies.set_session(response, value, settings)
    return response


@router.post("/auth/logout")
async def logout(request: Request, response: Response, session: DbSession, oidc: Oidc) -> LogoutResponse:
    settings = get_settings()
    require_same_origin(request)
    await delete_session(session, cookies.read_session(request, settings))
    await session.commit()
    cookies.clear_session(response, settings)
    return LogoutResponse(logout_url=await oidc.logout_url(_portal("/login")))
