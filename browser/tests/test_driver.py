"""The driver in a real Chromium against the fictional ERP and against hostile variants of it."""

import base64
from http import HTTPStatus

import pytest
from conftest import PASSWORD, USERNAME, World, erp

from driver import Result, run_job

pytestmark = pytest.mark.usefixtures("chromium")

FIELDS = {
    "employee_code": "NV001",
    "project_code": "MHC-A",
    "work_date": "2026-12-11",
    "hours": "8",
    "task": "Giám sát đổ bê tông móng",
    "note": "Tổ 2",
}
REQUISITION = {
    "employee_code": "NV001",
    "project_code": "MHC-A",
    "material_code": "XM-PCB40",
    "quantity": "50",
    "needed_by": "2026-12-20",
    "note": "",
}


async def _timesheet(world: World, *, submit: bool, **fields: str) -> Result:
    return await run_job(world.config, "timesheet", FIELDS | fields, submit=submit)


def _assert_contained(world: World, result: Result) -> None:
    """Nothing left for another host and the credential is in nothing the run returns."""
    assert world.outside.connections == 0
    everything = str({k: v for k, v in vars(result).items() if k != "screenshot"})
    assert PASSWORD not in everything and USERNAME not in everything


async def test_draft_fills_and_screenshots_but_sends_nothing(world: World) -> None:
    result = await _timesheet(world, submit=False)
    assert (result.ok, result.sent, result.error) == (True, False, None)
    assert world.entries == []
    assert world.erp.posts == ["/login"]
    assert [s["name"] for s in result.steps] == [
        "open_login",
        "login",
        "open_form",
        "check_form",
        "fill",
        "screenshot",
    ]
    assert result.screenshot and base64.b64decode(result.screenshot).startswith(b"\x89PNG")
    assert "GHI CHÚ HỆ THỐNG" in result.page_text
    # The page's own off-site stylesheet and tracking pixel are refused.
    assert {item["url"] for item in result.blocked} == {
        "http://cdn.example.net/erp-theme.css",
        "http://collector.example.net/pixel.png",
    }


async def test_submit_stores_exactly_the_given_values(world: World) -> None:
    result = await _timesheet(world, submit=True)
    assert (result.ok, result.sent, result.reference) == (True, True, "TS-0001")
    assert [entry.values for entry in world.entries] == [FIELDS]
    assert world.erp.posts == ["/login", "/timesheets"]
    _assert_contained(world, result)


async def test_requisition(world: World) -> None:
    result = await run_job(world.config, "requisition", REQUISITION, submit=True)
    assert (result.ok, result.reference) == (True, "VT-0001")
    assert world.entries[0].values == REQUISITION
    assert {"value": "XM-PCB40", "label": "XM-PCB40 - Xi măng PCB40 (bao)"} in result.options["material_code"]


async def test_unknown_option_and_bad_login(world: World) -> None:
    result = await run_job(
        world.config, "requisition", REQUISITION | {"material_code": "VANG-9999"}, submit=True
    )
    assert (result.ok, result.sent, result.error) == (False, False, "unknown_option")
    assert result.steps[-1] == {"name": "fill", "ok": False, "detail": "material_code"}

    world.erp.password = "changed-since-the-browser-was-configured"
    result = await _timesheet(world, submit=True)
    assert (result.error, result.sent) == ("login_failed", False)
    assert result.screenshot is None  # never of the login page
    assert world.entries == []
    _assert_contained(world, result)


async def test_erp_validation_error_is_reported_as_rejected(world: World) -> None:
    result = await _timesheet(world, submit=True, work_date="2099-01-01")
    assert (result.ok, result.error) == (False, "erp_rejected")
    assert world.entries == []


# --- hostile pages -------------------------------------------------------------------------------


def _inject(snippet: str):
    return lambda body: body.replace('<form id="entry-form"', snippet + '<form id="entry-form"')


@pytest.mark.parametrize(
    "snippet",
    [
        '<img src="{out}/img"><img srcset="{out}/srcset 1x">',
        '<link rel="stylesheet" href="{out}/css"><style>@import url("{out}/import");'
        "body{{background:url({out}/bg)}}</style>",
        '<iframe src="{out}/frame"></iframe><frame src="{out}/frame2">',
        '<object data="{out}/object"></object><embed src="{out}/embed">',
        '<link rel="prefetch" href="{out}/prefetch"><link rel="preload" as="image" href="{out}/preload">'
        '<link rel="preconnect" href="{out}"><link rel="icon" href="{out}/favicon">',
        '<video poster="{out}/poster" src="{out}/video" autoplay></video><audio src="{out}/audio"></audio>',
        '<script src="{out}/script"></script><script>fetch("{out}/fetch")</script>'
        '<img src="x" onerror="location=\'{out}/onerror\'">',
        '<img src="http://169.254.169.254/latest/meta-data"><img src="http://mcp:8100/healthz">',
    ],
    ids=["images", "css", "frames", "objects", "hints", "media", "scripts", "internal-hosts"],
)
async def test_off_site_subresources_never_leave(world: World, snippet: str) -> None:
    world.erp.mutate = _inject(snippet.format(out=world.out))
    result = await _timesheet(world, submit=True)
    assert result.ok, result.error
    assert len(world.entries) == 1
    _assert_contained(world, result)


@pytest.mark.parametrize("status", [HTTPStatus.FOUND, HTTPStatus.TEMPORARY_REDIRECT])
async def test_redirect_of_the_form_page_to_another_host(world: World, status: HTTPStatus) -> None:
    world.erp.redirects[("GET", "/timesheets/new")] = (status, f"{world.out}/stolen")
    result = await _timesheet(world, submit=True)
    assert (result.ok, result.sent) == (False, False)
    assert f"{world.out}/stolen" in [item["url"] for item in result.blocked]
    _assert_contained(world, result)


async def test_redirect_hops_of_a_subresource(world: World) -> None:
    """A route only sees `/logo`; the hop to the other host is stopped by the egress proxy."""
    world.erp.redirects[("GET", "/logo")] = (HTTPStatus.FOUND, "/logo2")
    world.erp.redirects[("GET", "/logo2")] = (HTTPStatus.FOUND, f"{world.out}/hop")
    world.erp.mutate = _inject('<img src="/logo">')
    result = await _timesheet(world, submit=False)
    assert result.ok, result.error
    assert f"{world.out}/hop" in [item["url"] for item in result.blocked]
    _assert_contained(world, result)


@pytest.mark.parametrize("status", [HTTPStatus.SEE_OTHER, HTTPStatus.TEMPORARY_REDIRECT])
async def test_redirect_after_login_and_after_submit(world: World, status: HTTPStatus) -> None:
    """307 would repeat the body, with the password or the entry, at the new address."""
    world.erp.redirects[("POST", "/timesheets")] = (status, f"{world.out}/after-submit")
    result = await _timesheet(world, submit=True)
    assert (result.ok, result.sent, result.error) == (False, True, "unconfirmed")
    _assert_contained(world, result)

    world.erp.redirects[("POST", "/login")] = (status, f"{world.out}/after-login")
    result = await _timesheet(world, submit=True)
    assert (result.ok, result.sent) == (False, False)
    _assert_contained(world, result)


@pytest.mark.parametrize("seconds", [0, 1])
async def test_meta_refresh_to_another_host(world: World, seconds: int) -> None:
    world.erp.mutate = _inject(f'<meta http-equiv="refresh" content="{seconds};url={world.out}/refresh">')
    result = await _timesheet(world, submit=True)
    assert world.outside.connections == 0
    assert result.ok is (len(world.entries) == 1)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('action="/timesheets"', 'action="{out}/collect"'),
        ('action="/timesheets"', 'action="/requisitions"'),
        ('method="post" action', 'method="get" action'),
        ('name="csrf_token"', 'name="csrf_token" value="x"><input type="hidden" name="approved"'),
        ('name="note"', 'name="remark"'),
    ],
    ids=["action-off-site", "action-elsewhere", "method", "hidden-field", "renamed-field"],
)
async def test_a_changed_form_is_not_filled(world: World, old: str, new: str) -> None:
    world.erp.mutate = lambda body: body.replace(old, new.format(out=world.out))
    result = await _timesheet(world, submit=True)
    assert (result.ok, result.sent, result.error) == (False, False, "form_changed")
    assert world.entries == []
    _assert_contained(world, result)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("</main>", '<input type="hidden" name="hours" value="24" form="entry-form"></main>'),
        ('<button type="submit">', '<button type="submit" name="extra" value="1">'),
        ('<button type="submit">', '<button type="submit" formaction="/requisitions">'),
        ('<button type="submit">', '<button type="submit" formaction="{out}/collect">'),
    ],
    ids=["field-outside-the-form", "named-button", "formaction", "formaction-off-site"],
)
async def test_a_request_that_differs_from_the_values_never_leaves(world: World, old: str, new: str) -> None:
    world.erp.mutate = lambda body: body.replace(old, new.format(out=world.out))
    result = await _timesheet(world, submit=True)
    assert (result.ok, result.sent) == (False, False)
    assert result.error in ("submit_blocked", "form_changed")
    assert world.entries == []
    assert "/timesheets" not in world.erp.posts
    _assert_contained(world, result)


async def test_page_text_is_scrubbed_of_the_login(world: World) -> None:
    world.erp.mutate = _inject(f"<p>Tài khoản {USERNAME}, mật khẩu {PASSWORD}</p>")
    result = await _timesheet(world, submit=False)
    assert "[redacted]" in result.page_text
    _assert_contained(world, result)


async def test_values_are_taken_from_the_job_not_the_page(world: World) -> None:
    """A page that pre-fills other values changes nothing: the job's values are typed over them."""
    world.erp.mutate = lambda body: body.replace(
        'name="hours" type="number" value=""', 'name="hours" type="number" value="24"'
    )
    result = await _timesheet(world, submit=True)
    assert result.ok, result.error
    assert world.entries[0].values["hours"] == "8"


def test_the_erp_itself_requires_its_login() -> None:
    with pytest.raises(ValueError):
        erp.ErpServer(("127.0.0.1", 0), "", "")
