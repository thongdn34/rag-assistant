"""One browser run: log in to the ERP, open a form, fill it, screenshot it and, in a submit run, send it.

The values come from the caller; nothing on the page decides what happens. Every request is checked by the
route handler and by the egress proxy (`guard.py`, `proxy.py`), the form is checked before it is filled,
and the only POST that may leave for it is exactly the given values plus the ERP's CSRF token. Page text is
returned as data (the caller fences it); errors are codes, never exception text, and the ERP credential is
removed from everything that leaves this module.
"""

import asyncio
import base64
import re
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import urljoin

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, Request, Response, Route, async_playwright

from guard import BlockedLog, Origin, RequestGuard, split_url
from proxy import EgressProxy

LOGIN_PATH = "/login"
CSRF_FIELD = "csrf_token"
PAGE_TEXT_CHARS = 3000
MAX_OPTIONS = 60
JOB_TIMEOUT_S = 40.0
ACTION_TIMEOUT_MS = 10_000
REFERENCE_RE = re.compile(r"^[A-Z]{2}-\d{4,8}$")
# JavaScript is off; these close what remains outside the proxy (DNS lookups, WebRTC).
CHROMIUM_ARGS = [
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
    "--dns-prefetch-disable",
]


@dataclass(frozen=True)
class Form:
    path: str
    action: str
    fields: tuple[str, ...]
    selects: tuple[str, ...]


FORMS = {
    "timesheet": Form(
        "/timesheets/new",
        "/timesheets",
        ("employee_code", "project_code", "work_date", "hours", "task", "note"),
        ("project_code",),
    ),
    "requisition": Form(
        "/requisitions/new",
        "/requisitions",
        ("employee_code", "project_code", "material_code", "quantity", "needed_by", "note"),
        ("project_code", "material_code"),
    ),
}


@dataclass(frozen=True)
class ErpConfig:
    origin: Origin
    username: str
    password: str


@dataclass
class Result:
    ok: bool = False
    sent: bool = False
    """True once the form's POST was let out: the ERP may have stored the entry."""
    error: str | None = None
    reference: str | None = None
    page_text: str = ""
    options: dict[str, list[dict[str, str]]] = field(default_factory=dict[str, list[dict[str, str]]])
    steps: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    blocked: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    screenshot: str | None = None
    """Base64 PNG of the last ERP page (never the login page)."""


class Failed(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail
        """Code-made text only (field names, codes checked by a pattern)."""


class _Run:
    def __init__(self, config: ErpConfig, kind: str, fields: dict[str, str], submit: bool) -> None:
        self.config = config
        self.form = FORMS[kind]
        self.fields = fields
        self.submit = submit
        self.result = Result()
        self.blocked = BlockedLog()
        self.route_guard = RequestGuard(config.origin)
        self.proxy_guard = RequestGuard(config.origin)
        self._step = "start"

    def allow_post(self, path: str, fields: dict[str, str]) -> None:
        self.route_guard.allow_post(path, fields)
        self.proxy_guard.allow_post(path, fields)

    def step(self, name: str) -> None:
        self._step = name

    def done(self, detail: str = "") -> None:
        self.result.steps.append({"name": self._step, "ok": True, "detail": detail})

    def scrub(self, text: str) -> str:
        for secret in (self.config.password, self.config.username):
            text = text.replace(secret, "[redacted]")
        return text

    async def route(self, route: Route, request: Request) -> None:
        reason = self.route_guard.check(request.method, request.url, request.post_data_buffer)
        if reason is None:
            await route.continue_()
            return
        self.blocked.add(request.method, request.url, reason)
        await route.abort("blockedbyclient")

    def path_of(self, url: str) -> str | None:
        found = split_url(url)
        return found[1] if found and found[0] == self.config.origin and not found[2] else None

    async def goto(self, page: Page, path: str) -> None:
        try:
            response = await page.goto(self.config.origin.url + path)
        except PlaywrightError as exc:
            raise Failed("erp_unreachable") from exc
        if response is None or not response.ok or self.path_of(page.url) != path:
            raise Failed("unexpected_page")

    async def login(self, page: Page) -> None:
        self.step("open_login")
        await self.goto(page, LOGIN_PATH)
        self.done()
        self.step("login")
        self.allow_post(LOGIN_PATH, {"username": self.config.username, "password": self.config.password})
        await page.fill("input[name=username]", self.config.username)
        await page.fill("input[name=password]", self.config.password)
        async with page.expect_navigation():
            await page.click("form button[type=submit]")
        if self.path_of(page.url) in (None, LOGIN_PATH):
            raise Failed("login_failed")
        self.done()

    async def check_form(self, page: Page) -> None:
        self.step("check_form")
        form = page.locator("form#entry-form")
        if await form.count() != 1:
            raise Failed("form_changed")
        method = (await form.get_attribute("method") or "get").lower()
        action = urljoin(page.url, await form.get_attribute("action") or "")
        names = [await item.get_attribute("name") for item in await form.locator("[name]").all()]
        if (
            method != "post"
            or self.path_of(action) != self.form.action
            or sorted(str(n) for n in names) != sorted((*self.form.fields, CSRF_FIELD))
            or await form.locator("button[type=submit]").count() != 1
        ):
            raise Failed("form_changed")
        self.done()

    async def read_page(self, page: Page) -> None:
        self.result.page_text = self.scrub(await page.locator("body").inner_text())[:PAGE_TEXT_CHARS]
        for name in self.form.selects:
            options = await page.locator(f"form#entry-form select[name={name}] option").all()
            self.result.options[name] = [
                {
                    "value": self.scrub(await item.get_attribute("value") or "")[:40],
                    "label": self.scrub(await item.inner_text())[:120],
                }
                for item in options[:MAX_OPTIONS]
            ]

    async def fill(self, page: Page) -> None:
        self.step("fill")
        form = page.locator("form#entry-form")
        for name in self.form.fields:
            value = self.fields[name]
            control = form.locator(f"[name={name}]")
            if name in self.form.selects:
                if value not in [o["value"] for o in self.result.options.get(name, [])]:
                    raise Failed("unknown_option", name)
                await control.select_option(value=value)
            else:
                await control.fill(value)
            if await control.input_value() != value:
                raise Failed("fill_mismatch", name)
        self.done(f"{len(self.form.fields)} trường")

    async def screenshot(self, page: Page) -> None:
        if self.path_of(page.url) == LOGIN_PATH:
            return
        with suppress(PlaywrightError):
            image = await page.screenshot(type="png")
            self.result.screenshot = base64.b64encode(image).decode("ascii")

    async def send(self, page: Page) -> None:
        self.step("submit")
        form = page.locator("form#entry-form")
        csrf = await form.locator(f"input[name={CSRF_FIELD}]").input_value()
        self.allow_post(self.form.action, {CSRF_FIELD: csrf, **self.fields})
        try:
            async with page.expect_navigation() as navigation:
                await form.locator("button[type=submit]").click()
            response = cast("Response | None", await navigation.value)
        except PlaywrightError as exc:
            raise Failed(
                "unconfirmed" if self.form.action in self.proxy_guard.sent else "submit_blocked"
            ) from exc
        finally:
            self.result.sent = self.form.action in self.proxy_guard.sent
        if not self.result.sent:
            raise Failed("submit_blocked")
        # "Not saved" only when the ERP's own answer to the POST says so: an error after a redirect (also one
        # this service refused to follow) says nothing about what was stored.
        direct = response is not None and response.request.redirected_from is None
        if direct and response is not None and 400 <= response.status < 500:
            await self.read_page(page)
            raise Failed("erp_rejected")
        self.done()
        self.step("confirm")
        marker = page.locator("[data-reference]")
        reference = (await marker.inner_text()).strip() if await marker.count() == 1 else ""
        if not REFERENCE_RE.match(reference):
            raise Failed("unconfirmed")
        self.result.reference = reference
        self.result.page_text = self.scrub(await page.locator("body").inner_text())[:PAGE_TEXT_CHARS]
        self.done(reference)

    async def drive(self, page: Page) -> None:
        await self.login(page)
        self.step("open_form")
        await self.goto(page, self.form.path)
        self.done()
        await self.check_form(page)
        await self.read_page(page)
        await self.fill(page)
        if self.submit:
            await self.screenshot(page)  # what is about to be sent, should the next steps fail
            await self.send(page)
        self.step("screenshot")
        await self.screenshot(page)
        self.done()

    async def run(self) -> Result:
        page: Page | None = None
        try:
            async with (
                asyncio.timeout(JOB_TIMEOUT_S),
                EgressProxy(self.proxy_guard, self.blocked) as proxy,
                async_playwright() as playwright,
            ):
                browser = await playwright.chromium.launch(
                    proxy={"server": proxy.url, "bypass": "<-loopback>"}, args=CHROMIUM_ARGS
                )
                try:
                    context = await browser.new_context(
                        java_script_enabled=False,
                        service_workers="block",
                        accept_downloads=False,
                        viewport={"width": 900, "height": 1200},
                    )
                    context.set_default_timeout(ACTION_TIMEOUT_MS)
                    await context.route("**/*", self.route)
                    page = await context.new_page()
                    try:
                        await self.drive(page)
                        self.result.ok = True
                    except Failed as exc:
                        self.fail(exc.code, exc.detail)
                        await self.screenshot(page)
                    except PlaywrightError:
                        self.fail("browser_error")
                        await self.screenshot(page)
                finally:
                    await browser.close()
        except (TimeoutError, PlaywrightError, OSError):
            self.fail("timeout" if page is not None else "browser_error")
        self.result.sent = self.form.action in self.proxy_guard.sent
        if not self.result.ok and self.result.error is None:
            self.fail("browser_error")
        self.result.blocked = self.blocked.items
        return self.result

    def fail(self, code: str, detail: str = "") -> None:
        if self.result.error is None:
            self.result.ok = False
            self.result.error = code
            self.result.steps.append({"name": self._step, "ok": False, "detail": detail or code})


async def run_job(config: ErpConfig, kind: str, fields: dict[str, str], *, submit: bool) -> Result:
    return await _Run(config, kind, fields, submit).run()
