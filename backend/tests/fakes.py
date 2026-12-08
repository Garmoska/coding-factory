"""Test doubles for MCP clients and providers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from code_factory.integrations.mcp.client import McpTool, McpToolResult


def tool(name: str, description: str, schema: dict[str, Any]) -> McpTool:
    return McpTool(name=name, description=description, input_schema=schema)


def result(
    tool_name: str,
    *,
    structured: Any = None,
    text: str = "",
    is_error: bool = False,
) -> McpToolResult:
    return McpToolResult(
        tool_name=tool_name,
        structured_content=structured,
        text=text,
        is_error=is_error,
    )


class FakeMcpClient:
    def __init__(
        self,
        tools: list[McpTool],
        responses: dict[str, McpToolResult] | None = None,
    ) -> None:
        self.tools = tools
        self.responses = responses or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tools(self) -> list[McpTool]:
        return self.tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> McpToolResult:
        self.calls.append((name, arguments))
        return self.responses.get(
            name,
            result(name, structured={}),
        )


class FakeMcpFactory:
    def __init__(self, client: FakeMcpClient) -> None:
        self.client = client
        self.requests: list[tuple[str, dict[str, str]]] = []

    @asynccontextmanager
    async def __call__(self, url: str, headers: dict[str, str]) -> AsyncIterator[FakeMcpClient]:
        self.requests.append((url, dict(headers)))
        yield self.client
