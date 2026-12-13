"""A stand-in for Entra ID on this machine, for tests and local trials. Not a real identity provider: it asks
for no password. It does enforce what the api relies on: client id and secret, the exact redirect URI,
single-use short-lived codes and PKCE S256.

    uv run python -m devtools.mock_idp                 # http://localhost:8600, `make dev-idp`

It binds the loopback interface only and refuses anything else.
"""

import argparse
import base64
import hashlib
import hmac
import html
import json
import secrets
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import jwt
import yaml
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

DEFAULT_DIRECTORY = Path(__file__).with_name("mock_directory.yml")
DEFAULT_ISSUER = "http://localhost:8600"
CLIENT_ID = "mhc-portal-mock"
CLIENT_SECRET = "mock-idp-client-secret-not-a-real-one"
CODE_TTL_SECONDS = 60
TOKEN_TTL_SECONDS = 3600
LOOPBACK = ("127.0.0.1", "::1", "localhost")


@dataclass
class Grant:
    user: str
    nonce: str
    challenge: str
    redirect_uri: str
    expires_at: float


@dataclass
class MockIdp:
    """State the tests can change: the users, the signing key, and claims to add or drop."""

    redirect_uris: tuple[str, ...]
    post_logout_uris: tuple[str, ...] = ()
    issuer: str = DEFAULT_ISSUER
    directory: Path = DEFAULT_DIRECTORY
    client_id: str = CLIENT_ID
    client_secret: str = CLIENT_SECRET
    tamper: dict[str, Any] = field(default_factory=dict)
    """Claims to set in the next ID tokens; a value of None removes the claim."""
    disabled: set[str] = field(default_factory=set)
    key_fetches: int = 0

    def __post_init__(self) -> None:
        data = yaml.safe_load(self.directory.read_text(encoding="utf-8"))
        self.tenant_id: str = data["tenant_id"]
        self.users: dict[str, dict[str, Any]] = {user["key"]: dict(user) for user in data["users"]}
        self.codes: dict[str, Grant] = {}
        self.rotate_key()
        self.app = Starlette(
            routes=[
                Route("/.well-known/openid-configuration", self.discovery),
                Route("/authorize", self.authorize),
                Route("/token", self.token, methods=["POST"]),
                Route("/keys", self.keys),
                Route("/logout", self.logout),
            ]
        )

    def rotate_key(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = secrets.token_hex(8)

    # --- endpoints -------------------------------------------------------------------------------

    async def discovery(self, request: Request) -> Response:
        return JSONResponse(
            {
                "issuer": self.issuer,
                "authorization_endpoint": f"{self.issuer}/authorize",
                "token_endpoint": f"{self.issuer}/token",
                "jwks_uri": f"{self.issuer}/keys",
                "end_session_endpoint": f"{self.issuer}/logout",
            }
        )

    async def keys(self, request: Request) -> Response:
        self.key_fetches += 1
        public = json.loads(RSAAlgorithm.to_jwk(self.key.public_key()))
        return JSONResponse({"keys": [{**public, "kid": self.kid, "use": "sig", "alg": "RS256"}]})

    def _authorization_error(self, params: dict[str, str]) -> str | None:
        if params.get("client_id") != self.client_id:
            return "unknown client_id"
        if params.get("redirect_uri") not in self.redirect_uris:
            return "redirect_uri is not registered"
        if params.get("response_type") != "code" or "openid" not in params.get("scope", "").split():
            return "only the authorization code flow with scope openid"
        if params.get("code_challenge_method") != "S256" or not params.get("code_challenge"):
            return "PKCE S256 is required"
        if not params.get("state") or not params.get("nonce"):
            return "state and nonce are required"
        return None

    async def authorize(self, request: Request) -> Response:
        params = dict(request.query_params)
        if problem := self._authorization_error(params):
            return HTMLResponse(f"<p>{html.escape(problem)}</p>", status_code=400)
        picked = params.pop("user", None)
        if picked is None:
            return HTMLResponse(self._picker(params))
        if picked not in self.users or picked in self.disabled:
            return HTMLResponse("<p>this account cannot sign in</p>", status_code=403)
        code = secrets.token_urlsafe(32)
        self.codes[code] = Grant(
            user=picked,
            nonce=params["nonce"],
            challenge=params["code_challenge"],
            redirect_uri=params["redirect_uri"],
            expires_at=time.time() + CODE_TTL_SECONDS,
        )
        query = urlencode({"code": code, "state": params["state"]})
        return RedirectResponse(f"{params['redirect_uri']}?{query}", status_code=302)

    def _picker(self, params: dict[str, str]) -> str:
        hidden = "".join(
            f'<input type="hidden" name="{html.escape(name)}" value="{html.escape(value)}">'
            for name, value in params.items()
        )
        buttons = "".join(
            f'<p><button type="submit" name="user" value="{html.escape(key)}">'
            f"{html.escape(key)}: {html.escape(user['name'])}</button></p>"
            for key, user in self.users.items()
        )
        return (
            '<!doctype html><html lang="en"><meta charset="utf-8"><title>Mock identity provider</title>'
            "<h1>Mock identity provider (development only)</h1>"
            f'<form method="get" action="/authorize">{hidden}{buttons}</form></html>'
        )

    async def token(self, request: Request) -> Response:
        form = {key: str(value) for key, value in (await request.form()).items()}

        def refuse(error: str, status: int = 400) -> Response:
            return JSONResponse({"error": error}, status_code=status)

        if form.get("client_id") != self.client_id or not hmac.compare_digest(
            form.get("client_secret", "").encode(), self.client_secret.encode()
        ):
            return refuse("invalid_client", 401)
        if form.get("grant_type") != "authorization_code":
            return refuse("unsupported_grant_type")
        grant = self.codes.pop(form.get("code", ""), None)  # one use, also when the rest is wrong
        if grant is None or grant.expires_at <= time.time() or form.get("redirect_uri") != grant.redirect_uri:
            return refuse("invalid_grant")
        digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
        if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != grant.challenge:
            return refuse("invalid_grant")
        if grant.user in self.disabled:
            return refuse("invalid_grant")
        return JSONResponse(
            {
                "token_type": "Bearer",
                "access_token": secrets.token_urlsafe(16),
                "expires_in": TOKEN_TTL_SECONDS,
                "id_token": self.id_token(grant.user, grant.nonce),
            }
        )

    async def logout(self, request: Request) -> Response:
        target = request.query_params.get("post_logout_redirect_uri", "")
        if target in self.post_logout_uris:
            return RedirectResponse(target, status_code=302)
        return HTMLResponse("<p>signed out</p>")

    # --- tokens ----------------------------------------------------------------------------------

    def claims(self, user_key: str, nonce: str) -> dict[str, Any]:
        user = self.users[user_key]
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": self.client_id,
            "iat": now,
            "nbf": now,
            "exp": now + TOKEN_TTL_SECONDS,
            "sub": str(uuid.uuid5(uuid.NAMESPACE_URL, f"mock:{user['oid']}")),
            "oid": user["oid"],
            "tid": self.tenant_id,
            "nonce": nonce,
            "preferred_username": user["preferred_username"],
            "name": user["name"],
        }
        if user.get("employee_code"):
            claims["employee_code"] = user["employee_code"]
        if user.get("overage"):
            claims["_claim_names"] = {"groups": "src1"}
            claims["_claim_sources"] = {"src1": {"endpoint": "https://graph.invalid/memberOf"}}
        else:
            claims["groups"] = list(user.get("groups", []))
        claims.update(self.tamper)
        return {name: value for name, value in claims.items() if value is not None}

    def id_token(self, user_key: str, nonce: str) -> str:
        return jwt.encode(
            self.claims(user_key, nonce), self.key, algorithm="RS256", headers={"kid": self.kid}
        )


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8600)
    parser.add_argument("--issuer", help="default http://localhost:<port>")
    parser.add_argument(
        "--redirect-uri",
        action="append",
        help="registered redirect URI (repeatable); default http://localhost:8000/auth/oidc/callback",
    )
    parser.add_argument("--post-logout-uri", action="append", help="default http://localhost:3000/login")
    parser.add_argument("--directory", type=Path, default=DEFAULT_DIRECTORY)
    args = parser.parse_args(argv)
    if args.host not in LOOPBACK:
        parser.error("the mock identity provider only listens on this machine (it asks for no password)")
    idp = MockIdp(
        redirect_uris=tuple(args.redirect_uri or ["http://localhost:8000/auth/oidc/callback"]),
        post_logout_uris=tuple(args.post_logout_uri or ["http://localhost:3000/login"]),
        issuer=args.issuer or f"http://localhost:{args.port}",
        directory=args.directory,
    )
    print(f"mock identity provider: {idp.issuer} client_id={idp.client_id} client_secret={idp.client_secret}")
    print(f"OIDC_TENANT_ID={idp.tenant_id}")
    uvicorn.run(idp.app, host=args.host, port=args.port, access_log=False)


if __name__ == "__main__":
    main()
