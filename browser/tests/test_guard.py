import pytest

from guard import BlockedLog, RequestGuard, parse_origin, safe_url

ORIGIN = parse_origin("http://erp:8400")


@pytest.mark.parametrize(
    "url",
    ["http://erp:8400/", "http://erp:8400/timesheets/new?x=1", "HTTP://ERP:8400/a"],
)
def test_the_one_origin_is_allowed(url: str) -> None:
    assert RequestGuard(ORIGIN).check("GET", url) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://erp:8400/",
        "http://erp/",
        "http://erp:8401/",
        "http://erp.:8400/",
        "http://erp:8400.example.net/",
        "http://erp.example.net:8400/",
        "http://evil@erp:8400/",
        "http://erp:8400@evil.example/",
        "http://evil.example\\@erp:8400/",
        "http://127.0.0.1:8400/",
        "http://169.254.169.254/latest/meta-data",
        "http://mcp:8100/erp/mcp",
        "ws://erp:8400/",
        "file:///etc/passwd",
        "ftp://erp:8400/",
        "data:text/html,x",
        "//erp:8400/",
        "http://erp:99999/",
        "",
    ],
)
def test_everything_else_is_refused(url: str) -> None:
    assert RequestGuard(ORIGIN).check("GET", url) == "off_origin"


def test_post_only_as_announced_and_once() -> None:
    guard = RequestGuard(ORIGIN)
    url = "http://erp:8400/timesheets"
    assert guard.check("POST", url, b"hours=8") == "post_not_allowed"
    guard.allow_post("/timesheets", {"hours": "8", "note": "", "task": "Đổ bê tông & nghiệm thu"})
    body = "task=%C4%90%E1%BB%95+b%C3%AA+t%C3%B4ng+%26+nghi%E1%BB%87m+thu&hours=8&note="
    for wrong in (
        "hours=24&note=&task=x",
        body.replace("hours=8", "hours=8&hours=24"),
        body + "&approved=1",
        body.replace("&note=", ""),
        "",
        "%ff=1",
    ):
        assert guard.check("POST", url, wrong.encode()) == "post_body", wrong
    assert guard.check("POST", url + "?hours=24", body.encode()) == "post_not_allowed"
    assert guard.check("PUT", url, body.encode()) == "method"
    assert not guard.sent
    assert guard.check("POST", url, body.encode()) is None
    assert guard.sent == {"/timesheets"}
    assert guard.check("POST", url, body.encode()) == "post_not_allowed"


@pytest.mark.parametrize("value", ["https://erp", "http://erp:8400/app", "erp:8400", "http://u@erp:8400"])
def test_the_configured_origin_must_be_a_plain_http_origin(value: str) -> None:
    with pytest.raises(ValueError):
        parse_origin(value)


def test_the_record_drops_queries_and_credentials() -> None:
    assert (
        safe_url("http://collector.example.net:80/upload?salary=1#x") == "http://collector.example.net/upload"
    )
    assert safe_url("data:text/html,secret") == "data: (không đọc được địa chỉ)"
    log = BlockedLog()
    for _ in range(3):
        log.add("GET", "http://x.example/?a=1", "off_origin")
    assert log.items == [{"method": "GET", "url": "http://x.example/", "reason": "off_origin"}]
