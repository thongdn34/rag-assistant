"""Inbound checks of the Teams messaging endpoint (SPEC §7): the Bot Framework token and `serviceUrl`.

The Teams SDK packages supply the cloud constants; the checks are written here because the SDK's own
validator (`microsoft-teams-apps`) does not require `exp`, skips `serviceurl` when the body has none and
also accepts Entra tokens, which carry no signed `serviceurl`.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlsplit

import httpx
import jwt
from microsoft_teams.api.auth.cloud_environment import PUBLIC

from app.core.logging import get_logger

log = get_logger(__name__)

BOT_FRAMEWORK_ISSUER = PUBLIC.token_issuer
BOT_FRAMEWORK_KEYS_URL = PUBLIC.openid_metadata_url.removesuffix("openidconfiguration") + "keys"
CHANNEL_ID = "msteams"
CLOCK_SKEW_SECONDS = 300
KEYS_TTL_SECONDS = 24 * 3600
KEYS_RETRY_SECONDS = 300
"""An unknown key id (or a failed refresh) triggers at most one download in this time."""
KEYS_FIRST_LOAD_RETRY_SECONDS = 10
"""Shorter while no key was ever loaded: the bot can answer nobody until then."""
MAX_TOKEN_CHARS = 8192


class TeamsAuthError(Exception):
    """The request is not a genuine Bot Connector request for this bot. The message is safe to log."""


KeyFetcher = Callable[[], Awaitable[Mapping[str, Any]]]
"""Returns the JSON Web Key Set document (`{"keys": [...]}`)."""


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


class SigningKeys:
    """The published Bot Framework signing keys, cached by key id."""

    def __init__(
        self, fetch: KeyFetcher = fetch_bot_framework_keys, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._fetch = fetch
        self._clock = clock
        self._keys: dict[str, SigningKey] = {}
        self._loaded_at: float | None = None
        self._tried_at: float | None = None
        self._lock = asyncio.Lock()

    async def get(self, kid: str) -> SigningKey:
        async with self._lock:
            now = self._clock()
            stale = self._loaded_at is None or now - self._loaded_at >= KEYS_TTL_SECONDS
            wait = KEYS_RETRY_SECONDS if self._keys else KEYS_FIRST_LOAD_RETRY_SECONDS
            may_try = self._tried_at is None or now - self._tried_at >= wait
            if (stale or kid not in self._keys) and may_try:
                self._tried_at = now
                await self._load(now)
        found = self._keys.get(kid)
        if found is None:
            raise TeamsAuthError("unknown signing key")
        return found

    async def _load(self, now: float) -> None:
        try:
            document = await self._fetch()
            keys: dict[str, SigningKey] = {}
            for item in cast(list[dict[str, Any]], document["keys"]):
                if item.get("kty") != "RSA" or not isinstance(item.get("kid"), str):
                    continue
                keys[item["kid"]] = SigningKey(
                    key=jwt.PyJWK.from_dict(item, algorithm="RS256"),
                    endorsements=frozenset(item.get("endorsements") or ()),
                )
        except (httpx.HTTPError, KeyError, TypeError, ValueError, jwt.PyJWTError) as exc:
            log.warning("teams_keys_unavailable", error=type(exc).__name__)
            return  # keep serving the keys already loaded
        self._keys = keys
        self._loaded_at = now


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
