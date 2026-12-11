"""MCP server wiring without a database: tool catalog, names, descriptions, transport security."""

import httpx
import pytest

from app.mcp_main import create_app
from app.mcp_servers import SERVER_NAMES, canonical_tool_name, mcp_endpoint_path, mcp_tool_name
from app.policy import TOOLS
from tests.mcp_client import BASE_URL, list_tools


def test_name_mapping() -> None:
    assert mcp_tool_name("project.create_rfi") == "create_rfi"
    assert canonical_tool_name("docs", "search") == "docs.search"
    assert mcp_endpoint_path("hr") == "/hr/mcp"
    with pytest.raises(ValueError):
        mcp_tool_name("unknown.tool")


async def test_every_policy_tool_is_served_with_llm_descriptions() -> None:
    app = create_app()
    served: dict[str, str] = {}
    async with app.router.lifespan_context(app):
        for server in SERVER_NAMES:
            for tool in await list_tools(app, server):
                served[canonical_tool_name(server, tool.name)] = tool.description or ""
                assert tool.outputSchema is None
                assert "ctx" not in tool.inputSchema.get("properties", {})
    assert set(served) == set(TOOLS)
    for name, description in served.items():
        assert len(description) > 80, name
        assert ("Requires user approval" in description) == TOOLS[name].requires_approval, name


async def test_transport_security_allows_compose_host_and_rejects_others() -> None:
    app = create_app()
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://mcp:8100") as client:
            ok = await client.post("/docs/mcp", json=body, headers=headers)
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
            local = await client.post("/docs/mcp", json=body, headers=headers)
        async with httpx.AsyncClient(transport=transport, base_url="http://evil.example") as client:
            bad = await client.post("/docs/mcp", json=body, headers=headers)
    assert ok.status_code == 200
    assert local.status_code == 200
    assert bad.status_code == 421
