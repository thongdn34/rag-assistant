"""Inbound checks of the Teams messaging endpoint (SPEC §7): the Bot Framework token and `serviceUrl`.

The Teams SDK packages supply the cloud constants; the checks are written here because the SDK's own
validator (`microsoft-teams-apps`) does not require `exp`, skips `serviceurl` when the body has none and
also accepts Entra tokens, which carry no signed `serviceurl`.
"""

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlsplit

import httpx
import jwt
from microsoft_teams.api.auth.cloud_environment import PUBLIC

from app.core.jwks import KeyCache, KeyFetcher

BOT_FRAMEWORK_ISSUER = PUBLIC.token_issuer
BOT_FRAMEWORK_KEYS_URL = PUBLIC.openid_metadata_url.removesuffix("openidconfiguration") + "keys"
CHANNEL_ID = "msteams"
CLOCK_SKEW_SECONDS = 300
MAX_TOKEN_CHARS = 8192


class TeamsAuthError(Exception):
    """The request is not a genuine Bot Connector request for this bot. The message is safe to log."""


async def fetch_bot_framework_keys() -> Mapping[str, Any]:
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(BOT_FRAMEWORK_KEYS_URL)
        response.raise_for_status()
        return cast(Mapping[str, Any], response.json())


@dataclass(frozen=True, slots=True)
class SigningKey:
    key: jwt.PyJWK
    endorsements: frozenset[str]
    """Channels Microsoft allows this key to sign for."""


def _signing_key(item: Mapping[str, Any]) -> SigningKey:
    return SigningKey(
        key=jwt.PyJWK.from_dict(dict(item), algorithm="RS256"),
        endorsements=frozenset(item.get("endorsements") or ()),
    )


class SigningKeys:
    """The published Bot Framework signing keys, cached by key id."""

    def __init__(
        self, fetch: KeyFetcher = fetch_bot_framework_keys, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._cache = KeyCache(fetch, _signing_key, clock=clock, unavailable_event="teams_keys_unavailable")

    async def get(self, kid: str) -> SigningKey:
        found = await self._cache.get(kid)
        if found is None:
            raise TeamsAuthError("unknown signing key")
        return found


@dataclass(frozen=True, slots=True)
class CallerToken:
    service_url: str
    """The `serviceurl` claim."""
    endorsements: frozenset[str]


class TokenVerifier:
    def __init__(self, app_id: str, keys: SigningKeys, service_url_hosts: list[str]) -> None:
        self._app_id = app_id
        self._keys = keys
        self._hosts = frozenset(host.lower() for host in service_url_hosts)

    async def verify_header(self, authorization: str | None) -> CallerToken:
        """Signature, issuer, audience and expiry of the bearer token. Needs no request body."""
        scheme, _, token = (authorization or "").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token or len(token) > MAX_TOKEN_CHARS:
            raise TeamsAuthError("missing or malformed Authorization header")
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(kid, str):
                raise TeamsAuthError("unexpected token header")
            signing = await self._keys.get(kid)
            claims: dict[str, Any] = jwt.decode(
                token,
                signing.key,
                algorithms=["RS256"],
                audience=self._app_id,
                issuer=BOT_FRAMEWORK_ISSUER,
                leeway=CLOCK_SKEW_SECONDS,
                options={"require": ["exp", "iss", "aud"]},
            )
        except jwt.PyJWTError as exc:
            raise TeamsAuthError(f"invalid token: {type(exc).__name__}") from exc
        service_url = claims.get("serviceurl")
        if not isinstance(service_url, str) or not service_url:
            raise TeamsAuthError("token has no serviceurl claim")
        return CallerToken(service_url=service_url, endorsements=signing.endorsements)

    def check_activity(self, token: CallerToken, body: Mapping[str, Any]) -> str:
        """Bind the verified token to the activity. Returns the `serviceUrl` replies may be sent to."""
        if body.get("channelId") != CHANNEL_ID:
            raise TeamsAuthError("not a Teams activity")
        if CHANNEL_ID not in token.endorsements:
            raise TeamsAuthError("signing key is not endorsed for Teams")
        service_url = body.get("serviceUrl")
        if not isinstance(service_url, str) or service_url.rstrip("/") != token.service_url.rstrip("/"):
            raise TeamsAuthError("serviceUrl does not match the token")
        # The bot's own access token is sent to this address: https, on a known Teams host only.
        try:
            parts = urlsplit(service_url)
            port = parts.port
        except ValueError as exc:
            raise TeamsAuthError("serviceUrl is malformed") from exc
        if (
            parts.scheme != "https"
            or (parts.hostname or "") not in self._hosts
            or parts.username is not None
            or parts.password is not None
            or port not in (None, 443)
            or parts.query
            or parts.fragment
        ):
            raise TeamsAuthError("serviceUrl host is not allowed")
        return service_url.rstrip("/")
