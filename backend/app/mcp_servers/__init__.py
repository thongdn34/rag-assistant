"""FastMCP tool servers `docs`, `hr`, `project`, `extract`, `erp` (SPEC §4), mounted by `app.mcp_main`.

Endpoints (streamable HTTP, stateless, JSON responses): `<MCP_BASE_URL>/<server>/mcp`, e.g.
`http://mcp:8100/docs/mcp`. A tool's MCP name is the part after the dot of its canonical policy name
(`project.create_rfi` → tool `create_rfi` on server `project`).
"""

from mcp.server.fastmcp import FastMCP
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.erp.client import BrowserClient, default_browser
from app.mcp_servers.common import (
    SERVER_NAMES,
    ToolRunner,
    canonical_tool_name,
    mcp_endpoint_path,
    mcp_tool_name,
)
from app.mcp_servers.docs import build_docs_server
from app.mcp_servers.erp import build_erp_server
from app.mcp_servers.extract import build_extract_server
from app.mcp_servers.hr import build_hr_server
from app.mcp_servers.project import build_project_server


def create_servers(
    session_factory: async_sessionmaker[AsyncSession], browser: BrowserClient | None = None
) -> dict[str, FastMCP]:
    """Fresh server instances (a session manager can run only once, so each app gets its own)."""
    runner = ToolRunner(session_factory)
    return {
        "docs": build_docs_server(runner),
        "hr": build_hr_server(runner),
        "project": build_project_server(runner),
        "extract": build_extract_server(runner),
        "erp": build_erp_server(runner, browser or default_browser()),
    }


__all__ = [
    "SERVER_NAMES",
    "ToolRunner",
    "canonical_tool_name",
    "create_servers",
    "mcp_endpoint_path",
    "mcp_tool_name",
]
