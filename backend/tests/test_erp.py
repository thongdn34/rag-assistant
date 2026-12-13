"""ERP entry values, the grant for the browser service and its client (no database, no browser)."""

import json
import uuid
from datetime import date
from typing import Any

import httpx
import jwt
import pytest

from app.core.errors import InvalidInput
from app.core.settings import get_settings
from app.erp.client import TIMEOUT_S, BrowserError, HttpBrowserClient, create_grant, default_browser
from app.erp.entries import FIELDS, entry_sha256, form_fields

TODAY = date(2026, 12, 13)
KEY = "k" * 40
TIMESHEET = {
    "employee_code": "NV001",
    "project_code": "MHC-A",
    "work_date": "2026-12-11",
    "hours": 8.0,
    "task": "Giám sát đổ bê tông móng",
}
REQUISITION = {
    "employee_code": "NV001",
    "project_code": "MHC-A",
    "material_code": "XM-PCB40",
    "quantity": 50,
    "needed_by": "2026-12-20",
}


def test_fields_are_the_exact_strings_the_form_gets() -> None:
    fields = form_fields("timesheet", TIMESHEET, TODAY)
    assert tuple(fields) == FIELDS["timesheet"]
    assert fields["hours"] == "8" and fields["note"] == ""
    assert form_fields("timesheet", TIMESHEET | {"hours": 7.5}, TODAY)["hours"] == "7.5"
    assert tuple(form_fields("requisition", REQUISITION, TODAY)) == FIELDS["requisition"]
    for quantity, text in ((2.25, "2.25"), (2.5, "2.5"), (100000, "100000"), (0.01, "0.01")):
        assert form_fields("requisition", REQUISITION | {"quantity": quantity}, TODAY)["quantity"] == text


@pytest.mark.parametrize(
    ("kind", "change"),
    [
        ("timesheet", {"work_date": "2026-12-14"}),
        ("timesheet", {"work_date": "11/12/2026"}),
        ("timesheet", {"work_date": "2026-02-30"}),
        ("timesheet", {"hours": 0}),
        ("timesheet", {"hours": 12.5}),
        ("timesheet", {"hours": 7.3}),
        ("timesheet", {"task": ""}),
        ("timesheet", {"task": "Đổ bê tông "}),
        ("timesheet", {"task": "a\nb"}),
        ("timesheet", {"note": "x" * 201}),
        ("timesheet", {"project_code": "MHC-A'; --"}),
        ("requisition", {"quantity": 1.001}),
        ("requisition", {"quantity": -1}),
        ("requisition", {"material_code": "xi măng"}),
    ],
)
def test_values_that_would_be_changed_or_refused(kind: Any, change: dict[str, Any]) -> None:
    base = TIMESHEET if kind == "timesheet" else REQUISITION
    with pytest.raises(InvalidInput):
        form_fields(kind, base | change, TODAY)


def test_digest_matches_the_browser_service() -> None:
    """The same vector is asserted in `browser/tests/test_grant.py`."""
    fields = form_fields("timesheet", TIMESHEET, TODAY)
    assert (
        entry_sha256("timesheet", fields)
        == "4e26db97741e3fbc0d448844a0cd4c93a2163fa9e8c4ab927a7cb02a13aa3afe"
    )


def test_grant_is_bound_to_action_values_and_approval() -> None:
    fields = form_fields("timesheet", TIMESHEET, TODAY)
    run_id, approval_id = uuid.uuid4(), uuid.uuid4()
    token = create_grant(KEY, "submit", "timesheet", fields, run_id=run_id, approval_id=approval_id)
    claims = jwt.decode(token, KEY, algorithms=["HS256"], audience="mhc-browser", issuer="mhc-mcp")
    assert claims["action"] == "submit"
    assert claims["approval_id"] == str(approval_id)
    assert claims["values_sha256"] == entry_sha256("timesheet", fields)
    assert claims["exp"] - claims["iat"] == 60
    with pytest.raises(ValueError):
        create_grant(KEY, "submit", "timesheet", fields, run_id=run_id)


def test_the_browser_service_counts_on_this_timeout() -> None:
    """`browser/tests/test_grant.py` keeps the slot wait plus the longest run below it."""
    assert TIMEOUT_S == 60


def _client(handler: Any) -> HttpBrowserClient:
    return HttpBrowserClient("http://browser:8500", KEY, transport=httpx.MockTransport(handler))


async def test_client_sends_the_values_with_a_matching_grant() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        seen["token"] = request.headers["authorization"].removeprefix("Bearer ")
        return httpx.Response(200, json={"ok": True})

    fields = form_fields("timesheet", TIMESHEET, TODAY)
    result = await _client(handler).run("draft", "timesheet", fields, run_id=uuid.uuid4())
    assert result.ok and not result.sent
    assert seen["body"] == {"action": "draft", "kind": "timesheet", "fields": fields}
    claims = jwt.decode(seen["token"], KEY, algorithms=["HS256"], audience="mhc-browser")
    assert claims["values_sha256"] == entry_sha256("timesheet", fields)
    assert "approval_id" not in claims


@pytest.mark.parametrize(
    ("outcome", "maybe_sent"),
    [
        (httpx.ConnectError("x"), False),
        (httpx.ReadTimeout("x"), True),
        (httpx.RemoteProtocolError("x"), True),
        (httpx.Response(401), False),
        (httpx.Response(422), False),
        (httpx.Response(429), False),
        (httpx.Response(500), True),
        (httpx.Response(200, content=b"<html>"), True),
    ],
)
async def test_client_says_whether_something_may_have_been_sent(outcome: Any, maybe_sent: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    with pytest.raises(BrowserError) as error:
        await _client(handler).run("draft", "timesheet", {}, run_id=uuid.uuid4())
    assert error.value.maybe_sent is maybe_sent


def test_no_key_means_no_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROWSER_SERVICE_KEY", "")
    get_settings.cache_clear()
    assert default_browser() is None
    monkeypatch.setenv("BROWSER_SERVICE_KEY", KEY)
    get_settings.cache_clear()
    assert isinstance(default_browser(), HttpBrowserClient)
    get_settings.cache_clear()
