"""Test helper: call MCP tools on the in-process mcp app through the real streamable-HTTP client."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, Tool
from starlette.applications import Starlette

BASE_URL = "http://localhost:8100"


@asynccontextmanager
async def running(app: Starlette) -> AsyncIterator[Starlette]:
    """Run the app's lifespan (MCP session managers) in its own task.

    The session managers' anyio task groups must be entered and exited in the same task; pytest-asyncio
    may run an async fixture's setup and teardown in different tasks, so the lifespan lives in a helper
    task that waits for the stop signal.
    """
    started, stop = asyncio.Event(), asyncio.Event()

    async def _serve() -> None:
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(_serve())
    waiter = asyncio.create_task(started.wait())
    await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    if task.done():
        waiter.cancel()
        task.result()  # re-raise a startup failure
    try:
        yield app
    finally:
        stop.set()
        await task


def _client(app: Starlette, token: str | None) -> httpx.AsyncClient:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL, headers=headers)


async def call_tool(
    app: Starlette, token: str | None, server: str, tool: str, args: dict[str, Any] | None = None
) -> CallToolResult:
    async with (
        _client(app, token) as http,
        streamable_http_client(f"{BASE_URL}/{server}/mcp", http_client=http) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        return await session.call_tool(tool, args or {})


async def list_tools(app: Starlette, server: str) -> list[Tool]:
    async with (
        _client(app, None) as http,
        streamable_http_client(f"{BASE_URL}/{server}/mcp", http_client=http) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        return (await session.list_tools()).tools


def text_of(result: CallToolResult) -> str:
    return "\n".join(block.text for block in result.content if block.type == "text")
