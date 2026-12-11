"""The agent's view of the MCP tools: LLM-facing names, the cached catalog, and per-call MCP requests.

LLM tool names must match `^[a-zA-Z0-9_-]{1,64}$`, so the canonical policy name `docs.search` is exposed
as `docs__search` (server + `__` + tool). The catalog (descriptions and input schemas) comes from each
MCP server's `list_tools` and is cached for the process lifetime.

Every call opens a short streamable-HTTP MCP session carrying its own `Authorization: Bearer <service
token>` header, so each call can use a freshly minted token (approved writes get a token bound to that
call's approval and arguments). The HTTP transport is injectable: tests pass an `httpx.ASGITransport`
around the in-process mcp app.
"""

import asyncio
import re
from dataclasses import dataclass
from typing import Any, cast

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult

from app.core.logging import get_logger
from app.mcp_servers.common import SERVER_NAMES, mcp_endpoint_path
from app.policy import TOOLS

log = get_logger(__name__)

LLM_NAME_SEPARATOR = "__"
_LLM_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
MCP_TIMEOUT_SECONDS = 90.0


def llm_tool_name(canonical: str) -> str:
    """`docs.search` → `docs__search`."""
    server, _, tool = canonical.partition(".")
    name = f"{server}{LLM_NAME_SEPARATOR}{tool}"
    if not tool or not _LLM_NAME_RE.match(name):
        raise ValueError(f"cannot map tool name {canonical!r}")
    return name


def canonical_from_llm(name: str) -> str | None:
    """`docs__search` → `docs.search`; None for anything that is not a registered tool."""
    server, sep, tool = name.partition(LLM_NAME_SEPARATOR)
    if not sep or not tool:
        return None
    canonical = f"{server}.{tool}"
    return canonical if canonical in TOOLS else None


@dataclass(frozen=True, slots=True)
class ToolInfo:
    canonical: str
    description: str
    input_schema: dict[str, Any]

    @property
    def llm_name(self) -> str:
        return llm_tool_name(self.canonical)

    def definition(self) -> dict[str, Any]:
        """Anthropic-format tool definition bound to the chat model."""
        return {"name": self.llm_name, "description": self.description, "input_schema": self.input_schema}


@dataclass(frozen=True, slots=True)
class McpResult:
    ok: bool
    text: str
    """What the model reads (`content` text blocks joined)."""
    data: dict[str, Any]
    """`structuredContent` (`{"error": {...}}` on errors)."""
    error_code: str | None = None


class McpUnavailable(Exception):
    """The MCP service could not be reached or broke the protocol."""


def _text_of(result: CallToolResult) -> str:
    return "\n".join(block.text for block in result.content if block.type == "text")


class McpToolClient:
    def __init__(
        self,
        base_url: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = MCP_TIMEOUT_SECONDS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._transport = transport
        self._timeout = timeout
        self._catalog: list[ToolInfo] | None = None
        self._lock = asyncio.Lock()

    def _http(self, token: str | None) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return httpx.AsyncClient(
            base_url=self._base_url, headers=headers, timeout=self._timeout, transport=self._transport
        )

    def _url(self, server: str) -> str:
        return self._base_url + mcp_endpoint_path(server)

    async def catalog(self) -> list[ToolInfo]:
        """Every registered tool with its MCP description and input schema, in `TOOLS` order (cached)."""
        if self._catalog is not None:
            return self._catalog
        async with self._lock:
            if self._catalog is None:
                found: dict[str, ToolInfo] = {}
                for server in SERVER_NAMES:
                    try:
                        async with (
                            self._http(None) as http,
                            streamable_http_client(self._url(server), http_client=http) as (read, write, _),
                            ClientSession(read, write) as session,
                        ):
                            await session.initialize()
                            listed = await session.list_tools()
                    except Exception as exc:
                        raise McpUnavailable(f"cannot list tools of {server}: {type(exc).__name__}") from exc
                    for tool in listed.tools:
                        canonical = f"{server}.{tool.name}"
                        if canonical in TOOLS:
                            found[canonical] = ToolInfo(
                                canonical=canonical,
                                description=tool.description or TOOLS[canonical].label_vi,
                                input_schema=dict(tool.inputSchema),
                            )
                self._catalog = [found[name] for name in TOOLS if name in found]
                log.info("mcp_catalog_loaded", tools=len(self._catalog))
        return self._catalog

    async def call(self, canonical: str, args: dict[str, Any], token: str) -> McpResult:
        """Call `canonical` (e.g. `project.create_rfi`) with `args`, authenticated by `token`."""
        spec = TOOLS[canonical]
        tool = canonical.partition(".")[2]
        try:
            async with (
                self._http(token) as http,
                streamable_http_client(self._url(spec.server), http_client=http) as (read, write, _),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                result = await session.call_tool(tool, args)
        except Exception as exc:
            raise McpUnavailable(f"call {canonical} failed: {type(exc).__name__}") from exc
        data: dict[str, Any] = dict(result.structuredContent or {})
        if result.isError:
            error: Any = data.get("error")
            code = str(cast(dict[str, Any], error).get("code")) if isinstance(error, dict) else "internal"
            return McpResult(ok=False, text=_text_of(result), data=data, error_code=code)
        return McpResult(ok=True, text=_text_of(result), data=data)
