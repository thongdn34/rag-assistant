"""The egress proxy on its own, spoken to like a browser does (no browser needed)."""

import asyncio

from conftest import World

from guard import BlockedLog, RequestGuard
from proxy import EgressProxy


async def _ask(proxy: EgressProxy, request: str) -> str:
    host, port = proxy.url.removeprefix("http://").split(":")
    reader, writer = await asyncio.open_connection(host, int(port))
    writer.write(request.encode())
    await writer.drain()
    answer = await asyncio.wait_for(reader.read(), 10)
    writer.close()
    return answer.decode("utf-8", "replace")


async def test_only_the_origin_gets_through(world: World) -> None:
    erp = world.config.origin.url
    blocked = BlockedLog()
    async with EgressProxy(RequestGuard(world.config.origin), blocked) as proxy:
        ok = await _ask(proxy, f"GET {erp}/login HTTP/1.1\r\nHost: evil.example\r\n\r\n")
        outside = await _ask(proxy, f"GET {world.out}/x?q=1 HTTP/1.1\r\n\r\n")
        tunnel = await _ask(proxy, f"CONNECT 127.0.0.1:{world.outside.server_address[1]} HTTP/1.1\r\n\r\n")
        post = await _ask(proxy, f"POST {erp}/timesheets HTTP/1.1\r\nContent-Length: 3\r\n\r\na=1")
        chunked = await _ask(proxy, f"POST {erp}/login HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n")
    assert ok.startswith("HTTP/1.0 200") and "Đăng nhập" in ok
    for answer in (outside, tunnel, post, chunked):
        assert answer.startswith("HTTP/1.1 403")
    assert world.outside.connections == 0
    assert world.erp.posts == []
    assert [item["reason"] for item in blocked.items] == [
        "off_origin",
        "off_origin",
        "post_not_allowed",
        "body",
    ]


async def test_a_second_request_on_the_connection_is_ignored(world: World) -> None:
    erp = world.config.origin.url
    async with EgressProxy(RequestGuard(world.config.origin), BlockedLog()) as proxy:
        answer = await _ask(proxy, f"GET {erp}/healthz HTTP/1.1\r\n\r\nGET {world.out}/ HTTP/1.1\r\n\r\n")
    assert answer.count("HTTP/1.") == 1
    assert world.outside.connections == 0
