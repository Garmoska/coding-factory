"""Phase 5 Stage 4: mocked Jira 3LO + GitHub App cross-provider validation."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from code_factory.core.config import Settings
from code_factory.execution.service import ExecutionServiceError
from code_factory.identity.base import UserIdentity
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.integrations.oauth.tokens import OAuthTokens
from code_factory.main import create_app
from tests.fakes import FakeGitRunner, FakePlannerService, FakeReadiness
from tests.test_github_app import rsa_pem

JIRA_CLIENT = "jira-client"
JIRA_SECRET = "jira-secret"
GITHUB_APP_ID = "12345"
GITHUB_CLIENT_ID = "Iv1.appclient"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="phase5-provider-secret",
        token_encryption_key=TokenCipher.generate_key(),
        llm_capability_check_enabled=False,
        atlassian_auth_mode="3lo",
        atlassian_3lo_client_id=JIRA_CLIENT,
        atlassian_3lo_client_secret=JIRA_SECRET,
        atlassian_3lo_scopes="read:jira-work write:jira-work offline_access",
        github_auth_mode="github_app",
        github_app_id=GITHUB_APP_ID,
        github_app_client_id=GITHUB_CLIENT_ID,
        github_app_client_secret="app-client-secret",
        github_app_private_key=rsa_pem(),
        github_app_api_base_url="https://api.github.test",
        github_app_authorize_url="https://github.test/login/oauth/authorize",
        github_app_token_url="https://github.test/login/oauth/access_token",
    )


class ProviderRecorder:
    def __init__(self) -> None:
        self.github_calls: list[dict] = []
        self.installation_requests: list[dict] = []
        self.jira_calls: list[tuple[str, str]] = []
        self.revocations: list[tuple[str, object]] = []

    async def github(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        auth = request.headers.get("Authorization", "")
        if request.method == "DELETE" and path == f"/applications/{GITHUB_CLIENT_ID}/token":
            self.revocations.append(("github", json.loads(request.content.decode())))
            return httpx.Response(204)
        if path == "/user/installations":
            if auth == "Bearer alice-user-token":
                login, installation = "alice", 101
            elif auth == "Bearer bob-user-token":
                login, installation = "bob", 202
            else:
                return httpx.Response(401, json={"message": "Bad credentials"})
            return httpx.Response(
                200,
                json={
                    "total_count": 1,
                    "installations": [
                        {
                            "id": installation,
                            "account": {"login": login, "type": "User"},
                            "repository_selection": "selected",
                            "suspended_at": None,
                        }
                    ],
                },
            )
        if path == "/user/installations/101/repositories":
            if auth != "Bearer alice-user-token":
                return httpx.Response(401)
            return httpx.Response(
                200,
                json={
                    "total_count": 2,
                    "repositories": [
                        self._repo("org", "repo"),
                        self._repo("org", "alice-only"),
                    ],
                },
            )
        if path == "/user/installations/202/repositories":
            if auth != "Bearer bob-user-token":
                return httpx.Response(401)
            return httpx.Response(
                200,
                json={"total_count": 1, "repositories": [self._repo("org", "repo")]},
            )
        if path.startswith("/app/installations/") and path.endswith("/access_tokens"):
            assert auth.startswith("Bearer ")
            # A real GitHub App JWT has three dot-separated segments.
            assert len(auth.split(" ", 1)[1].split(".")) == 3
            body = json.loads(request.content.decode())
            self.installation_requests.append({"path": path, "auth": auth, "body": body})
            installation_id = path.split("/")[3]
            return httpx.Response(
                201,
                json={
                    "token": f"install-{installation_id}-canary",
                    "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                },
            )
        if path in {"/repos/org/repo", "/repos/org/alice-only"}:
            if not auth.startswith("Bearer install-"):
                return httpx.Response(401)
            owner, repo = path.strip("/").split("/")[1:]
            return httpx.Response(200, json=self._repo(owner, repo))
        self.github_calls.append({"method": request.method, "path": path})
        return httpx.Response(404, json={"message": "not found"})

    @staticmethod
    def _repo(owner: str, name: str) -> dict:
        return {
            "name": name,
            "owner": {"login": owner},
            "full_name": f"{owner}/{name}",
            "default_branch": "main",
            "private": False,
            "html_url": f"https://github.test/{owner}/{name}",
        }

    async def jira(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        auth = request.headers.get("Authorization", "")
        if path == "/oauth/token/revoke":
            self.revocations.append(("jira", json.loads(request.content.decode())))
            return httpx.Response(200, json={})
        if "/rest/api/3/issue/" in path:
            issue_key = path.rsplit("/", 1)[-1]
            self.jira_calls.append((path, auth))
            sites = {
                "cloud-alice": ("alice-jira-token", "Alice feature"),
                "cloud-bob": ("bob-jira-token", "Bob feature"),
            }
            for cloud_id, (token, summary) in sites.items():
                if f"/ex/jira/{cloud_id}/" in path:
                    if auth != f"Bearer {token}":
                        return httpx.Response(401)
                    if issue_key != "ABC-1":
                        return httpx.Response(404)
                    return httpx.Response(
                        200,
                        json={
                            "key": issue_key,
                            "fields": {
                                "summary": summary,
                                "description": {
                                    "type": "doc",
                                    "version": 1,
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [{"type": "text", "text": "Details"}],
                                        }
                                    ],
                                },
                                "status": {"name": "In Progress"},
                                "issuetype": {"name": "Task"},
                                "priority": {"name": "Medium"},
                            },
                        },
                    )
            return httpx.Response(403)
        return httpx.Response(404)


async def test_cross_provider_per_user_credentials_permissions_and_no_leaks(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    git_runner = FakeGitRunner()
    app = create_app(
        settings,
        git_runner=git_runner,
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
    )
    app.state.llm_readiness = FakeReadiness()
    recorder = ProviderRecorder()
    github_transport = httpx.MockTransport(recorder.github)
    jira_transport = httpx.MockTransport(recorder.jira)
    app.state.github_oauth._http = httpx.AsyncClient(transport=github_transport)
    app.state.github._http = httpx.AsyncClient(transport=github_transport)
    app.state.atlassian_oauth._http = httpx.AsyncClient(transport=jira_transport)
    app.state.atlassian._http = httpx.AsyncClient(transport=jira_transport)

    users = app.state.users
    for user_id in ("alice", "bob"):
        users.create_local_user(user_id, f"{user_id}-password-123")
    app.state.tokens.set(
        "github_app", "alice", OAuthTokens(access_token="alice-user-token", expires_at=None)
    )
    app.state.tokens.set(
        "github_app", "bob", OAuthTokens(access_token="bob-user-token", expires_at=None)
    )
    app.state.tokens.set(
        "atlassian_3lo", "alice", OAuthTokens(access_token="alice-jira-token", expires_at=None)
    )
    app.state.tokens.set(
        "atlassian_3lo", "bob", OAuthTokens(access_token="bob-jira-token", expires_at=None)
    )
    users.update_integration(
        "alice",
        "atlassian",
        {"selected_site": {"cloud_id": "cloud-alice", "url": "https://alice.atlassian.net"}},
    )
    users.update_integration(
        "bob",
        "atlassian",
        {"selected_site": {"cloud_id": "cloud-bob", "url": "https://bob.atlassian.net"}},
    )

    alice = UserIdentity(user_key="alice", provider="local")
    bob = UserIdentity(user_key="bob", provider="local")

    alice_record = await app.state.launch_service.launch(
        owner=alice,
        jira_issue_key="ABC-1",
        repository_owner="org",
        repository_name="repo",
    )
    assert alice_record.owner.user_key == "alice"
    assert alice_record.jira_issue_title == "Alice feature"
    app.state.executions.cancel("alice", alice_record.execution_id)

    bob_record = await app.state.launch_service.launch(
        owner=bob,
        jira_issue_key="ABC-1",
        repository_owner="org",
        repository_name="repo",
    )
    assert bob_record.owner.user_key == "bob"
    assert bob_record.jira_issue_title == "Bob feature"
    app.state.executions.cancel("bob", bob_record.execution_id)

    # GitHub App installation tokens are requested per user installation,
    # scoped to the single repository, with minimal permissions.
    write_requests = [
        item
        for item in recorder.installation_requests
        if item["body"]["permissions"]["contents"] == "write"
    ]
    assert {item["path"] for item in write_requests} == {
        "/app/installations/101/access_tokens",
        "/app/installations/202/access_tokens",
    }
    for item in write_requests:
        assert item["body"] == {
            "permissions": {"contents": "write", "metadata": "read"},
            "repositories": ["repo"],
        }
    assert git_runner.tokens[:1] == ["install-101-canary"]
    assert "install-202-canary" in git_runner.tokens
    assert (
        "install-101-canary"
        not in git_runner.tokens[git_runner.tokens.index("install-202-canary") :]
    )

    # Jira reads used each user's own token against their own site.
    alice_reads = [auth for path, auth in recorder.jira_calls if "/cloud-alice/" in path]
    bob_reads = [auth for path, auth in recorder.jira_calls if "/cloud-bob/" in path]
    assert alice_reads and set(alice_reads) == {"Bearer alice-jira-token"}
    assert bob_reads and set(bob_reads) == {"Bearer bob-jira-token"}

    # Bob cannot launch into a repository accessible only via Alice's
    # installation, and the error is a permission failure, not "not connected".
    with pytest.raises(ExecutionServiceError) as denied:
        await app.state.launch_service.launch(
            owner=bob,
            jira_issue_key="ABC-1",
            repository_owner="org",
            repository_name="alice-only",
        )
    assert denied.value.code == "github_repository_not_accessible"
    assert [r.owner.user_key for r in app.state.executions.list_for_user("bob")] == ["bob"]

    # Revocation and disconnect affect only the caller's credentials.
    await app.state.github.revoke_and_disconnect("alice")
    await app.state.atlassian.revoke_and_disconnect("alice")
    assert app.state.tokens.get("github_app", "alice") is None
    assert app.state.tokens.get("atlassian_3lo", "alice") is None
    assert app.state.tokens.get("github_app", "bob").access_token == "bob-user-token"
    assert app.state.tokens.get("atlassian_3lo", "bob").access_token == "bob-jira-token"
    assert any(
        kind == "github" and payload["access_token"] == "alice-user-token"
        for kind, payload in recorder.revocations
    )
    assert any(
        kind == "jira" and payload["token"] == "alice-jira-token"
        for kind, payload in recorder.revocations
    )

    # No provider or installation token is ever persisted in plaintext or
    # returned in the public Execution representation.
    raw = " ".join(str(app.state.storage.read_json(key)) for key in app.state.storage.list_keys())
    public = json.dumps(alice_record.to_public_dict())
    for canary in (
        "alice-jira-token",
        "bob-jira-token",
        "alice-user-token",
        "bob-user-token",
        "install-101-canary",
        "install-202-canary",
        JIRA_SECRET,
        "app-client-secret",
    ):
        assert canary not in raw
        assert canary not in public
