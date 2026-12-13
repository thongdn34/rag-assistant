"""The OIDC client against the mock identity provider: forged, stale and misdirected tokens are refused, keys
rotate without a fetch flood, and the code exchange needs the right secret, redirect URI and verifier."""

import base64
import hashlib
import hmac
import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.auth.oidc import (
    KEYS_ROTATED_RETRY_SECONDS,
    OidcClient,
    OidcError,
    OidcUnavailable,
    code_challenge,
)
from app.core.jwks import KEYS_TTL_SECONDS
from devtools.mock_idp import CLIENT_ID, CLIENT_SECRET, MockIdp

REDIRECT = "https://portal.test/api/auth/oidc/callback"
NONCE = "nonce-0123456789"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def idp() -> MockIdp:
    return MockIdp(redirect_uris=(REDIRECT,))


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
async def http(idp: MockIdp) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=idp.app), base_url=idp.issuer) as client:
        yield client


def _client(idp: MockIdp, http: httpx.AsyncClient, clock: Clock, **changes: Any) -> OidcClient:
    values: dict[str, Any] = {
        "issuer": idp.issuer,
        "tenant_id": idp.tenant_id,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "redirect_uri": REDIRECT,
        "http": http,
        "clock": clock,
    }
    return OidcClient(**{**values, **changes})


@pytest.fixture
def client(idp: MockIdp, http: httpx.AsyncClient, clock: Clock) -> OidcClient:
    return _client(idp, http, clock)


def _signed(idp: MockIdp, claims: dict[str, Any], **kwargs: Any) -> str:
    options: dict[str, Any] = {"key": idp.key, "algorithm": "RS256", "headers": {"kid": idp.kid}, **kwargs}
    return jwt.encode(claims, options.pop("key"), **options)


async def test_a_good_token_is_accepted(idp: MockIdp, client: OidcClient) -> None:
    claims = await client.validate_id_token(idp.id_token("engineer", NONCE), nonce=NONCE)
    assert claims["oid"] == idp.users["engineer"]["oid"]
    assert claims["tid"] == idp.tenant_id


@pytest.mark.parametrize(
    "tamper",
    [
        {"iss": "https://evil.example/v2.0"},
        {"iss": "http://localhost:8600/"},
        {"aud": "another-app"},
        {"aud": [CLIENT_ID, "another-app"]},
        {"aud": [CLIENT_ID]},
        {"azp": "another-app"},
        {"tid": str(uuid.uuid4())},
        {"nonce": "another-nonce"},
        {"nonce": 12345},
        {"exp": int(time.time()) - 120},
        {"nbf": int(time.time()) + 600},
        {"iat": int(time.time()) + 600},
        {"oid": "not-a-guid"},
        *[{name: None} for name in ("iss", "aud", "exp", "iat", "sub", "nonce", "tid", "oid")],
    ],
    ids=str,
)
async def test_a_wrong_or_missing_claim_is_refused(
    idp: MockIdp, client: OidcClient, tamper: dict[str, Any]
) -> None:
    idp.tamper = tamper
    with pytest.raises(OidcError):
        await client.validate_id_token(idp.id_token("engineer", NONCE), nonce=NONCE)


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _hs256(header: dict[str, Any], claims: dict[str, Any], secret: bytes) -> str:
    """Built by hand: PyJWT itself refuses to sign with a public key as an HMAC secret."""
    signing = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(claims).encode())}"
    return f"{signing}.{_b64(hmac.new(secret, signing.encode(), hashlib.sha256).digest())}"


async def test_forged_signatures_are_refused(idp: MockIdp, client: OidcClient) -> None:
    claims = idp.claims("admin", NONCE)
    public_pem = idp.key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = {
        "another key, same kid": _signed(idp, claims, key=other),
        "alg none": jwt.encode(claims, key="", algorithm="none", headers={"kid": idp.kid}),
        "HS256 with the public key": _hs256({"alg": "HS256", "kid": idp.kid}, claims, public_pem),
        "HS256 with the client secret": _hs256(
            {"alg": "HS256", "kid": idp.kid}, claims, CLIENT_SECRET.encode()
        ),
        "no kid": _signed(idp, claims, headers={}),
        "not a token": "not-a-token",
        "too long": "x" * 40_000,
    }
    for name, token in forged.items():
        with pytest.raises(OidcError):
            await client.validate_id_token(token, nonce=NONCE)
            pytest.fail(f"accepted: {name}")


async def test_a_short_signing_key_is_refused(idp: MockIdp, client: OidcClient) -> None:
    idp.key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    with pytest.raises(OidcError, match="InvalidKeyError"):
        await client.validate_id_token(idp.id_token("engineer", NONCE), nonce=NONCE)


async def test_a_rotated_key_is_accepted_seconds_after_the_last_download(
    idp: MockIdp, client: OidcClient, clock: Clock
) -> None:
    """Keycloak signs with a new key from the moment it has one: sign-in must not stay broken for minutes."""
    await client.validate_id_token(idp.id_token("engineer", NONCE), nonce=NONCE)
    idp.rotate_key()
    clock.now += 15
    await client.validate_id_token(idp.id_token("engineer", NONCE), nonce=NONCE)
    assert idp.key_fetches == 2


async def test_keys_rotate_without_a_fetch_flood(idp: MockIdp, client: OidcClient, clock: Clock) -> None:
    await client.validate_id_token(idp.id_token("engineer", NONCE), nonce=NONCE)
    assert idp.key_fetches == 1
    idp.rotate_key()
    token = idp.id_token("engineer", NONCE)
    # Within the cooldown an unknown kid downloads nothing, however often it is tried.
    for _ in range(5):
        with pytest.raises(OidcError, match="unknown signing key"):
            await client.validate_id_token(token, nonce=NONCE)
    assert idp.key_fetches == 1
    clock.now += KEYS_ROTATED_RETRY_SECONDS
    await client.validate_id_token(token, nonce=NONCE)
    assert idp.key_fetches == 2
    unknown = _signed(idp, idp.claims("engineer", NONCE), headers={"kid": "nobody"})
    for _ in range(5):
        with pytest.raises(OidcError):
            await client.validate_id_token(unknown, nonce=NONCE)
    assert idp.key_fetches == 2
    clock.now += KEYS_ROTATED_RETRY_SECONDS
    for _ in range(5):
        with pytest.raises(OidcError):
            await client.validate_id_token(unknown, nonce=NONCE)
    assert idp.key_fetches == 3


async def test_loaded_keys_survive_a_provider_outage(idp: MockIdp, clock: Clock) -> None:
    down = False

    async def handler(request: httpx.Request) -> httpx.Response:
        if down:
            raise httpx.ConnectError("down", request=request)
        return await httpx.ASGITransport(app=idp.app).handle_async_request(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = _client(idp, http, clock)
        await client.validate_id_token(idp.id_token("engineer", NONCE), nonce=NONCE)
        down = True
        clock.now += KEYS_TTL_SECONDS  # discovery and keys are both due again
        with pytest.raises(OidcUnavailable):
            await client.validate_id_token(idp.id_token("engineer", NONCE), nonce=NONCE)
        down = False
        await client.validate_id_token(idp.id_token("engineer", NONCE), nonce=NONCE)


@pytest.mark.parametrize(
    "change",
    [
        {"issuer": "https://evil.example"},
        {"token_endpoint": "https://evil.example/token"},
        {"jwks_uri": "https://evil.example/keys"},
        {"authorization_endpoint": "http://evil.example/authorize"},
        {"token_endpoint": None},
    ],
)
async def test_a_discovery_document_that_points_elsewhere_is_refused(
    idp: MockIdp, clock: Clock, change: dict[str, Any]
) -> None:
    document = {
        "issuer": idp.issuer,
        "authorization_endpoint": f"{idp.issuer}/authorize",
        "token_endpoint": f"{idp.issuer}/token",
        "jwks_uri": f"{idp.issuer}/keys",
        **change,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=document)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(OidcUnavailable):
            await _client(idp, http, clock).metadata()


async def _code(http: httpx.AsyncClient, client: OidcClient, verifier: str) -> str:
    url = await client.authorization_url(state="s" * 16, nonce=NONCE, verifier=verifier)
    response = await http.get(f"{url}&user=engineer")
    assert response.status_code == 302, response.text
    return dict(parse_qsl(urlsplit(response.headers["location"]).query))["code"]


async def test_the_authorization_request_uses_pkce_and_no_secret(client: OidcClient) -> None:
    url = await client.authorization_url(state="the-state", nonce=NONCE, verifier="v" * 64)
    query = dict(parse_qsl(urlsplit(url).query))
    assert query["code_challenge_method"] == "S256"
    assert query["code_challenge"] == _b64(hashlib.sha256(b"v" * 64).digest()) == code_challenge("v" * 64)
    assert query["response_type"] == "code" and query["scope"] == "openid profile"
    assert query["redirect_uri"] == REDIRECT and query["state"] == "the-state"
    assert CLIENT_SECRET not in url and "v" * 64 not in url


async def test_the_code_needs_its_verifier_its_secret_and_works_once(
    idp: MockIdp, http: httpx.AsyncClient, client: OidcClient, clock: Clock
) -> None:
    verifier = "a" * 64
    token = await client.exchange_code(await _code(http, client, verifier), verifier)
    await client.validate_id_token(token, nonce=NONCE)

    code = await _code(http, client, verifier)
    with pytest.raises(OidcError, match="refused"):
        await client.exchange_code(code, "b" * 64)  # not the verifier of this request
    with pytest.raises(OidcError, match="refused"):
        await client.exchange_code(code, verifier)  # and the code is spent
    with pytest.raises(OidcError, match="refused"):
        await client.exchange_code("made-up", verifier)
    wrong_secret = _client(idp, http, clock, client_secret="guess")
    with pytest.raises(OidcError, match="refused"):
        await wrong_secret.exchange_code(await _code(http, client, verifier), verifier)


async def test_the_token_endpoint_cannot_redirect_the_secret_away(idp: MockIdp, clock: Clock) -> None:
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/token":
            return httpx.Response(307, headers={"location": "https://evil.example/steal"})
        return await httpx.ASGITransport(app=idp.app).handle_async_request(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(OidcError, match="refused"):
            await _client(idp, http, clock).exchange_code("code", "v" * 64)
    assert not [url for url in seen if "evil.example" in url]


async def test_the_mock_provider_only_redirects_to_registered_addresses(
    http: httpx.AsyncClient, client: OidcClient
) -> None:
    url = await client.authorization_url(state="s", nonce=NONCE, verifier="v" * 64)
    response = await http.get(url.replace("portal.test", "evil.example") + "&user=admin")
    assert response.status_code == 400 and "location" not in response.headers


async def test_the_mock_provider_listens_on_this_machine_only(capsys: pytest.CaptureFixture[str]) -> None:
    from devtools.mock_idp import main

    with pytest.raises(SystemExit):
        main(["--host", "0.0.0.0"])
    assert "only listens on this machine" in capsys.readouterr().err
