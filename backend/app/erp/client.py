"""Client of the browser service: one signed, one-use grant per run (SPEC §7).

The grant is an HS256 JWT with `BROWSER_SERVICE_KEY`, bound to the action and the sha256 of the values; a
submit grant also names the user's approval. The key is separate from `JWT_SECRET`, which the browser
service never sees.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

import httpx
import jwt
from pydantic import BaseModel, Field, ValidationError

from app.core.settings import get_settings
from app.erp.entries import Kind, entry_sha256

Action = Literal["draft", "submit"]
GRANT_AUDIENCE = "mhc-browser"
GRANT_ISSUER = "mhc-mcp"
GRANT_TTL = timedelta(seconds=60)
TIMEOUT_S = 60.0


class BrowserResult(BaseModel):
    """What one run of the browser service reports (`browser/driver.py`)."""

    ok: bool
    sent: bool = False
    error: str | None = None
    reference: str | None = None
    page_text: str = ""
    """Untrusted text of the ERP page."""
    options: dict[str, list[dict[str, str]]] = Field(default_factory=dict)
    steps: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    blocked: list[dict[str, str]] = Field(default_factory=list[dict[str, str]])
    screenshot: str | None = None


class BrowserError(Exception):
    """The browser service gave no result. `maybe_sent` is True when the run may still have happened."""

    def __init__(self, reason: str, *, maybe_sent: bool) -> None:
        super().__init__(reason)
        self.maybe_sent = maybe_sent


class BrowserClient(Protocol):
    async def run(
        self,
        action: Action,
        kind: Kind,
        fields: dict[str, str],
        *,
        run_id: uuid.UUID,
        approval_id: uuid.UUID | None = None,
    ) -> BrowserResult: ...


def create_grant(
    key: str,
    action: Action,
    kind: Kind,
    fields: dict[str, str],
    *,
    run_id: uuid.UUID,
    approval_id: uuid.UUID | None = None,
) -> str:
    if action == "submit" and approval_id is None:
        raise ValueError("a submit grant needs the approval id")
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "iss": GRANT_ISSUER,
        "aud": GRANT_AUDIENCE,
        "iat": now,
        "exp": now + GRANT_TTL,
        "jti": str(uuid.uuid4()),
        "action": action,
        "values_sha256": entry_sha256(kind, fields),
        "run_id": str(run_id),
    }
    if approval_id is not None:
        claims["approval_id"] = str(approval_id)
    return jwt.encode(claims, key, algorithm="HS256")


class HttpBrowserClient:
    def __init__(self, base_url: str, key: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base_url = base_url.rstrip("/")
        self._key = key
        self._transport = transport

    async def run(
        self,
        action: Action,
        kind: Kind,
        fields: dict[str, str],
        *,
        run_id: uuid.UUID,
        approval_id: uuid.UUID | None = None,
    ) -> BrowserResult:
        grant = create_grant(self._key, action, kind, fields, run_id=run_id, approval_id=approval_id)
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=TIMEOUT_S, transport=self._transport, trust_env=False
            ) as client:
                response = await client.post(
                    "/run",
                    json={"action": action, "kind": kind, "fields": fields},
                    headers={"Authorization": f"Bearer {grant}"},
                )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise BrowserError(type(exc).__name__, maybe_sent=False) from exc
        except httpx.HTTPError as exc:
            raise BrowserError(type(exc).__name__, maybe_sent=True) from exc
        if response.status_code != 200:
            # 4xx: refused before anything ran (bad grant or values).
            raise BrowserError(f"HTTP {response.status_code}", maybe_sent=response.status_code >= 500)
        try:
            return BrowserResult.model_validate_json(response.content)
        except ValidationError as exc:
            raise BrowserError("invalid response", maybe_sent=True) from exc


def default_browser() -> BrowserClient | None:
    """The configured browser service, or None when `BROWSER_SERVICE_KEY` is not set."""
    settings = get_settings()
    if settings.browser_service_key is None:
        return None
    return HttpBrowserClient(settings.browser_url, settings.browser_service_key.get_secret_value())
