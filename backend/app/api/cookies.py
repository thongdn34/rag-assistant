"""The two SSO cookies. `__Host-` makes the browser accept them only from this host, over https, for every
path, so a sibling subdomain cannot plant one. Over plain http on a developer's machine the prefix and
`Secure` cannot be used."""

from fastapi import Request, Response

from app.core.settings import Settings

_SESSION = "mhc_session"
_FLOW = "mhc_login"


def _secure(settings: Settings) -> bool:
    return (settings.oidc_redirect_uri or "").startswith("https://")


def _name(base: str, settings: Settings) -> str:
    return f"__Host-{base}" if _secure(settings) else base


def read_session(request: Request, settings: Settings) -> str:
    return request.cookies.get(_name(_SESSION, settings), "")


def read_flow(request: Request, settings: Settings) -> str:
    return request.cookies.get(_name(_FLOW, settings), "")


def _set(response: Response, name: str, value: str, max_age: int, settings: Settings) -> None:
    response.set_cookie(
        name, value, max_age=max_age, path="/", secure=_secure(settings), httponly=True, samesite="lax"
    )


def set_session(response: Response, value: str, settings: Settings) -> None:
    _set(response, _name(_SESSION, settings), value, settings.sso_session_minutes * 60, settings)


def set_flow(response: Response, value: str, max_age: int, settings: Settings) -> None:
    _set(response, _name(_FLOW, settings), value, max_age, settings)


def clear_session(response: Response, settings: Settings) -> None:
    _set(response, _name(_SESSION, settings), "", 0, settings)


def clear_flow(response: Response, settings: Settings) -> None:
    _set(response, _name(_FLOW, settings), "", 0, settings)
