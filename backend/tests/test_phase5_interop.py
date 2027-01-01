"""Phase 5 Stage 1: MCP protocol interoperability over real STDIO and HTTP."""

from __future__ import annotations

import asyncio
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.shared.exceptions import MCPError

from code_factory.core.config import Settings
from code_factory.identity.users import UserStore
from code_factory.integrations.errors import IntegrationNotConnected
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.main import create_app
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.storage.migrations import run_migrations
from tests.fakes import (
    FakeCredentialProvider,
    FakeGitRunner,
    FakeJiraIssueDetails,
    FakeJiraIssueStatus,
    FakePlannerService,
    FakeReadiness,
)
from tests.http_server import RunningServer, free_port
from tests.test_mcp_oauth import (
    _authorize_browser,
    _exchange_code,
    _register,
    build_remote_app,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _local_http_app(
    tmp_path: Path,
    *,
    credential_error: Exception | None = None,
    jira_status_error: Exception | None = None,
    readiness_status: str = "ok",
):
    settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="phase5-local-secret",
        token_encryption_key=TokenCipher.generate_key(),
        llm_capability_check_enabled=False,
        mcp_browser_connect_enabled=False,
    )
    app = create_app(
        settings,
        git_runner=FakeGitRunner(),
        git_credentials=FakeCredentialProvider(error=credential_error),
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        jira_issue_status=FakeJiraIssueStatus(error=jira_status_error),
        jira_issue_details=FakeJiraIssueDetails(),
    )
    app.state.llm_readiness = FakeReadiness(
        status=readiness_status,
        reason=None if readiness_status == "ok" else "endpoint unreachable",
    )
    return app


def _stdio_env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    env = {
        "CODE_FACTORY_APP_ENV": "test",
        "CODE_FACTORY_STORAGE_ROOT": str(tmp_path / "storage"),
        "CODE_FACTORY_WORKSPACE_ROOT": str(tmp_path / "workspaces"),
        "CODE_FACTORY_SECRET_KEY": "stdio-phase5-secret-canary",
        "CODE_FACTORY_TOKEN_ENCRYPTION_KEY": TokenCipher.generate_key(),
        "CODE_FACTORY_LLM_CAPABILITY_CHECK_ENABLED": "false",
        "CODE_FACTORY_MCP_BROWSER_CONNECT_ENABLED": "false",
    }
    env.update(overrides)
    return env


def _issue_tokens(base_url: str, username: str, password: str) -> tuple[dict[str, str], dict]:
    with httpx.Client(base_url=base_url) as browser:
        registered = _register(browser)
        code, _state, verifier = _authorize_browser(
            browser, registered=registered, username=username, password=password
        )
        tokens = _exchange_code(browser, registered=registered, code=code, verifier=verifier)
    return registered, tokens


async def test_tool_schema_exact_and_argument_validation_over_http(tmp_path: Path) -> None:
    app = _local_http_app(tmp_path)
    with RunningServer(app) as server:
        async with streamable_http_client(f"{server.base_url}/mcp") as (
            read_stream,
            write_stream,
        ):
            async with ClientSession(read_stream, write_stream) as session:
                init = await session.initialize()
                assert init.server_info.name == "code-factory"
                assert init.protocol_version

                tools = await session.list_tools()
                assert [tool.name for tool in tools.tools] == ["create_from_ticket"]
                schema = tools.tools[0].input_schema
                assert set(schema["properties"]) == {"ticket", "repository"}
                assert set(schema["required"]) == {"ticket", "repository"}
                assert all(
                    schema["properties"][name]["type"] == "string"
                    for name in ("ticket", "repository")
                )
                assert "ctx" not in schema["properties"]

                # Unknown arguments (including credentials/identity) are
                # rejected at the protocol layer with INVALID_PARAMS.
                for extra_args in (
                    {"ticket": "ABC-1", "repository": "org/repo", "jira_token": "x"},
                    {"ticket": "ABC-1", "repository": "org/repo", "user_id": "alice"},
                    {"ticket": "ABC-1", "repository": "org/repo", "token": "y"},
                ):
                    with pytest.raises(MCPError) as extra:
                        await session.call_tool("create_from_ticket", extra_args)
                    assert extra.value.error.code == -32602

                # Missing or mistyped required inputs never reach the service.
                for invalid_args in (
                    {"ticket": "ABC-1"},
                    {"repository": "org/repo"},
                    {"ticket": 123, "repository": "org/repo"},
                ):
                    invalid = await session.call_tool("create_from_ticket", invalid_args)
                    assert invalid.is_error is True

                for malformed, expected_code in (
                    ({"ticket": "../bad", "repository": "org/repo"}, "invalid_ticket"),
                    (
                        {"ticket": "ABC-1", "repository": "https://evil.example/org/repo"},
                        "invalid_repository",
                    ),
                ):
                    rejected = await session.call_tool("create_from_ticket", malformed)
                    assert rejected.is_error is False
                    assert rejected.structured_content["ok"] is False
                    assert rejected.structured_content["error"]["code"] == expected_code
                assert app.state.executions.list_for_user("local-user") == []

                accepted = await session.call_tool(
                    "create_from_ticket", {"ticket": "ABC-1", "repository": "org/repo"}
                )
                assert accepted.is_error is False
                body = accepted.structured_content
                assert body["ok"] is True and body["status"] == "Running"
                app.state.executions.cancel("local-user", body["execution_id"])


async def test_worker_busy_is_structured_and_released_after_cancel(tmp_path: Path) -> None:
    app = _local_http_app(tmp_path)
    with RunningServer(app) as server:
        async with streamable_http_client(f"{server.base_url}/mcp") as (
            read_stream,
            write_stream,
        ):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                first = await session.call_tool(
                    "create_from_ticket", {"ticket": "ABC-1", "repository": "org/repo"}
                )
                first_body = first.structured_content
                assert first_body["ok"] is True and first_body["status"] == "Running"

                busy = await session.call_tool(
                    "create_from_ticket", {"ticket": "ABC-2", "repository": "org/repo"}
                )
                assert busy.is_error is False
                busy_body = busy.structured_content
                assert busy_body["ok"] is False
                assert busy_body["status"] == "Rejected"
                assert busy_body["error"]["code"] == "worker_busy"
                assert busy_body["error"]["details"]["jira_issue_key"] == "ABC-1"
                assert len(app.state.executions.list_for_user("local-user")) == 1

                app.state.executions.cancel("local-user", first_body["execution_id"])
                after = await session.call_tool(
                    "create_from_ticket", {"ticket": "ABC-2", "repository": "org/repo"}
                )
                assert after.structured_content["ok"] is True
                assert after.structured_content["status"] == "Running"
                app.state.executions.cancel("local-user", after.structured_content["execution_id"])


async def test_missing_credentials_llm_unavailable_and_jira_disconnected(
    tmp_path: Path,
) -> None:
    scenarios = [
        (
            "github_not_connected",
            _local_http_app(
                tmp_path / "a",
                credential_error=IntegrationNotConnected("GitHub not connected"),
            ),
        ),
        (
            "llm_unavailable",
            _local_http_app(tmp_path / "b", readiness_status="unavailable"),
        ),
        (
            "jira_not_connected",
            _local_http_app(
                tmp_path / "c",
                jira_status_error=IntegrationNotConnected("Jira not connected"),
            ),
        ),
    ]
    for expected_code, app in scenarios:
        with RunningServer(app) as server:
            async with streamable_http_client(f"{server.base_url}/mcp") as (
                read_stream,
                write_stream,
            ):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    result = await session.call_tool(
                        "create_from_ticket", {"ticket": "ABC-1", "repository": "org/repo"}
                    )
                    assert result.is_error is False, result.content
                    body = result.structured_content
                    assert body["ok"] is False, expected_code
                    assert body["status"] == "Rejected", expected_code
                    assert body["error"]["code"] == expected_code


async def test_http_session_ownership_and_token_audience_scope(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        base = server.base_url
        registered, alice = _issue_tokens(base, "alice", "alice-password-123")
        _registered_b, bob = _issue_tokens(base, "bob", "bob-password-123")
        alice_headers = {"Authorization": f"Bearer {alice['access_token']}"}

        with httpx.Client(base_url=base) as client:
            # Unauthenticated and invalid tokens get a discovery challenge.
            unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            assert unauth.status_code == 401
            challenge = unauth.headers["www-authenticate"]
            assert challenge.startswith("Bearer ")
            assert "resource_metadata=" in challenge
            invalid = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": "Bearer invalid-token",
                },
            )
            assert invalid.status_code == 401

            init = client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "phase5-raw", "version": "1"},
                    },
                },
                headers={**alice_headers, "Accept": "application/json, text/event-stream"},
            )
            assert init.status_code == 200, init.text
            session_id = init.headers["mcp-session-id"]
            followup = {
                **alice_headers,
                "Accept": "application/json, text/event-stream",
                "mcp-session-id": session_id,
                "mcp-protocol-version": "2025-06-18",
            }
            own = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                headers=followup,
            )
            assert own.status_code == 200, own.text

            # Another user's token cannot reuse the session.
            cross = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                headers={
                    **followup,
                    "Authorization": f"Bearer {bob['access_token']}",
                },
            )
            assert cross.status_code == 404
            assert cross.json()["error"]["code"] == -32600

            unknown = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                headers={**followup, "mcp-session-id": "does-not-exist"},
            )
            assert unknown.status_code == 404

            # Malformed JSON gets a JSON-RPC parse error.
            malformed = client.post(
                "/mcp",
                content=b"{not-json",
                headers={
                    **alice_headers,
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                },
            )
            assert malformed.status_code == 400
            assert malformed.json()["error"]["code"] == -32700

            # Token minted for another resource is rejected.
            other_resource = app.state.mcp_oauth_store.issue_token_pair(
                client_id=registered["client_id"],
                user_id="alice",
                scopes=["mcp:tools"],
                resource=f"{base}/other",
            )
            wrong_resource = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {other_resource['access_token']}",
                },
            )
            assert wrong_resource.status_code == 401

            # Token without the required scope gets 403 insufficient_scope.
            wrong_scope = app.state.mcp_oauth_store.issue_token_pair(
                client_id=registered["client_id"],
                user_id="alice",
                scopes=["other:scope"],
                resource=f"{base}/mcp",
            )
            insufficient = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {wrong_scope['access_token']}",
                },
            )
            assert insufficient.status_code == 403
            assert "insufficient_scope" in insufficient.headers["www-authenticate"]

            # Session termination removes the session.
            deleted = client.delete("/mcp", headers=followup)
            assert deleted.status_code == 200
            after_delete = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                headers=followup,
            )
            assert after_delete.status_code == 404


async def test_http_expired_session_returns_404(tmp_path: Path) -> None:
    port = free_port()
    settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="test-secret",
        token_encryption_key=TokenCipher.generate_key(),
        mcp_public_base_url=f"http://127.0.0.1:{port}",
        mcp_auth_enabled=True,
        local_accounts_enabled=True,
        local_login_one_click_enabled=False,
        mcp_session_idle_timeout_seconds=0.3,
        llm_capability_check_enabled=False,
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
    app.state.users.create_local_user("alice", "alice-password-123")
    with RunningServer(app, port=port) as server:
        _reg, tokens = _issue_tokens(server.base_url, "alice", "alice-password-123")
        headers = {
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {tokens['access_token']}",
            "mcp-protocol-version": "2025-06-18",
        }
        with httpx.Client(base_url=server.base_url) as client:
            init = client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "phase5-raw", "version": "1"},
                    },
                },
                headers=headers,
            )
            assert init.status_code == 200
            session_id = init.headers["mcp-session-id"]
            time.sleep(0.8)
            expired = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                headers={**headers, "mcp-session-id": session_id},
            )
            assert expired.status_code == 404


async def test_http_multiple_independent_clients_concurrently(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        _reg_a, alice = _issue_tokens(server.base_url, "alice", "alice-password-123")
        _reg_b, bob = _issue_tokens(server.base_url, "bob", "bob-password-123")

        async def list_tools(token: str) -> list[str]:
            http_client = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
            async with http_client:
                async with streamable_http_client(
                    f"{server.base_url}/mcp", http_client=http_client
                ) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        tools = await session.list_tools()
                        return [tool.name for tool in tools.tools]

        results = await asyncio.gather(
            list_tools(str(alice["access_token"])),
            list_tools(str(bob["access_token"])),
        )
        assert results == [["create_from_ticket"], ["create_from_ticket"]]


def test_stdio_stdout_contains_only_json_rpc_and_shuts_down_cleanly(tmp_path: Path) -> None:
    env = {**os.environ, **_stdio_env(tmp_path)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "code_factory.mcp_server.stdio"],
        cwd=BACKEND_ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    lines: list[str] = []
    output: queue.Queue[str | None] = queue.Queue()

    def _reader() -> None:
        for line in iter(proc.stdout.readline, ""):
            output.put(line)
        output.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    try:
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2026-07-28",
                        "capabilities": {},
                        "clientInfo": {"name": "phase5-raw", "version": "1"},
                    },
                }
            )
            + "\n"
        )
        proc.stdin.flush()

        def _read_until_id(target: int, timeout: float = 20.0) -> dict:
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    line = output.get(timeout=0.5)
                except queue.Empty:
                    continue
                assert line is not None, "STDIO server closed stdout unexpectedly"
                lines.append(line)
                message = json.loads(line)  # raises if non-JSON contaminated stdout
                assert message.get("jsonrpc") == "2.0"
                if message.get("id") == target:
                    return message
            raise AssertionError(f"timed out waiting for JSON-RPC response {target}")

        init = _read_until_id(1)
        assert init["result"]["serverInfo"]["name"] == "code-factory"

        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
        )
        proc.stdin.flush()
        listing = _read_until_id(2)
        tools = listing["result"]["tools"]
        assert [tool["name"] for tool in tools] == ["create_from_ticket"]
        schema = tools[0]["inputSchema"]
        assert set(schema["properties"]) == {"ticket", "repository"}
        assert set(schema["required"]) == {"ticket", "repository"}

        proc.stdin.close()
        returncode = proc.wait(timeout=15)
        assert returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)

    stderr_text = proc.stderr.read()
    assert "stdio-phase5-secret-canary" not in stderr_text
    assert all(json.loads(line).get("jsonrpc") == "2.0" for line in lines)


async def test_stdio_real_entrypoint_without_credentials_returns_structured_error(
    tmp_path: Path,
) -> None:
    env = _stdio_env(tmp_path)
    errlog = open(tmp_path / "stderr.log", "w", encoding="utf-8")
    try:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "code_factory.mcp_server.stdio"],
            cwd=BACKEND_ROOT,
            env=env,
        )
        async with stdio_client(params, errlog=errlog) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert [tool.name for tool in tools.tools] == ["create_from_ticket"]
                result = await session.call_tool(
                    "create_from_ticket", {"ticket": "ABC-1", "repository": "org/repo"}
                )
                assert result.is_error is False, result.content
                body = result.structured_content
                assert body is not None
                assert body["ok"] is False
                assert body["status"] == "Rejected"
                assert body["error"]["code"] == "github_not_connected"
                with pytest.raises(MCPError):
                    await session.call_tool(
                        "create_from_ticket",
                        {"ticket": "ABC-1", "repository": "org/repo", "token": "x"},
                    )
    finally:
        errlog.close()
    assert "stdio-phase5-secret-canary" not in (tmp_path / "stderr.log").read_text(
        encoding="utf-8", errors="replace"
    )


async def test_stdio_fails_closed_when_local_auth_disabled(tmp_path: Path) -> None:
    env = _stdio_env(tmp_path, CODE_FACTORY_LOCAL_AUTH_ENABLED="false")
    errlog = open(tmp_path / "stderr.log", "w", encoding="utf-8")
    try:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "code_factory.mcp_server.stdio"],
            cwd=BACKEND_ROOT,
            env=env,
        )
        async with stdio_client(params, errlog=errlog) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.call_tool(
                    "create_from_ticket", {"ticket": "ABC-1", "repository": "org/repo"}
                )
                assert result.is_error is True
                text = " ".join(getattr(item, "text", "") for item in result.content)
                assert "Local authentication is disabled" in text
    finally:
        errlog.close()


async def test_stdio_fails_closed_when_local_user_disabled(tmp_path: Path) -> None:
    storage_root = tmp_path / "storage"
    storage = JsonFileStorage(storage_root)
    run_migrations(storage)
    users = UserStore(storage)
    users.ensure_local_user(
        "local-user", display_name="Local User", auth_identity="local:local-user"
    )
    users.set_status("local-user", "disabled")
    env = _stdio_env(tmp_path)
    errlog = open(tmp_path / "stderr.log", "w", encoding="utf-8")
    try:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "code_factory.mcp_server.stdio"],
            cwd=BACKEND_ROOT,
            env=env,
        )
        async with stdio_client(params, errlog=errlog) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.call_tool(
                    "create_from_ticket", {"ticket": "ABC-1", "repository": "org/repo"}
                )
                assert result.is_error is True
                text = " ".join(getattr(item, "text", "") for item in result.content)
                assert "disabled" in text.lower()
    finally:
        errlog.close()
