"""Local MCP STDIO transport tests (real subprocess + SDK client)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.shared.exceptions import MCPError

from code_factory.integrations.oauth.crypto import TokenCipher

BACKEND_ROOT = Path(__file__).resolve().parents[1]


async def test_stdio_fixture_server_discovers_and_calls_tool(tmp_path: Path) -> None:
    errlog = open(tmp_path / "stderr.log", "w", encoding="utf-8")
    progress: list[tuple[float | None, str | None]] = []

    async def on_progress(value: float, total: float | None, message: str | None) -> None:
        progress.append((value, message))

    try:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "tests.stdio_fixture_server"],
            cwd=BACKEND_ROOT,
        )
        async with stdio_client(params, errlog=errlog) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init = await session.initialize()
                assert init.server_info.name == "code-factory"
                tools = await session.list_tools()
                assert [tool.name for tool in tools.tools] == ["create_from_ticket"]
                assert set(tools.tools[0].input_schema["properties"]) == {
                    "ticket",
                    "repository",
                }

                result = await session.call_tool(
                    "create_from_ticket",
                    {"ticket": "ABC-1", "repository": "org/repo"},
                    progress_callback=on_progress,
                )
                assert result.is_error is False
                assert result.structured_content is not None
                assert result.structured_content["execution_id"] == "fixture-execution"
                assert result.structured_content["ticket"] == "ABC-1"
                assert "local-user" in result.structured_content["summary"]

                with pytest.raises(MCPError) as rejected:
                    await session.call_tool(
                        "create_from_ticket",
                        {
                            "ticket": "ABC-1",
                            "repository": "org/repo",
                            "token": "must-be-rejected",
                        },
                    )
                assert "token" in rejected.value.message
    finally:
        errlog.close()


async def test_real_stdio_entrypoint_starts_and_lists_tool(tmp_path: Path) -> None:
    storage = tmp_path / "storage"
    workspace = tmp_path / "workspaces"
    errlog = open(tmp_path / "stderr.log", "w", encoding="utf-8")
    env = {
        "CODE_FACTORY_APP_ENV": "test",
        "CODE_FACTORY_STORAGE_ROOT": str(storage),
        "CODE_FACTORY_WORKSPACE_ROOT": str(workspace),
        "CODE_FACTORY_SECRET_KEY": "stdio-test-secret",
        "CODE_FACTORY_TOKEN_ENCRYPTION_KEY": TokenCipher.generate_key(),
        "CODE_FACTORY_LLM_CAPABILITY_CHECK_ENABLED": "false",
    }
    try:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "code_factory.mcp_server.stdio"],
            cwd=tmp_path,
            env=env,
        )
        async with stdio_client(params, errlog=errlog) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init = await session.initialize()
                assert init.server_info.name == "code-factory"
                tools = await session.list_tools()
                assert [tool.name for tool in tools.tools] == ["create_from_ticket"]
    finally:
        errlog.close()

    stderr_text = (tmp_path / "stderr.log").read_text(encoding="utf-8", errors="replace")
    assert "stdio-test-secret" not in stderr_text
    assert (storage / "meta" / "storage_schema.json").exists()
