"""A cache of an issuer's published signing keys (JWKS), by key id.

Shared by the Teams endpoint and SSO. PyJWT's `PyJWKClient` is not used: it downloads with blocking urllib.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast

import httpx
import jwt

from app.core.logging import get_logger

log = get_logger(__name__)

KEYS_TTL_SECONDS = 24 * 3600
KEYS_RETRY_SECONDS = 300
"""An unknown key id (or a failed refresh) triggers at most one download in this time, unless the caller
says otherwise."""
KEYS_FIRST_LOAD_RETRY_SECONDS = 10
"""Shorter while no key was ever loaded: nothing can be verified until then."""

KeyFetcher = Callable[[], Awaitable[Mapping[str, Any]]]
"""Returns the JSON Web Key Set document (`{"keys": [...]}`)."""


class KeyCache[K]:
    def __init__(
        self,
        fetch: KeyFetcher,
        parse: Callable[[Mapping[str, Any]], K | None],
        *,
        clock: Callable[[], float] = time.monotonic,
        retry_seconds: float = KEYS_RETRY_SECONDS,
        unavailable_event: str = "signing_keys_unavailable",
    ) -> None:
        """`parse` turns one RSA key of the set into what the caller keeps, or None to leave it out.
        `retry_seconds` may be short only where outsiders cannot choose the key id that is looked up."""
        self._fetch = fetch
        self._parse = parse
        self._clock = clock
        self._retry = retry_seconds
        self._event = unavailable_event
        self._keys: dict[str, K] = {}
        self._loaded_at: float | None = None
        self._tried_at: float | None = None
        self._lock = asyncio.Lock()

    async def get(self, kid: str) -> K | None:
        async with self._lock:
            now = self._clock()
            stale = self._loaded_at is None or now - self._loaded_at >= KEYS_TTL_SECONDS
            wait = self._retry if self._keys else KEYS_FIRST_LOAD_RETRY_SECONDS
            may_try = self._tried_at is None or now - self._tried_at >= wait
            if (stale or kid not in self._keys) and may_try:
                self._tried_at = now
                await self._load(now)
        return self._keys.get(kid)

    async def _load(self, now: float) -> None:
        try:
            document = await self._fetch()
            keys: dict[str, K] = {}
            for item in cast(list[dict[str, Any]], document["keys"]):
                if item.get("kty") != "RSA" or not isinstance(item.get("kid"), str):
                    continue
                parsed = self._parse(item)
                if parsed is not None:
                    keys[item["kid"]] = parsed
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError, jwt.PyJWTError) as exc:
            log.warning(self._event, error=type(exc).__name__)
            return  # keep serving the keys already loaded
        self._keys = keys
        self._loaded_at = now
