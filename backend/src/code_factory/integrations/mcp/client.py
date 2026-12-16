"""Thin MCP client contract and the official-SDK implementation.

Adapters depend on the ``McpClient`` protocol so tests can supply a fake
without opening a network connection or importing the SDK transport.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from ..errors import UpstreamError


@dataclass(frozen=True)
class McpTool:
    """A tool advertised by an MCP server."""

    name: str
    description: str | None
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class McpToolResult:
    """A normalized ``tools/call`` result."""

    tool_name: str
    structured_content: Any
    text: str
    is_error: bool


class McpClient(Protocol):
    """One initialized MCP session."""

    async def list_tools(self) -> list[McpTool]:
        """Return the tools advertised by the server."""

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> McpToolResult:
        """Invoke a tool and return its normalized result."""


class McpClientFactory(Protocol):
    """Open initialized MCP sessions for a URL and headers."""

    def __call__(self, url: str, headers: dict[str, str]) -> Any:  # AsyncContextManager[McpClient]
        ...


class SdkMcpClient:
    """Wrap an official MCP ``ClientSession``."""

    def __init__(self, session: Any) -> None:
        self._session = session

    async def list_tools(self) -> list[McpTool]:
        result = await self._session.list_tools()
        tools: list[McpTool] = []
        for tool in result.tools:
            schema = tool.input_schema or {}
            tools.append(
                McpTool(
                    name=tool.name,
                    description=tool.description,
                    input_schema=dict(schema) if isinstance(schema, dict) else {},
                )
            )
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> McpToolResult:
        result = await self._session.call_tool(name, arguments)
        if not hasattr(result, "content"):
            raise UpstreamError("The MCP server returned an unsupported tool result.")
        text_parts: list[str] = []
        for item in result.content or []:
            text = getattr(item, "text", None)
            if isinstance(text, str) and text:
                text_parts.append(text)
        return McpToolResult(
            tool_name=name,
            structured_content=getattr(result, "structured_content", None),
            text="\n".join(text_parts),
            is_error=bool(getattr(result, "is_error", False)),
        )


@asynccontextmanager
async def sdk_mcp_client_factory(url: str, headers: dict[str, str]) -> AsyncIterator[McpClient]:
    """Open an MCP Streamable HTTP session using the official Python SDK."""
    from mcp import ClientSession
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

    async with create_mcp_http_client(headers=headers) as http_client:
        async with streamable_http_client(url, http_client=http_client) as (
            read_stream,
            write_stream,
        ):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                yield SdkMcpClient(session)
