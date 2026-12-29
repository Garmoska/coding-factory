"""Phase 4 end-to-end: two users, remote OAuth, per-user providers, STDIO."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from code_factory.core.config import Settings
from code_factory.execution.service import ExecutionServiceError
from code_factory.integrations.errors import IntegrationNotConnected
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.integrations.oauth.tokens import OAuthTokens
from code_factory.main import create_app
from tests.fakes import (
    FakeAgentWorkflow,
    FakeGitRunner,
    FakeJiraIssueDetails,
    FakeJiraIssueStatus,
    FakePlannerService,
    FakeReadiness,
)
from tests.http_server import RunningServer, free_port
from tests.test_mcp_oauth import _authorize_browser, _exchange_code, _register

BACKEND_ROOT = Path(__file__).resolve().parents[1]


class StoreCredentialProvider:
    """Resolve the GitHub token from each user's encrypted token store."""

    def __init__(self, tokens) -> None:
        self.tokens = tokens
        self.calls: list[tuple[str, str, str]] = []

    async def access_token_for_repository(
        self, user_key: str, *, owner: str, repository: str
    ) -> str:
        self.calls.append((user_key, owner, repository))
        stored = self.tokens.get("github", user_key)
        if stored is None:
            raise IntegrationNotConnected("Not connected.")
        return stored.access_token


def build_two_user_app(tmp_path: Path, port: int):
    settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="e2e-secret-value",
        token_encryption_key=TokenCipher.generate_key(),
        mcp_public_base_url=f"http://127.0.0.1:{port}",
        mcp_auth_enabled=True,
        local_accounts_enabled=True,
        local_login_one_click_enabled=False,
    )
    git_runner = FakeGitRunner()
    jira_status = FakeJiraIssueStatus()
    jira_details = FakeJiraIssueDetails()
    app = create_app(
        settings,
        git_runner=git_runner,
        git_credentials=None,
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        agent_workflow=FakeAgentWorkflow(),  # type: ignore[arg-type]
        jira_issue_status=jira_status,
        jira_issue_details=jira_details,
    )
    # Replace credentials with a store-backed per-user provider after creation.
    provider = StoreCredentialProvider(app.state.tokens)
    app.state.git_credentials = provider
    app.state.launch_service._git_credentials = provider  # noqa: SLF001
    app.state.launch_service._repository_access_check_enabled = False  # noqa: SLF001
    app.state.llm_readiness = FakeReadiness()

    users = app.state.users
    users.create_local_user("alice", "alice-password-123", display_name="Alice")
    users.create_local_user("bob", "bob-password-123", display_name="Bob")
    # Distinct, encrypted per-user provider connections.
    app.state.tokens.set(
        "github", "alice", OAuthTokens(access_token="gh-token-alice", expires_at=None)
    )
    app.state.tokens.set("github", "bob", OAuthTokens(access_token="gh-token-bob", expires_at=None))
    app.state.tokens.set(
        "atlassian",
        "alice",
        OAuthTokens(access_token="jira-token-alice", expires_at=None),
    )
    app.state.tokens.set(
        "atlassian",
        "bob",
        OAuthTokens(access_token="jira-token-bob", expires_at=None),
    )
    users.update_integration(
        "alice",
        "atlassian",
        {
            "selected_site": {
                "cloud_id": "cloud-alice",
                "url": "https://alice.atlassian.net",
                "name": "Alice Site",
            },
            "account": "Alice Site",
            "last_connected_at": "2026-01-01T00:00:00+00:00",
        },
    )
    users.update_integration(
        "alice",
        "github",
        {
            "mode": "github_app",
            "account": "alice-gh",
            "account_name": "Alice GitHub",
            "last_connected_at": "2026-01-01T00:00:00+00:00",
        },
    )
    users.update_integration(
        "bob",
        "atlassian",
        {
            "selected_site": {
                "cloud_id": "cloud-bob",
                "url": "https://bob.atlassian.net",
                "name": "Bob Site",
            },
            "account": "Bob Site",
            "last_connected_at": "2026-01-01T00:00:00+00:00",
        },
    )
    users.update_integration(
        "bob",
        "github",
        {
            "mode": "github_app",
            "account": "bob-gh",
            "account_name": "Bob GitHub",
            "last_connected_at": "2026-01-01T00:00:00+00:00",
        },
    )
    return app, git_runner, jira_status, jira_details, provider


async def _mcp_call(base_url: str, access_token: str, ticket: str) -> dict:
    http_client = create_mcp_http_client(headers={"Authorization": f"Bearer {access_token}"})
    async with http_client:
        async with streamable_http_client(f"{base_url}/mcp", http_client=http_client) as (
            read_stream,
            write_stream,
        ):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.call_tool(
                    "create_from_ticket", {"ticket": ticket, "repository": "org/repo"}
                )
                assert result.is_error is False, result.content
                assert result.structured_content is not None
                return result.structured_content


async def test_two_users_remote_mcp_oauth_isolated_executions(tmp_path: Path) -> None:
    port = free_port()
    app, git_runner, jira_status, jira_details, provider = build_two_user_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        # Harness A (Alice) and Harness B (Bob) authorize independently.
        with httpx.Client(base_url=server.base_url) as alice_browser:
            alice_client = _register(alice_browser)
            code_a, _state_a, verifier_a = _authorize_browser(
                alice_browser,
                registered=alice_client,
                username="alice",
                password="alice-password-123",
            )
            alice_tokens = _exchange_code(
                alice_browser, registered=alice_client, code=code_a, verifier=verifier_a
            )
            alice_overview = alice_browser.get("/api/integrations/overview").json()
            assert alice_overview["jira"]["selected_site"]["cloud_id"] == "cloud-alice"
            assert alice_overview["github"]["account"] == "alice-gh"

        with httpx.Client(base_url=server.base_url) as bob_browser:
            bob_client = _register(bob_browser)
            code_b, _state_b, verifier_b = _authorize_browser(
                bob_browser,
                registered=bob_client,
                username="bob",
                password="bob-password-123",
            )
            bob_tokens = _exchange_code(
                bob_browser, registered=bob_client, code=code_b, verifier=verifier_b
            )
            bob_overview = bob_browser.get("/api/integrations/overview").json()
            assert bob_overview["jira"]["selected_site"]["cloud_id"] == "cloud-bob"
            assert bob_overview["github"]["account"] == "bob-gh"

        result_a = await _mcp_call(server.base_url, str(alice_tokens["access_token"]), "ABC-1")
        assert result_a["ok"] is True
        assert result_a["status"] == "Completed"
        assert result_a["ticket"] == "ABC-1"
        assert result_a["execution_id"]
        assert "gh-token-alice" not in str(result_a)
        assert "jira-token-alice" not in str(result_a)

        result_b = await _mcp_call(server.base_url, str(bob_tokens["access_token"]), "ABC-2")
        assert result_b["ok"] is True
        assert result_b["status"] == "Completed"
        assert result_b["ticket"] == "ABC-2"
        assert result_b["execution_id"] != result_a["execution_id"]

        # Each launch gate used the authenticated user's own Jira identity.
        assert ("alice", "ABC-1") in jira_status.calls
        assert ("bob", "ABC-2") in jira_status.calls
        assert ("alice", "ABC-2") not in jira_status.calls
        assert ("bob", "ABC-1") not in jira_status.calls
        assert ("alice", "ABC-1") in jira_details.calls
        assert ("bob", "ABC-2") in jira_details.calls
        assert ("alice", "ABC-2") not in jira_details.calls

        # Each Execution used the authenticated user's own GitHub credential.
        assert provider.calls == [
            ("alice", "org", "repo"),
            ("bob", "org", "repo"),
        ]
        tokens = git_runner.tokens
        assert "gh-token-alice" in tokens and "gh-token-bob" in tokens
        first_bob = tokens.index("gh-token-bob")
        assert tokens[:first_bob] == ["gh-token-alice"] * first_bob
        assert tokens[first_bob:] == ["gh-token-bob"] * (len(tokens) - first_bob)

        # Results and History are isolated by owner.
        alice_executions = app.state.executions.list_for_user("alice")
        bob_executions = app.state.executions.list_for_user("bob")
        assert [record.execution_id for record in alice_executions] == [result_a["execution_id"]]
        assert [record.execution_id for record in bob_executions] == [result_b["execution_id"]]
        with pytest.raises(ExecutionServiceError) as denied:
            app.state.executions.get_for_user("alice", result_b["execution_id"])
        assert denied.value.code == "execution_not_found"
        with pytest.raises(ExecutionServiceError):
            app.state.executions.history_for_user("alice", result_b["execution_id"])

        # Web sessions are isolated too.
        with httpx.Client(base_url=server.base_url) as alice_browser:
            _authorize_browser(
                alice_browser,
                registered=alice_client,
                username="alice",
                password="alice-password-123",
            )
            listing = alice_browser.get("/api/executions").json()["executions"]
            assert [item["execution_id"] for item in listing] == [result_a["execution_id"]]
            assert (
                alice_browser.get(f"/api/executions/{result_b['execution_id']}").status_code == 404
            )
        assert app.state.tokens.get("github", "alice").access_token == "gh-token-alice"
        assert app.state.tokens.get("github", "bob").access_token == "gh-token-bob"
        assert app.state.tokens.get("atlassian", "alice").access_token == ("jira-token-alice")
        assert app.state.tokens.get("atlassian", "bob").access_token == "jira-token-bob"


async def test_local_stdio_mode_reaches_real_execution_manager(tmp_path: Path) -> None:
    errlog = open(tmp_path / "stdio-stderr.log", "w", encoding="utf-8")
    env = {
        "CODE_FACTORY_STORAGE_ROOT": str(tmp_path / "storage"),
        "CODE_FACTORY_WORKSPACE_ROOT": str(tmp_path / "workspaces"),
        "CODE_FACTORY_SECRET_KEY": "stdio-e2e-secret",
        "CODE_FACTORY_TOKEN_ENCRYPTION_KEY": TokenCipher.generate_key(),
    }
    try:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "tests.stdio_e2e_fixture"],
            cwd=BACKEND_ROOT,
            env=env,
        )
        async with stdio_client(params, errlog=errlog) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert [tool.name for tool in tools.tools] == ["create_from_ticket"]
                result = await session.call_tool(
                    "create_from_ticket",
                    {"ticket": "ABC-1", "repository": "org/repo"},
                )
                assert result.is_error is False, result.content
                body = result.structured_content
                assert body is not None
                assert body["ok"] is True
                assert body["status"] == "Completed"
                assert body["ticket"] == "ABC-1"
                assert body["execution_id"]
    finally:
        errlog.close()

    # The execution was persisted for the local user (no remote OAuth involved).
    execution_files = list((tmp_path / "storage" / "executions").glob("*.json"))
    assert execution_files, "expected a persisted Execution record"
    assert any('"local-user"' in path.read_text(encoding="utf-8") for path in execution_files)
    stderr_text = (tmp_path / "stdio-stderr.log").read_text(encoding="utf-8", errors="replace")
    assert env["CODE_FACTORY_TOKEN_ENCRYPTION_KEY"] not in stderr_text
