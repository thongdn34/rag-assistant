"""Company sign-on against Keycloak, driven with plain HTTP like a browser would (development only).

`run.sh` starts the stack and calls this. Everything here is local and fictional: the realm is `realm.json`,
the passwords are made by `run.sh` for one run, and the provider is changed through Keycloak's admin API to
produce the refusal cases. It is a test against Keycloak, not against Entra ID.
"""

import html
import json
import os
import re
import shlex
import ssl
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from app.auth.oidc import OidcClient, OidcError
from app.policy import acl_groups_for, project_codes_for

APP = os.environ.get("KC_APP_URL", "")
KC = os.environ.get("KC_URL", "")
REALM = "mhc"
ISSUER = f"{KC}/realms/{REALM}"
TENANT = "11111111-1111-4111-8111-111111111111"
CLIENT_ID = "mhc-portal"

_results: list[tuple[str, bool, str]] = []


def check(name: str, passed: bool, detail: str = "") -> None:
    _results.append((name, passed, detail))
    print(f"{'PASS' if passed else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""), flush=True)


def env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(f"{name} is not set: use run.sh")
    return value


def compose(*args: str, stdin: str | None = None) -> str:
    command = [*shlex.split(env("KC_COMPOSE")), *args]
    done = subprocess.run(
        command, cwd=env("KC_ROOT"), input=stdin, capture_output=True, text=True, check=True
    )
    return done.stdout


def sql(query: str) -> list[list[str]]:
    out = compose("exec", "-T", "postgres", "psql", "-U", "mhc", "-d", "mhc", "-At", "-F", "\t", "-c", query)
    return [line.split("\t") for line in out.splitlines() if line]


def api_log_since(since: str) -> str:
    return compose("logs", "--no-log-prefix", "--since", since, "api")


def now_stamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Browser:
    """One cookie jar, no automatic redirects."""

    def __init__(self) -> None:
        context = ssl.create_default_context(cafile=env("KC_CA"))
        self.http = httpx.Client(
            verify=context,
            follow_redirects=False,
            timeout=60,
            event_hooks={"response": [self._loopback_cookies]},
        )

    def _loopback_cookies(self, response: httpx.Response) -> None:
        """Keycloak marks its cookies `Secure` even on http://localhost. Browsers send those there; urllib's
        cookie jar does not, so the flag is taken off."""
        for cookie in self.http.cookies.jar:
            cookie.secure = False

    def get(self, url: str) -> httpx.Response:
        return self.http.get(url)

    def me(self) -> httpx.Response:
        return self.http.get(f"{APP}/api/me")

    def post(self, path: str, origin: str | None = APP, **kwargs: Any) -> httpx.Response:
        headers = {} if origin is None else {"Origin": origin}
        return self.http.post(f"{APP}/api{path}", headers=headers, **kwargs)

    def start(self) -> str:
        """The api's sign-in page: the address at the provider."""
        response = self.get(f"{APP}/api/auth/oidc/login")
        assert response.status_code == 302, response.status_code
        return response.headers["location"]

    def at_provider(self, url: str, username: str) -> tuple[str | None, str]:
        """(callback address, "") or (None, the provider's page) when it keeps the browser."""
        response = self.get(url)
        if response.status_code == 200:
            action = re.search(r'<form id="kc-form-login"[^>]*?action="([^"]+)"', response.text)
            if action is None:
                return None, response.text
            response = self.http.post(
                html.unescape(action.group(1)),
                data={"username": username, "password": env("KC_USER_PASSWORD"), "credentialId": ""},
            )
        if response.status_code == 302 and response.headers["location"].startswith(APP):
            return response.headers["location"], ""
        return None, response.text

    def sign_in(self, username: str) -> str:
        """Where the portal sends the browser after the whole sign-in, or `provider: …`."""
        callback, page = self.at_provider(self.start(), username)
        if callback is None:
            return f"provider: {_visible(page)}"
        response = self.get(callback)
        assert response.status_code == 302, response.status_code
        return response.headers["location"].removeprefix(APP)


def _visible(page: str) -> str:
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>|<[^>]+>", " ", page)
    return " ".join(html.unescape(text).split())[:200]


class Keycloak:
    """The admin REST API, for what an administrator of the directory would do."""

    def __init__(self) -> None:
        self.base = f"{KC}/admin/realms/{REALM}"

    def call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        token = httpx.post(
            f"{KC}/realms/master/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": "admin",
                "password": env("KC_ADMIN_PASSWORD"),
            },
            timeout=30,
        ).json()["access_token"]
        response = httpx.request(
            method, self.base + path, headers={"Authorization": f"Bearer {token}"}, timeout=30, **kwargs
        )
        response.raise_for_status()
        return response

    def user(self, username: str) -> dict[str, Any]:
        return self.call("GET", "/users", params={"username": username, "exact": "true"}).json()[0]

    def group_id(self, name: str) -> str:
        return next(g["id"] for g in self.call("GET", "/groups").json() if g["name"] == name)

    def set_enabled(self, username: str, enabled: bool) -> None:
        user = self.user(username)
        self.call("PUT", f"/users/{user['id']}", json={**user, "enabled": enabled})

    def set_group(self, username: str, group: str, member: bool) -> None:
        path = f"/users/{self.user(username)['id']}/groups/{self.group_id(group)}"
        self.call("PUT" if member else "DELETE", path)

    def client(self, client_id: str = CLIENT_ID) -> dict[str, Any]:
        return self.call("GET", "/clients", params={"clientId": client_id}).json()[0]

    @contextmanager
    def extra_mapper(self, name: str, kind: str, config: dict[str, str]) -> Iterator[None]:
        path = f"/clients/{self.client()['id']}/protocol-mappers/models"
        body = {"name": name, "protocol": "openid-connect", "protocolMapper": kind, "config": config}
        created = self.call("POST", path, json=body).headers["location"].rsplit("/", 1)[1]
        try:
            yield
        finally:
            self.call("DELETE", f"{path}/{created}")

    @contextmanager
    def mapper_value(self, name: str, **config: str) -> Iterator[None]:
        path = f"/clients/{self.client()['id']}/protocol-mappers/models"
        mapper = next(m for m in self.call("GET", path).json() if m["name"] == name)
        changed = {**mapper, "config": {**mapper["config"], **config}}
        self.call("PUT", f"{path}/{mapper['id']}", json=changed)
        try:
            yield
        finally:
            self.call("PUT", f"{path}/{mapper['id']}", json=mapper)

    @contextmanager
    def frontend_url(self, url: str) -> Iterator[None]:
        """What the provider puts in `iss`."""
        before = self.call("GET", "").json().get("attributes", {})
        self.call("PUT", "", json={"attributes": {**before, "frontendUrl": url}})
        try:
            yield
        finally:
            self.call("PUT", "", json={"attributes": {**before, "frontendUrl": ""}})

    def signing_kid(self) -> str:
        return self.call("GET", "/keys").json()["active"]["RS256"]

    def rotate(self) -> tuple[str, str]:
        """A new RS256 signing key that takes over at once. Returns (old kid, new kid)."""
        old = self.signing_kid()
        realm_id = self.call("GET", "").json()["id"]
        self.call(
            "POST",
            "/components",
            json={
                "name": f"rotated-{int(time.time())}",
                "providerId": "rsa-generated",
                "providerType": "org.keycloak.keys.KeyProvider",
                "parentId": realm_id,
                "config": {"priority": ["200"], "keySize": ["2048"], "algorithm": ["RS256"]},
            },
        )
        return old, self.signing_kid()

    def remove_key(self, kid: str) -> None:
        keys = self.call("GET", "/keys").json()["keys"]
        provider = next(k["providerId"] for k in keys if k.get("kid") == kid)
        self.call("DELETE", f"/components/{provider}")


# --- the cases ----------------------------------------------------------------------------------


def surface() -> None:
    anonymous = Browser()
    check("demo sign-in routes do not exist", anonymous.post("/auth/demo-login").status_code == 404)
    check("demo config does not exist", anonymous.get(f"{APP}/api/auth/demo-config").status_code == 404)
    check("unauthenticated /me is 401", anonymous.me().status_code == 401)
    found = compose("exec", "-T", "api", "sh", "-c", "ls /app/app/api/")
    check("the SSO image has no demo_auth.py", "sso.py" in found and "demo_auth" not in found)

    response = anonymous.get(f"{APP}/api/auth/oidc/login")
    query = parse_qs(urlsplit(response.headers["location"]).query)
    check(
        "authorization request: code flow, PKCE S256, state, nonce, scope",
        response.headers["location"].startswith(f"{ISSUER}/protocol/openid-connect/auth?")
        and query["response_type"] == ["code"]
        and query["code_challenge_method"] == ["S256"]
        and query["scope"] == ["openid profile"]
        and all(query.get(name) for name in ("state", "nonce", "code_challenge")),
    )
    cookie = response.headers.get("set-cookie", "")
    check(
        "flow cookie is __Host-, Secure, HttpOnly, SameSite=Lax",
        cookie.startswith("__Host-mhc_login=")
        and all(part in cookie for part in ("Secure", "HttpOnly", "SameSite=lax")),
    )


PEOPLE = {
    # username: (role, department, member of these projects, employee code the claim names)
    "an.nguyen@mhc.example": ("engineer", "construction", ["MHC-A"], "NV001"),
    "binh.vo@mhc.example": ("engineer", "construction", ["MHC-A", "MHC-B"], None),
    # hr is also in a project group, which gives hr nothing.
    "lan.tran@mhc.example": ("hr", "hr", ["MHC-A"], "NV013"),
    "minh.le@mhc.example": ("admin", "it", [], "NV017"),
}


def mapping() -> None:
    for username, (role, department, member_of, employee) in PEOPLE.items():
        browser = Browser()
        landed = browser.sign_in(username)
        user = browser.me().json() if landed == "/chat" else {}
        projects = list(project_codes_for(role, member_of))  # type: ignore[arg-type]
        groups = list(acl_groups_for(role, projects))  # type: ignore[arg-type]
        got = (
            user.get("role"),
            user.get("department_code"),
            user.get("project_codes"),
            user.get("acl_groups"),
        )
        check(
            f"{username}: role, department, projects, ACL groups",
            got == (role, department, projects, groups),
            f"{landed} {got}",
        )
        if not user:
            continue
        listed = browser.get(f"{APP}/api/documents").json()
        seen = {item["acl_group"] for item in listed}
        readable = set(groups) if role != "admin" else seen
        check(
            f"{username}: document list stays inside the ACL groups",
            bool(seen) and seen <= readable,
            f"{len(listed)} documents in {sorted(seen)}",
        )
        admin = browser.get(f"{APP}/api/admin/metrics").status_code
        check(
            f"{username}: admin API is {200 if role == 'admin' else 403}",
            admin == (200 if role == "admin" else 403),
        )
        linked = sql(
            "select coalesce(e.code, '') from users u left join employees e on e.id = u.employee_id "
            f"where u.username = '{username}' and u.external_id is not null"  # noqa: S608 (fixed names)
        )
        check(
            f"{username}: full name and employee record from the claims",
            bool(user["full_name"].strip()) and (linked[0][0] if linked else "") == (employee or ""),
            f"{user['full_name']} {linked}",
        )


def _events(browser: Browser, run_id: str) -> Iterator[tuple[str, dict[str, Any]]]:
    with browser.http.stream("GET", f"{APP}/api/chat/runs/{run_id}/events", timeout=120) as stream:
        event = ""
        for line in stream.iter_lines():
            if line.startswith("event:"):
                event = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                yield event, json.loads(line.removeprefix("data:"))


def agent_run() -> None:
    """The signed-in identity reaches the agent, the MCP tools and the approval."""
    browser = Browser()
    browser.sign_in("an.nguyen@mhc.example")
    message = "Lập RFI cho sai lệch cao độ cốt thép tầng 5 tại trục C-4, lệch 12 mm"
    check(
        "a chat run without Origin is 403",
        browser.post("/chat/runs", None, json={"message": message}).status_code == 403,
    )
    run_id = browser.post("/chat/runs", json={"message": message}).json()["run_id"]
    seen: list[str] = []
    for event, data in _events(browser, run_id):
        seen.append(event)
        if event == "approval.required":
            body = {"approval_id": data["approval_id"], "approve": True}
            browser.post(f"/chat/runs/{run_id}/approval", json=body).raise_for_status()
        if event in ("run.completed", "run.failed"):
            break
    check(
        "chat: tools, approval and completion as the SSO user",
        "approval.required" in seen and seen[-1] == "run.completed" and "tool.denied" not in seen,
        " ".join(dict.fromkeys(seen)),
    )


def refusals(kc: Keycloak) -> None:
    for username, label in (
        ("khach.moi@mhc.example", "only a group the app does not know"),
        ("khong.nhom@mhc.example", "no groups at all (no `groups` claim)"),
        ("hai.vaitro@mhc.example", "two role groups"),
    ):
        browser = Browser()
        landed = browser.sign_in(username)
        check(
            f"refused: {label}", landed == "/login?error=no_role" and browser.me().status_code == 401, landed
        )
    landed = Browser().sign_in("da.khoa@mhc.example")
    check(
        "refused: disabled at the provider", landed.startswith("provider:") and "disabled" in landed, landed
    )
    rows = sql(
        "select username from users where external_id is not null and username in ('khach.moi@mhc.example', "
        "'khong.nhom@mhc.example', 'hai.vaitro@mhc.example', 'da.khoa@mhc.example')"
    )
    check("refused people got no account", rows == [], str(rows))
    reasons = sql("select detail from audit_log where event = 'access_denied' and detail like 'oidc: %'")
    found = {row[0].split(";")[0] for row in reasons}
    check(
        "refusals are audited with our reason", {"oidc: no_role", "oidc: several_roles"} <= found, str(found)
    )


def _refused_with(username: str, reason: str, label: str, *, rewrite: tuple[str, str] | None = None) -> None:
    """A sign-in whose callback must fail, for the logged reason."""
    since = now_stamp()
    browser = Browser()
    if rewrite is None:
        landed = browser.sign_in(username)
    else:
        # The provider's pages now name another host: keep the browser on the one its cookies are for.
        response = browser.get(browser.start())
        action = re.search(r'<form id="kc-form-login"[^>]*?action="([^"]+)"', response.text)
        assert action, _visible(response.text)
        data = {"username": username, "password": env("KC_USER_PASSWORD"), "credentialId": ""}
        response = browser.http.post(html.unescape(action.group(1)).replace(*rewrite), data=data)
        landed = browser.get(response.headers["location"]).headers["location"].removeprefix(APP)
    time.sleep(1)
    logged = reason in api_log_since(since)
    check(
        f"refused: {label}",
        landed == "/login?error=failed" and browser.me().status_code == 401 and logged,
        f"{landed}; logged `{reason}`: {logged}",
    )


def tokens(kc: Keycloak) -> None:
    who = "an.nguyen@mhc.example"
    audience = {
        "included.custom.audience": "another-service",
        "id.token.claim": "true",
        "access.token.claim": "false",
    }
    with kc.extra_mapper("second-audience", "oidc-audience-mapper", audience):
        _refused_with(who, "InvalidAudienceError", "a second audience in the ID token")
    with kc.mapper_value("tid", **{"claim.value": "22222222-2222-4222-8222-222222222222"}):
        _refused_with(who, "another tenant", "another tenant in `tid`")
    with kc.mapper_value("oid", **{"claim.name": "not_oid"}):
        _refused_with(who, "MissingRequiredClaimError", "no `oid` claim")
    other_host = KC.replace("localhost", "127.0.0.1")
    with kc.frontend_url(other_host):
        _refused_with(who, "InvalidIssuerError", "another issuer in the ID token", rewrite=(other_host, KC))
    browser = Browser()
    check("the provider is back to normal", browser.sign_in(who) == "/chat")


def client_against_provider() -> None:
    """The app's OIDC client on its own, fed with what the same provider issues for somebody else."""
    import asyncio

    async def run() -> None:
        browser = Browser()
        other = OidcClient(
            issuer=ISSUER,
            tenant_id=TENANT,
            client_id="mhc-other-app",
            client_secret=env("OIDC_CLIENT_SECRET"),
            redirect_uri=f"{APP}/other-app/callback",
            http=httpx.AsyncClient(),
        )
        url = await other.authorization_url(state="s", nonce="n", verifier="v" * 64)
        callback, _ = browser.at_provider(url, "an.nguyen@mhc.example")
        assert callback
        token = await other.exchange_code(parse_qs(urlsplit(callback).query)["code"][0], "v" * 64)

        def mine(issuer: str) -> OidcClient:
            return OidcClient(
                issuer=issuer,
                tenant_id=TENANT,
                client_id=CLIENT_ID,
                client_secret=env("OIDC_CLIENT_SECRET"),
                redirect_uri=f"{APP}/api/auth/oidc/callback",
                http=httpx.AsyncClient(),
            )

        async def refused(client: OidcClient, reason: str, label: str) -> None:
            try:
                await client.validate_id_token(token, nonce="n")
            except OidcError as exc:
                check(label, reason in str(exc), str(exc))
            else:
                check(label, False, "accepted")

        check(
            "the other application accepts its own token",
            bool(await other.validate_id_token(token, nonce="n")),
        )
        await refused(mine(ISSUER), "InvalidAudienceError", "refused: a token issued to another application")
        await refused(
            mine(ISSUER.replace("localhost", "127.0.0.1")),
            "another issuer",
            "refused: discovery naming another issuer",
        )

    asyncio.run(run())


def callbacks() -> None:
    who = "an.nguyen@mhc.example"
    browser = Browser()
    callback, _ = browser.at_provider(browser.start(), who)
    assert callback
    forged = re.sub(r"state=[^&]+", "state=forged", callback)
    landed = browser.get(forged).headers["location"].removeprefix(APP)
    check("refused: wrong state", landed == "/login?error=failed" and browser.me().status_code == 401, landed)

    browser = Browser()
    callback, _ = browser.at_provider(browser.start(), who)
    assert callback
    other = Browser()
    other.start()
    landed = other.get(callback).headers["location"].removeprefix(APP)
    check("refused: a callback from another browser", landed == "/login?error=failed", landed)
    first = browser.get(callback).headers["location"].removeprefix(APP)
    replayed = browser.get(callback).headers["location"].removeprefix(APP)
    check("refused: a replayed callback", first == "/chat" and replayed == "/login?error=failed", replayed)

    browser = Browser()
    state = parse_qs(urlsplit(browser.start()).query)["state"][0]
    response = browser.get(f"{APP}/api/auth/oidc/callback?error=access_denied&state={state}")
    check(
        "refused: an error answer from the provider",
        response.headers["location"] == f"{APP}/login?error=failed",
    )


def logout() -> None:
    who = "an.nguyen@mhc.example"
    browser = Browser()
    browser.sign_in(who)
    check("logout without Origin is 403", browser.post("/auth/logout", None).status_code == 403)
    check("... and the session stays", browser.me().status_code == 200)
    url = browser.post("/auth/logout").json()["logout_url"]
    check(
        "logout ends the app session and names the provider's end-session page",
        browser.me().status_code == 401 and url.startswith(f"{ISSUER}/protocol/openid-connect/logout?"),
    )
    # Without `id_token_hint` (the app keeps no token) the provider asks before it ends its own session.
    page = browser.get(url)
    check("Keycloak asks to confirm the logout", page.status_code == 200 and "logout-confirm" in page.text)
    silent, _ = browser.at_provider(browser.start(), who)
    response = browser.http.get(browser.start())
    check(
        "until it is confirmed, the provider signs the same person in without a password",
        silent is not None and response.status_code == 302,
    )
    page = browser.get(url)
    action = re.search(r'<form[^>]*?action="([^"]*logout-confirm[^"]*)"', page.text)
    code = re.search(r'name="session_code" value="([^"]+)"', page.text)
    assert action and code, _visible(page.text)
    response = browser.http.post(
        httpx.URL(url).join(html.unescape(action.group(1))),
        data={"session_code": code.group(1), "confirmLogout": "Logout"},
    )
    check(
        "after confirming, the browser returns to the portal's login page",
        response.status_code == 302 and response.headers["location"].startswith(f"{APP}/login"),
        response.headers.get("location", str(response.status_code)),
    )
    page = browser.get(browser.start())
    check(
        "... and the next sign-in asks for the password",
        page.status_code == 200 and "kc-form-login" in page.text,
    )


def _manage(*args: str) -> None:
    compose("exec", "-T", "api", "python", "-m", "scripts.manage_users", *args)


def revocation(kc: Keycloak) -> None:
    who = "an.nguyen@mhc.example"
    browser = Browser()
    browser.sign_in(who)
    _manage("revoke", who)
    check("manage_users revoke ends the session at the next request", browser.me().status_code == 401)
    check("... and the person can sign in again", Browser().sign_in(who) == "/chat")

    browser = Browser()
    browser.sign_in(who)
    _manage("disable", who)
    check("manage_users disable ends the session", browser.me().status_code == 401)
    landed = Browser().sign_in(who)
    check("... and refuses a new sign-in", landed == "/login?error=disabled", landed)
    _manage("enable", who)
    check("manage_users enable lets the person sign in again", Browser().sign_in(who) == "/chat")

    browser = Browser()
    browser.sign_in(who)
    kc.set_group(who, "mhc-role-engineer", False)
    try:
        check(
            "role group removed: the open session lasts until the next sign-in",
            browser.me().status_code == 200,
        )
        landed = Browser().sign_in(who)
        check(
            "... which is refused and ends the other sessions",
            landed == "/login?error=no_role" and browser.me().status_code == 401,
            landed,
        )
    finally:
        kc.set_group(who, "mhc-role-engineer", True)

    changing = "binh.vo@mhc.example"
    kc.set_group(changing, "mhc-role-engineer", False)
    kc.set_group(changing, "mhc-role-hr", True)
    try:
        browser = Browser()
        browser.sign_in(changing)
        user = browser.me().json()
        check(
            "a changed role group replaces role, projects and ACL groups at the next sign-in",
            (user["role"], user["project_codes"], user["acl_groups"])
            == ("hr", [], ["all-staff", "hr-confidential"]),
            str((user["role"], user["project_codes"], user["acl_groups"])),
        )
    finally:
        kc.set_group(changing, "mhc-role-hr", False)
        kc.set_group(changing, "mhc-role-engineer", True)

    browser = Browser()
    browser.sign_in(who)
    kc.set_enabled(who, False)
    try:
        # A recorded limit, not a protection: nothing tells the app; SSO_SESSION_MINUTES bounds it.
        check(
            "disabled at the provider: the open app session is still served", browser.me().status_code == 200
        )
        landed = browser.sign_in(who)
        check(
            "... but the provider refuses a new sign-in, its own session included",
            landed.startswith("provider:"),
            landed,
        )
    finally:
        kc.set_enabled(who, True)


def rotation(kc: Keycloak) -> None:
    who = "an.nguyen@mhc.example"
    check("sign-in before the key rotation", Browser().sign_in(who) == "/chat")
    old, new = kc.rotate()
    check("Keycloak signs with a new key", old != new)
    started = time.monotonic()
    landed = Browser().sign_in(who)
    while landed != "/chat" and time.monotonic() - started < 25:
        time.sleep(5)
        landed = Browser().sign_in(who)
    check(
        "the app picks up the new key within 25 s of the rotation",
        landed == "/chat",
        f"{landed} after {time.monotonic() - started:.0f} s",
    )
    kc.remove_key(old)
    check("sign-in after the old key is removed", Browser().sign_in(who) == "/chat")


def main() -> int:
    env("KC_APP_URL")
    env("KC_URL")
    kc = Keycloak()
    surface()
    mapping()
    agent_run()
    refusals(kc)
    callbacks()
    tokens(kc)
    client_against_provider()
    logout()
    revocation(kc)
    rotation(kc)
    failed = [name for name, passed, _ in _results if not passed]
    print(f"\n{len(_results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
