"""The OpenID Connect client: discovery, the authorization code flow with PKCE, ID token validation.

The api is a confidential client; the browser never sees a token of the identity provider, and the access
token is thrown away. Discovery is lazy, so the api starts while the provider is down.
"""

import base64
import hashlib
import hmac
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from app.core.jwks import KeyCache

CLOCK_SKEW_SECONDS = 60
METADATA_TTL_SECONDS = 24 * 3600
KEYS_ROTATED_RETRY_SECONDS = 10
"""A provider may sign with a new key as soon as it publishes it (Keycloak does when a key is rotated), so an
unknown key id downloads the keys again soon. The ID token comes from the token endpoint over our own
authenticated request: nobody outside chooses its `kid`."""
MAX_TOKEN_CHARS = 32 * 1024
"""A token carrying a couple of hundred group ids is far smaller."""
SCOPE = "openid profile"
REQUIRED_CLAIMS = ["iss", "aud", "exp", "iat", "sub", "nonce", "tid", "oid"]


class OidcError(Exception):
    """The sign-in failed. The message is safe to log and is never shown to the browser."""


class OidcUnavailable(OidcError):
    """The identity provider cannot be reached or does not describe itself as expected."""


@dataclass(frozen=True, slots=True)
class ProviderMetadata:
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    end_session_endpoint: str | None


def code_challenge(verifier: str) -> str:
    """PKCE S256."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _signing_key(item: Mapping[str, Any]) -> jwt.PyJWK | None:
    if item.get("use") not in (None, "sig") or item.get("alg") not in (None, "RS256"):
        return None
    return jwt.PyJWK.from_dict(dict(item), algorithm="RS256")


class OidcClient:
    def __init__(
        self,
        *,
        issuer: str,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        http: httpx.AsyncClient,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.issuer = issuer
        self._tenant_id = tenant_id.lower()
        self._client_id = client_id
        self._client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.http = http
        self._clock = clock
        self._metadata: ProviderMetadata | None = None
        self._metadata_at = 0.0
        self._keys = KeyCache(
            self._fetch_keys,
            _signing_key,
            clock=clock,
            retry_seconds=KEYS_ROTATED_RETRY_SECONDS,
            unavailable_event="oidc_keys_unavailable",
        )

    async def metadata(self) -> ProviderMetadata:
        if self._metadata is not None and self._clock() - self._metadata_at < METADATA_TTL_SECONDS:
            return self._metadata
        url = f"{self.issuer.rstrip('/')}/.well-known/openid-configuration"
        document = await self._get_json(url)
        if document.get("issuer") != self.issuer:
            raise OidcUnavailable("discovery names another issuer")
        origin = urlsplit(self.issuer)[:2]

        def endpoint(name: str) -> str:
            value = document.get(name)
            # The client secret and the code go to these addresses: only the issuer's own.
            if not isinstance(value, str) or urlsplit(value)[:2] != origin:
                raise OidcUnavailable(f"discovery has no usable {name}")
            return value

        self._metadata = ProviderMetadata(
            authorization_endpoint=endpoint("authorization_endpoint"),
            token_endpoint=endpoint("token_endpoint"),
            jwks_uri=endpoint("jwks_uri"),
            end_session_endpoint=endpoint("end_session_endpoint")
            if "end_session_endpoint" in document
            else None,
        )
        self._metadata_at = self._clock()
        return self._metadata

    async def authorization_url(self, *, state: str, nonce: str, verifier: str) -> str:
        metadata = await self.metadata()
        query = urlencode(
            {
                "client_id": self._client_id,
                "response_type": "code",
                "response_mode": "query",
                "redirect_uri": self.redirect_uri,
                "scope": SCOPE,
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge(verifier),
                "code_challenge_method": "S256",
            }
        )
        separator = "&" if urlsplit(metadata.authorization_endpoint).query else "?"
        return f"{metadata.authorization_endpoint}{separator}{query}"

    async def exchange_code(self, code: str, verifier: str) -> str:
        """The ID token for an authorization code. Redirects are not followed (httpx's default)."""
        metadata = await self.metadata()
        try:
            response = await self.http.post(
                metadata.token_endpoint,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.redirect_uri,
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "code_verifier": verifier,
                },
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise OidcUnavailable(f"token endpoint: {type(exc).__name__}") from exc
        if response.status_code >= 500:
            raise OidcUnavailable(f"token endpoint answered {response.status_code}")
        if response.status_code != 200:
            raise OidcError(f"the code was refused ({response.status_code})")
        try:
            body: Any = response.json()
        except ValueError as exc:
            raise OidcError("token endpoint did not answer JSON") from exc
        token = cast("dict[str, Any]", body).get("id_token") if isinstance(body, dict) else None
        if not isinstance(token, str):
            raise OidcError("token endpoint sent no id_token")
        return token

    async def validate_id_token(self, token: str, *, nonce: str) -> dict[str, Any]:
        """Signature, issuer, audience, times, nonce and tenant. Returns the claims."""
        if len(token) > MAX_TOKEN_CHARS:
            raise OidcError("id_token is too long")
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(kid, str):
                raise OidcError("unexpected token header")
            await self.metadata()
            key = await self._keys.get(kid)
            if key is None:
                raise OidcError("unknown signing key")
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=self._client_id,
                issuer=self.issuer,
                leeway=CLOCK_SKEW_SECONDS,
                options={"require": REQUIRED_CLAIMS, "strict_aud": True, "enforce_minimum_key_length": True},
            )
        except jwt.PyJWTError as exc:
            raise OidcError(f"invalid id_token: {type(exc).__name__}") from exc
        if "azp" in claims and claims["azp"] != self._client_id:
            raise OidcError("id_token was issued to another application")
        received = claims["nonce"]
        if not isinstance(received, str) or not hmac.compare_digest(received.encode(), nonce.encode()):
            raise OidcError("nonce does not match")
        if str(claims["tid"]).lower() != self._tenant_id:
            raise OidcError("id_token is from another tenant")
        try:
            claims["oid"] = str(uuid.UUID(str(claims["oid"])))
        except ValueError as exc:
            raise OidcError("oid is not an object id") from exc
        return claims

    async def logout_url(self, post_logout_redirect_uri: str) -> str:
        """Where the browser goes to end the provider's session too (back to the portal when it cannot)."""
        try:
            metadata = await self.metadata()
        except OidcError:
            return post_logout_redirect_uri
        if metadata.end_session_endpoint is None:
            return post_logout_redirect_uri
        query = urlencode(
            {"client_id": self._client_id, "post_logout_redirect_uri": post_logout_redirect_uri}
        )
        return f"{metadata.end_session_endpoint}?{query}"

    async def _fetch_keys(self) -> Mapping[str, Any]:
        try:
            metadata = await self.metadata()
            return await self._get_json(metadata.jwks_uri)
        except OidcError as exc:
            raise ValueError(str(exc)) from exc  # the cache then keeps the keys it has

    async def _get_json(self, url: str) -> dict[str, Any]:
        try:
            response = await self.http.get(url, headers={"Accept": "application/json"})
            response.raise_for_status()
            body: Any = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OidcUnavailable(f"{type(exc).__name__}") from exc
        if not isinstance(body, dict):
            raise OidcUnavailable("not a JSON object")
        return cast("dict[str, Any]", body)
