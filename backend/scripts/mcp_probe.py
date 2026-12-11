"""Call one MCP tool as a demo user, the way the agent does (manual check of the running mcp service).

Mints a service token for the user itself (needs the same `JWT_SECRET` and DB as the mcp process):

    cd backend && uv run --env-file ../.env python -m scripts.mcp_probe \\
        --user an.nguyen --tool docs.search --args '{"query": "tiêu chuẩn nghiệm thu bê tông móng"}'

`--approve` adds an approval claim for the tool bound to exactly these arguments (write tools are rejected
without it). Prints whether the
result is an error, the text content the model would read, and the structured content.
"""

import argparse
import asyncio
import json
import sys
import uuid
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select

from app.api.deps import load_user_context
from app.core.db import dispose_engine, get_sessionmaker
from app.core.security import args_sha256, create_service_token
from app.core.settings import get_settings
from app.mcp_servers import mcp_endpoint_path, mcp_tool_name
from app.models import User
from app.policy import TOOLS, UserContext


async def _context(username: str) -> UserContext:
    try:
        async with get_sessionmaker()() as session:
            found = await session.execute(select(User.id).where(User.username == username))
            user_id = found.scalar_one_or_none()
            if user_id is None:
                raise SystemExit(f"unknown user {username!r}")
            ctx = await load_user_context(session, user_id)
    finally:
        await dispose_engine()
    assert ctx is not None
    return ctx


async def probe(username: str, tool: str, args: dict[str, Any], base_url: str, approve: bool) -> int:
    if tool not in TOOLS:
        raise SystemExit(f"unknown tool {tool!r}; one of: {', '.join(TOOLS)}")
    ctx = await _context(username)
    approval: dict[str, Any] = (
        {"approved_tool": tool, "approval_id": uuid.uuid4(), "approved_args_sha256": args_sha256(args)}
        if approve
        else {}
    )
    token = create_service_token(ctx, uuid.uuid4(), **approval)
    server = TOOLS[tool].server
    url = base_url.rstrip("/") + mcp_endpoint_path(server)
    print(f"→ {url}  tool={mcp_tool_name(tool)}  user={username} ({ctx.role})  approved={approve}")
    async with (
        httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as http,
        streamable_http_client(url, http_client=http) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        result = await session.call_tool(mcp_tool_name(tool), args)
    print(f"isError: {result.isError}")
    print("--- text content ---")
    for block in result.content:
        print(block.text if block.type == "text" else f"<{block.type} block>")
    print("--- structured content ---")
    print(json.dumps(result.structuredContent, ensure_ascii=False, indent=2))
    return 1 if result.isError else 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--user", required=True, help="demo username, e.g. an.nguyen, lan.tran, minh.le")
    parser.add_argument("--tool", required=True, help="canonical tool name, e.g. docs.search")
    parser.add_argument("--args", default="{}", help="tool arguments as a JSON object")
    parser.add_argument("--url", default=None, help="mcp base URL (default: MCP_BASE_URL)")
    parser.add_argument("--approve", action="store_true", help="mint an approval claim for this tool")
    ns = parser.parse_args()
    args = json.loads(ns.args)
    if not isinstance(args, dict):
        raise SystemExit("--args must be a JSON object")
    base_url = ns.url or get_settings().mcp_base_url
    sys.exit(asyncio.run(probe(ns.user, ns.tool, args, base_url, ns.approve)))


if __name__ == "__main__":
    main()
