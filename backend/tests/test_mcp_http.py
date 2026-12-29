"""Remote MCP Streamable HTTP transport tests (real local HTTP server)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

from code_factory.core.config import Settings
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.main import create_app
from tests.fakes import (
    FakeCredentialProvider,
    FakeGitRunner,
    FakeJiraIssueDetails,
    FakeJiraIssueStatus,
    FakePlannerService,
    FakeReadiness,
)
from tests.http_server import RunningServer


def build_local_app(tmp_path: Path):
    settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="test-secret-value",
        token_encryption_key=TokenCipher.generate_key(),
    )
    app = create_app(
        settings,
        git_runner=FakeGitRunner(),
        git_credentials=FakeCredentialProvider(),
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        jira_issue_status=FakeJiraIssueStatus(),
        jira_issue_details=FakeJiraIssueDetails(),
    )
    app.state.llm_readiness = FakeReadiness()
    return app


async def test_streamable_http_lists_and_calls_tool(tmp_path: Path) -> None:
    app = build_local_app(tmp_path)
    progress: list[str] = []

    async def on_progress(_value: float, _total: float | None, message: str | None) -> None:
        if message:
            progress.append(message)

    with RunningServer(app) as server:
        url = f"{server.base_url}/mcp"
        async with streamable_http_client(url) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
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
                assert result.is_error is False, result.content
                assert result.structured_content is not None
                body = result.structured_content
                assert body["ok"] is True
                assert body["ticket"] == "ABC-1"
                assert body["repository"] == "org/repo"
                assert body["status"] == "Running"
                assert body["execution_id"]
                assert body["branch"]["name"].startswith("feature/ABC-1")
                assert "github_token" not in str(result.content)

                # Extra inputs (including credentials) are rejected.
                with pytest.raises(MCPError) as rejected:
                    await session.call_tool(
                        "create_from_ticket",
                        {
                            "ticket": "ABC-2",
                            "repository": "org/repo",
                            "jira_token": "secret-token",
                        },
                    )
                assert "jira_token" in rejected.value.message

                # Clean up the still-Running execution so the Worker is idle.
                app.state.executions.cancel("local-user", body["execution_id"])

    assert progress, "expected progress notifications over Streamable HTTP"


async def test_streamable_http_reports_invalid_business_input_structurally(
    tmp_path: Path,
) -> None:
    app = build_local_app(tmp_path)
    with RunningServer(app) as server:
        async with streamable_http_client(f"{server.base_url}/mcp") as (
            read_stream,
            write_stream,
        ):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.call_tool(
                    "create_from_ticket",
                    {"ticket": "../bad", "repository": "org/repo"},
                )
                assert result.is_error is False
                assert result.structured_content is not None
                assert result.structured_content["ok"] is False
                assert result.structured_content["status"] == "Rejected"
                assert result.structured_content["error"]["code"] == "invalid_ticket"


def test_protocol_result_is_safe_for_tooling() -> None:
    # Sanity check that model dump round-trips plain JSON types.
    from code_factory.mcp_server.models import McpExecutionResult

    model = McpExecutionResult(
        ok=True,
        execution_id="e1",
        ticket="ABC-1",
        repository="org/repo",
        status="Running",
        summary="ok",
    )
    dumped = model.model_dump(mode="json")
    assert datetime.fromisoformat("2026-01-01T00:00:00+00:00").tzinfo == UTC
    assert dumped["ok"] is True
    assert SimpleNamespace(**dumped).ticket == "ABC-1"
