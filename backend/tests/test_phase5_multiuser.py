"""Phase 5 Stage 3: multi-user isolation, concurrency, idempotency, storage."""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from code_factory.core.config import Settings
from code_factory.execution.models import ExecutionStatus
from code_factory.execution.service import ExecutionServiceError
from code_factory.execution.store import JsonExecutionStore
from code_factory.identity.base import UserIdentity
from code_factory.integrations.atlassian.auth3lo import Atlassian3LOAuthService
from code_factory.integrations.github.app_oauth import GitHubAppOAuthService
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.integrations.oauth.refresh import TokenRefreshCoordinator
from code_factory.integrations.oauth.token_store import EncryptedTokenStore
from code_factory.integrations.oauth.tokens import OAuthTokens
from code_factory.main import create_app
from code_factory.mcp_server.tool_service import McpTicketService
from code_factory.storage.base import StorageCorruptionError
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.workspace.git import GitError
from tests.fakes import (
    FakeCredentialProvider,
    FakeGitRunner,
    FakeJiraIssueDetails,
    FakeJiraIssueStatus,
    FakePlannerService,
    FakeReadiness,
)
from tests.http_server import RunningServer, free_port
from tests.test_mcp_oauth import build_remote_app
from tests.test_mcp_tool_service import (
    PRINCIPAL,
    FakeExecutions,
    FakeLaunchService,
    make_record,
    make_service,
)

ALICE = "alice-password-123"
BOB = "bob-password-123"


def _login(client: httpx.Client, username: str, password: str) -> str:
    response = client.post(
        "/api/auth/account-login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def test_cross_user_isolation_bidirectional_across_api_endpoints(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    store = JsonExecutionStore(app.state.storage)
    alice_exec = make_record(execution_id=str(uuid.uuid4()), owner="alice", ticket="AL-1")
    bob_exec = make_record(execution_id=str(uuid.uuid4()), owner="bob", ticket="BO-1")
    store.create(alice_exec)
    store.create(bob_exec)

    app.state.tokens.set(
        "github", "alice", OAuthTokens(access_token="gh-alice-token", expires_at=None)
    )
    app.state.tokens.set("github", "bob", OAuthTokens(access_token="gh-bob-token", expires_at=None))
    app.state.users.update_integration(
        "alice", "github", {"mode": "github_app", "account": "alice-gh"}
    )
    app.state.users.update_integration("bob", "github", {"mode": "github_app", "account": "bob-gh"})
    app.state.users.update_integration(
        "alice",
        "atlassian",
        {
            "selected_site": {"cloud_id": "cloud-alice", "url": "https://alice.atlassian.net"},
            "account": "Alice Site",
        },
    )
    app.state.users.update_integration(
        "bob",
        "atlassian",
        {
            "selected_site": {"cloud_id": "cloud-bob", "url": "https://bob.atlassian.net"},
            "account": "Bob Site",
        },
    )
    alice_family = app.state.mcp_oauth_store.issue_token_pair(
        client_id="manual", user_id="alice", scopes=["mcp:tools"], resource="x"
    )["family_id"]
    bob_family = app.state.mcp_oauth_store.issue_token_pair(
        client_id="manual", user_id="bob", scopes=["mcp:tools"], resource="x"
    )["family_id"]

    with RunningServer(app, port=port) as server:
        with (
            httpx.Client(base_url=server.base_url) as alice,
            httpx.Client(base_url=server.base_url) as bob,
        ):
            alice_csrf = _login(alice, "alice", ALICE)
            bob_csrf = _login(bob, "bob", BOB)

            assert [
                item["execution_id"] for item in alice.get("/api/executions").json()["executions"]
            ] == [alice_exec.execution_id]
            assert [
                item["execution_id"] for item in bob.get("/api/executions").json()["executions"]
            ] == [bob_exec.execution_id]

            # Every execution sub-resource enforces ownership both ways.
            for client, csrf, foreign in (
                (alice, alice_csrf, bob_exec.execution_id),
                (bob, bob_csrf, alice_exec.execution_id),
            ):
                for path in (
                    f"/api/executions/{foreign}",
                    f"/api/executions/{foreign}/history",
                    f"/api/executions/{foreign}/init",
                    f"/api/executions/{foreign}/plan",
                    f"/api/executions/{foreign}/workflow",
                    f"/api/executions/{foreign}/configuration",
                    f"/api/executions/{foreign}/publication",
                ):
                    assert client.get(path).status_code == 404, path
                assert (
                    client.post(
                        f"/api/executions/{foreign}/cancel", headers={"X-CSRF-Token": csrf}
                    ).status_code
                    == 404
                )
                assert (
                    client.post(
                        f"/api/executions/{foreign}/publication/jira/retry",
                        headers={"X-CSRF-Token": csrf},
                    ).status_code
                    == 404
                )
                assert (
                    client.post(
                        f"/api/executions/{foreign}/configuration/{'a' * 32}",
                        json={"values": {"KEY": "value"}},
                        headers={"X-CSRF-Token": csrf},
                    ).status_code
                    == 404
                )

            # Sessions cannot be revoked across users.
            bob_refs = bob.get("/api/auth/sessions").json()["sessions"]
            assert len(bob_refs) == 1
            denied = alice.post(
                "/api/auth/sessions/revoke",
                json={"ref": bob_refs[0]["ref"]},
                headers={"X-CSRF-Token": alice_csrf},
            )
            assert denied.status_code == 404

            # MCP authorizations are listed and revoked only for the owner.
            alice_auths = alice.get("/api/mcp/authorizations").json()["authorizations"]
            assert [entry["id"] for entry in alice_auths] == [alice_family]
            bob_auths = bob.get("/api/mcp/authorizations").json()["authorizations"]
            assert [entry["id"] for entry in bob_auths] == [bob_family]
            assert "gh-alice-token" not in json.dumps(alice_auths)
            assert (
                alice.post(
                    f"/api/mcp/authorizations/{bob_family}/revoke",
                    headers={"X-CSRF-Token": alice_csrf},
                ).status_code
                == 404
            )
            assert (
                bob.post(
                    f"/api/mcp/authorizations/{alice_family}/revoke",
                    headers={"X-CSRF-Token": bob_csrf},
                ).status_code
                == 404
            )

            # Integration overview/status only shows the caller's metadata.
            alice_overview = alice.get("/api/integrations/overview")
            assert alice_overview.status_code == 200
            alice_body = alice_overview.json()
            assert alice_body["jira"]["account"] == "Alice Site"
            assert alice_body["github"]["account"] == "alice-gh"
            assert "bob" not in json.dumps(alice_body).lower()
            bob_body = bob.get("/api/integrations/overview").json()
            assert bob_body["jira"]["account"] == "Bob Site"
            assert bob_body["github"]["account"] == "bob-gh"
            assert "alice" not in json.dumps(bob_body).lower()

            # Token endpoints return status only, never another user's token.
            for provider in ("atlassian", "github"):
                alice_status = alice.get(f"/api/integrations/{provider}/status")
                assert alice_status.status_code == 200
                assert "gh-alice-token" not in alice_status.text
                assert "gh-bob-token" not in alice_status.text

    # Per-user encrypted token keys are isolated and never stored in plaintext.
    assert app.state.tokens.get("github", "alice").access_token == "gh-alice-token"
    assert app.state.tokens.get("github", "bob").access_token == "gh-bob-token"
    raw = " ".join(str(app.state.storage.read_json(key)) for key in app.state.storage.list_keys())
    assert "gh-alice-token" not in raw
    assert "gh-bob-token" not in raw


async def test_concurrent_mcp_idempotency_is_scoped_per_user(tmp_path: Path) -> None:
    record = make_record(execution_id="exec-alice", owner="alice", status=ExecutionStatus.RUNNING)
    executions = FakeExecutions()
    launch = FakeLaunchService(record, delay=0.15, executions=executions)
    service = make_service(launch, executions, poll=0.005)

    first, second = await asyncio.gather(
        service.create_from_ticket(principal=PRINCIPAL, ticket="ABC-1", repository="org/repo"),
        service.create_from_ticket(principal=PRINCIPAL, ticket="ABC-1", repository="org/repo"),
    )
    assert len(launch.calls) == 1
    assert first.execution_id == second.execution_id == "exec-alice"
    assert {first.idempotent_replay, second.idempotent_replay} == {False, True}

    # Another user's active execution is never replayed; the worker rejection
    # does not leak the other user's execution ID.
    bob_active = make_record(execution_id="exec-bob", owner="bob", status=ExecutionStatus.RUNNING)
    cross_executions = FakeExecutions([bob_active])
    busy_error = ExecutionServiceError(
        "The Worker is busy with another user's Execution.",
        code="worker_busy",
        status_code=409,
    )
    cross_service = make_service(FakeLaunchService(error=busy_error), cross_executions, poll=0.005)
    cross = await cross_service.create_from_ticket(
        principal=PRINCIPAL, ticket="ABC-1", repository="org/repo"
    )
    assert cross.ok is False
    assert cross.error is not None and cross.error.code == "worker_busy"
    assert cross.idempotent_replay is False
    assert cross.execution_id is None
    assert bob_active.status is ExecutionStatus.RUNNING
    assert cross_executions.cancelled == []

    # A completed execution is terminal history, so a new request launches a
    # new Execution rather than replaying it.
    completed = make_record(
        execution_id="exec-done", owner="alice", status=ExecutionStatus.COMPLETED
    )
    fresh = make_record(execution_id="exec-new", owner="alice")
    fresh_executions = FakeExecutions([completed])
    fresh_launch = FakeLaunchService(fresh, executions=fresh_executions)
    fresh_service = make_service(fresh_launch, fresh_executions)
    result = await fresh_service.create_from_ticket(
        principal=PRINCIPAL, ticket="ABC-1", repository="org/repo"
    )
    assert result.execution_id == "exec-new"
    assert result.idempotent_replay is False
    assert len(fresh_launch.calls) == 1


async def test_timeout_cancellation_polls_for_a_late_record(tmp_path: Path) -> None:
    record = make_record(execution_id="exec-late", owner="alice")
    executions = FakeExecutions()

    class LateRecordLaunch:
        async def launch(self, **kwargs: object):
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                loop = asyncio.get_running_loop()
                loop.call_later(0.12, lambda: executions.records.append(record))
                raise

    service = McpTicketService(
        launch_service=LateRecordLaunch(),  # type: ignore[arg-type]
        executions=executions,  # type: ignore[arg-type]
        settings=Settings(_env_file=None, app_env="test"),
        poll_interval_seconds=0.005,
    )
    result = await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
        timeout_seconds=0.05,
    )
    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "mcp_tool_timeout"
    assert executions.cancelled == [("alice", "exec-late")]
    assert record.status is ExecutionStatus.CANCELLED


async def test_real_worker_mutual_exclusion_cancel_ownership_and_failure_release(
    tmp_path: Path,
) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="worker-secret",
        token_encryption_key=TokenCipher.generate_key(),
        llm_capability_check_enabled=False,
    )
    app = create_app(
        settings,
        git_runner=FakeGitRunner(error=GitError("clone failed")),
        git_credentials=FakeCredentialProvider(),
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        jira_issue_status=FakeJiraIssueStatus(),
        jira_issue_details=FakeJiraIssueDetails(),
    )
    app.state.llm_readiness = FakeReadiness()
    principal = UserIdentity(user_key="local-user", provider="local")

    first = await app.state.mcp_service.create_from_ticket(
        principal=principal, ticket="ABC-1", repository="org/repo"
    )
    assert first.ok is False
    assert first.error is not None
    assert first.error.code not in {"worker_busy", "duplicate_execution"}

    # The failed attempt released the global Worker, so a new execution is
    # admitted and fails independently instead of being rejected as busy.
    second = await app.state.mcp_service.create_from_ticket(
        principal=principal, ticket="ABC-2", repository="org/repo"
    )
    assert second.ok is False
    assert second.error is not None
    assert second.error.code not in {"worker_busy", "duplicate_execution"}
    records = app.state.executions.list_for_user("local-user")
    assert len(records) == 2
    assert all(record.status is ExecutionStatus.FAILED for record in records)
    worker = app.state.executions.worker_view("local-user")
    assert worker["status"] == "idle"


def test_worker_busy_cancel_ownership_and_worker_view_via_http(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        with (
            httpx.Client(base_url=server.base_url) as alice,
            httpx.Client(base_url=server.base_url) as bob,
        ):
            alice_csrf = _login(alice, "alice", ALICE)
            bob_csrf = _login(bob, "bob", BOB)
            body = {"jira_issue_key": "ABC-1", "repository": {"owner": "org", "name": "repo"}}
            launched = alice.post(
                "/api/executions", json=body, headers={"X-CSRF-Token": alice_csrf}
            )
            assert launched.status_code == 201, launched.text
            alice_execution = launched.json()["execution_id"]

            busy = bob.post(
                "/api/executions",
                json={
                    "jira_issue_key": "ABC-2",
                    "repository": {"owner": "org", "name": "repo"},
                },
                headers={"X-CSRF-Token": bob_csrf},
            )
            assert busy.status_code == 409
            error = busy.json()["error"]
            assert error["code"] == "worker_busy"
            assert error["details"] is None
            assert alice_execution not in busy.text

            view = bob.get("/api/worker").json()
            assert view["status"] == "busy"
            assert "execution" not in view

            denied = bob.post(
                f"/api/executions/{alice_execution}/cancel",
                headers={"X-CSRF-Token": bob_csrf},
            )
            assert denied.status_code == 404

            cancelled = alice.post(
                f"/api/executions/{alice_execution}/cancel",
                headers={"X-CSRF-Token": alice_csrf},
            )
            assert cancelled.status_code == 200
            assert cancelled.json()["status"] == "Cancelled"
            assert alice.get("/api/worker").json() == {"status": "idle"}

            bob_launch = bob.post(
                "/api/executions",
                json={
                    "jira_issue_key": "ABC-2",
                    "repository": {"owner": "org", "name": "repo"},
                },
                headers={"X-CSRF-Token": bob_csrf},
            )
            assert bob_launch.status_code == 201
            bob_execution = bob_launch.json()["execution_id"]
            assert (
                alice.post(
                    f"/api/executions/{bob_execution}/cancel",
                    headers={"X-CSRF-Token": alice_csrf},
                ).status_code
                == 404
            )
            assert (
                bob.post(
                    f"/api/executions/{bob_execution}/cancel",
                    headers={"X-CSRF-Token": bob_csrf},
                ).status_code
                == 200
            )


async def test_token_refresh_concurrency_for_atlassian_and_github_app(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    cipher = TokenCipher(TokenCipher.generate_key())
    store = EncryptedTokenStore(storage, cipher)
    coordinator = TokenRefreshCoordinator(store, lock_dir=tmp_path / "locks")
    expired = datetime.now(UTC) - timedelta(minutes=5)

    jira_calls: list[dict] = []

    async def jira_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        jira_calls.append(body)
        return httpx.Response(
            200,
            json={
                "access_token": "jira-new-access",
                "refresh_token": "jira-new-refresh",
                "expires_in": 3600,
            },
        )

    jira_oauth = Atlassian3LOAuthService(
        Settings(
            _env_file=None,
            app_env="test",
            atlassian_auth_mode="3lo",
            atlassian_3lo_client_id="jira-client",
            atlassian_3lo_client_secret="jira-secret",
        ),
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(jira_handler)),
    )
    store.set(
        "atlassian_3lo",
        "alice",
        OAuthTokens(
            access_token="jira-old-access",
            refresh_token="jira-old-refresh",
            expires_at=expired,
        ),
    )
    jira_results = await asyncio.gather(
        *(coordinator.get_access_token("atlassian_3lo", "alice", jira_oauth) for _ in range(8))
    )
    assert jira_results == ["jira-new-access"] * 8
    assert len(jira_calls) == 1
    assert jira_calls[0]["refresh_token"] == "jira-old-refresh"
    stored_jira = store.get("atlassian_3lo", "alice")
    assert stored_jira is not None
    assert stored_jira.refresh_token == "jira-new-refresh"

    github_calls: list[dict[str, list[str]]] = []

    async def github_handler(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        github_calls.append(form)
        return httpx.Response(
            200,
            json={
                "access_token": "gh-new-access",
                "refresh_token": "gh-new-refresh",
                "expires_in": 28800,
            },
        )

    github_oauth = GitHubAppOAuthService(
        Settings(
            _env_file=None,
            app_env="test",
            github_auth_mode="github_app",
            github_app_client_id="gh-client",
            github_app_client_secret="gh-secret",
        ),
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(github_handler)),
    )
    store.set(
        "github_app",
        "alice",
        OAuthTokens(
            access_token="gh-old-access",
            refresh_token="gh-old-refresh",
            expires_at=expired,
        ),
    )
    github_results = await asyncio.gather(
        *(coordinator.get_access_token("github_app", "alice", github_oauth) for _ in range(8))
    )
    assert github_results == ["gh-new-access"] * 8
    assert len(github_calls) == 1
    assert github_calls[0]["refresh_token"] == ["gh-old-refresh"]
    stored_github = store.get("github_app", "alice")
    assert stored_github is not None
    assert stored_github.refresh_token == "gh-new-refresh"


def test_storage_concurrency_atomic_replace_corruption_and_fail_closed(tmp_path: Path) -> None:
    root = tmp_path / "storage"
    storage = JsonFileStorage(root)

    # Concurrent writes to the same key never leave corrupt or partial files.
    def write(index: int) -> None:
        target = storage if index % 2 == 0 else JsonFileStorage(root)
        target.write_json("concurrent/key", {"index": index})

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(write, range(64)))
    final = storage.read_json("concurrent/key")
    assert isinstance(final, dict) and 0 <= final["index"] < 64
    assert not list(root.rglob("*.tmp"))

    # A failed atomic replace leaves the previous value intact and cleans temp.
    storage.write_json("atomic/key", {"value": "original"})
    original_replace = __import__("os").replace

    def failing_replace(src: object, dst: object) -> None:
        raise OSError("simulated interrupted write")

    import code_factory.storage.filesystem as filesystem_module

    filesystem_module.os.replace = failing_replace  # type: ignore[assignment]
    try:
        with pytest.raises(OSError):
            storage.write_json("atomic/key", {"value": "new"})
    finally:
        filesystem_module.os.replace = original_replace  # type: ignore[assignment]
    assert storage.read_json("atomic/key") == {"value": "original"}
    assert not list(root.rglob("*.tmp"))

    # Corrupted JSON is surfaced, never silently treated as valid data.
    corrupt_path = root / "corrupt" / "bad.json"
    corrupt_path.parent.mkdir(parents=True)
    corrupt_path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(StorageCorruptionError):
        storage.read_json("corrupt/bad")

    # Corrupt OAuth/client/user records fail closed on read.
    from code_factory.identity.users import UserError, UserStore
    from code_factory.mcp_server.oauth_store import McpOAuthStore, _client_key

    client_key = _client_key("broken-client")
    client_path = root / f"{client_key}.json"
    client_path.parent.mkdir(parents=True, exist_ok=True)
    client_path.write_text("{not-json", encoding="utf-8")
    oauth_store = McpOAuthStore(
        storage,
        access_ttl_seconds=60,
        refresh_ttl_seconds=60,
        code_ttl_seconds=60,
        request_ttl_seconds=60,
    )
    assert oauth_store.get_client("broken-client") is None

    users = UserStore(storage)
    user_record = root / "users" / "bad.json"
    user_record.parent.mkdir(parents=True, exist_ok=True)
    user_record.write_text("{not-json", encoding="utf-8")
    # User records are addressed by hash; scan a corrupt one directly.
    from code_factory.identity.users import _key

    broken_user_path = root / f"{_key('id', 'broken')}.json"
    broken_user_path.parent.mkdir(parents=True, exist_ok=True)
    broken_user_path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(UserError):
        users.get_by_id("broken")


def test_worker_lock_is_single_holder_across_threads(tmp_path: Path) -> None:
    lock_path = tmp_path / "worker.lock"
    from code_factory.execution.worker_lock import WorkerLock

    holder = WorkerLock(lock_path)
    assert holder.try_acquire() is True
    assert holder.try_acquire() is True  # same holder re-entrant
    contender = WorkerLock(lock_path)
    assert contender.try_acquire() is False
    holder.release()
    assert contender.try_acquire() is True
    contender.release()

    # Threads racing for the lock never hold it simultaneously.
    barrier = threading.Barrier(8)
    state = {"active": 0, "max": 0, "acquired": 0}
    state_lock = threading.Lock()

    def attempt(index: int) -> None:
        lock = WorkerLock(lock_path)
        barrier.wait()
        if lock.try_acquire():
            with state_lock:
                state["active"] += 1
                state["acquired"] += 1
                state["max"] = max(state["max"], state["active"])
            try:
                import time

                time.sleep(0.05)
            finally:
                with state_lock:
                    state["active"] -= 1
                lock.release()

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(attempt, range(8)))
    assert state["acquired"] >= 1
    assert state["max"] == 1
