"""MCP protocol-level tests: discovery, schema, strict arguments, tool routing."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError

from code_factory import __version__
from code_factory.build_info import build_version
from code_factory.identity.base import UserIdentity
from code_factory.mcp_server.models import McpExecutionResult
from code_factory.mcp_server.server import StrictToolArgumentsMiddleware, build_mcp_server


class StubService:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def create_from_ticket(
        self,
        *,
        principal: UserIdentity,
        ticket: object,
        repository: object,
        progress=None,
        timeout_seconds=None,
        connector=None,
    ) -> McpExecutionResult:
        self.calls.append(
            {
                "principal": principal,
                "ticket": ticket,
                "repository": repository,
                "connector": connector,
            }
        )
        if progress is not None:
            await progress(100, "done")
        return McpExecutionResult(
            ok=True,
            execution_id="exec-1",
            ticket=str(ticket),
            repository=str(repository),
            status="Running",
            summary="Started.",
        )


def make_server(service: StubService | None = None):
    service = service or StubService()
    server = build_mcp_server(
        service=service,  # type: ignore[arg-type]
        resolve_principal=lambda _ctx: UserIdentity(user_key="alice", provider="local"),
    )
    return server, service


def test_build_version_identifies_the_running_code() -> None:
    build = build_version()
    assert build.startswith(__version__)
    assert build == build_version()


def test_git_output_decodes_utf8_even_when_locale_is_cp1252(monkeypatch) -> None:
    from code_factory import build_info

    class Completed:
        returncode = 0
        stdout = b"diff --git \x81\xd1\x82 utf8"

    monkeypatch.setattr(build_info.subprocess, "run", lambda *args, **kwargs: Completed())
    decoded = build_info._git_output(["diff"])
    assert decoded is not None
    assert decoded.startswith("diff --git")


async def test_tool_discovery_exposes_exactly_one_tool_with_two_inputs() -> None:
    server, _ = make_server()
    tools = await server.list_tools()

    assert [tool.name for tool in tools] == ["create_from_ticket"]
    assert f"Build {build_version()}." in (tools[0].description or "")
    schema = tools[0].input_schema
    assert set(schema["properties"]) == {"ticket", "repository"}
    assert set(schema["required"]) == {"ticket", "repository"}
    assert schema["properties"]["ticket"]["type"] == "string"
    assert schema["properties"]["repository"]["type"] == "string"
    assert "ctx" not in schema["properties"]


async def test_tool_invocation_returns_structured_result_and_resolves_identity() -> None:
    server, service = make_server()

    raw = await server.call_tool(
        "create_from_ticket",
        {"ticket": "ABC-1", "repository": "org/repo"},
    )

    assert raw.is_error is False
    assert raw.structured_content is not None
    assert raw.structured_content["execution_id"] == "exec-1"
    assert raw.structured_content["ticket"] == "ABC-1"
    assert raw.structured_content["repository"] == "org/repo"
    assert service.calls[0]["principal"] == UserIdentity(user_key="alice", provider="local")


async def test_tool_passes_browser_connector_when_configured() -> None:
    connector = object()
    stub = StubService()
    server = build_mcp_server(
        service=stub,  # type: ignore[arg-type]
        resolve_principal=lambda _ctx: UserIdentity(user_key="alice", provider="local"),
        browser_connector=connector,  # type: ignore[arg-type]
    )

    await server.call_tool("create_from_ticket", {"ticket": "ABC-1", "repository": "org/repo"})
    assert stub.calls[0]["connector"] is connector

    server_without, service = make_server()
    await server_without.call_tool(
        "create_from_ticket", {"ticket": "ABC-1", "repository": "org/repo"}
    )
    assert service.calls[0]["connector"] is None


async def test_missing_required_input_is_rejected() -> None:
    server, service = make_server()

    with pytest.raises(ToolError):
        await server.call_tool("create_from_ticket", {"ticket": "ABC-1"})
    assert service.calls == []


async def test_unknown_tool_is_rejected() -> None:
    server, _ = make_server()

    with pytest.raises(ToolError):
        await server.call_tool("run_shell", {"command": "whoami"})


async def test_strict_arguments_middleware_rejects_extra_fields() -> None:
    middleware = StrictToolArgumentsMiddleware()
    called = False

    async def call_next(ctx):
        nonlocal called
        called = True
        return "ok"

    ctx = SimpleNamespace(
        method="tools/call",
        params={
            "name": "create_from_ticket",
            "arguments": {
                "ticket": "ABC-1",
                "repository": "org/repo",
                "github_token": "secret",
            },
        },
    )
    with pytest.raises(MCPError) as caught:
        await middleware(ctx, call_next)
    assert caught.value.code == -32602
    assert "github_token" in caught.value.message
    assert called is False


async def test_strict_arguments_middleware_allows_exact_inputs() -> None:
    middleware = StrictToolArgumentsMiddleware()

    async def call_next(ctx):
        return "ok"

    ctx = SimpleNamespace(
        method="tools/call",
        params={
            "name": "create_from_ticket",
            "arguments": {"ticket": "ABC-1", "repository": "org/repo"},
        },
    )
    assert await middleware(ctx, call_next) == "ok"


async def test_invalid_ticket_type_fails_protocol_validation() -> None:
    server, service = make_server()

    with pytest.raises(ToolError):
        await server.call_tool(
            "create_from_ticket",
            {"ticket": 123, "repository": "org/repo"},
        )
    assert service.calls == []
