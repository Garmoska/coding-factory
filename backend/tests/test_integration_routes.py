"""Route-level auth, CSRF, and integration tests with fake services."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from code_factory.core.config import Settings
from code_factory.integrations.atlassian.adapter import CommentResult
from code_factory.integrations.atlassian.oauth import (
    PendingAuthorization as AtlassianPending,
)
from code_factory.integrations.github.oauth import (
    GitHubUser,
)
from code_factory.integrations.github.oauth import (
    PendingAuthorization as GitHubPending,
)
from code_factory.integrations.mcp.tools import IssueView, RepositoryInfo
from code_factory.integrations.oauth.tokens import OAuthTokens
from code_factory.main import create_app
from tests.fakes import FakeReadiness


@pytest.fixture
def app(integration_settings: Settings):
    return create_app(integration_settings)


@pytest.fixture
def client(app) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


class FakeAtlassianOAuth:
    state = "atlassian-state"

    def new_pending(self) -> AtlassianPending:
        return AtlassianPending(
            state=self.state,
            code_verifier="verifier",
            redirect_uri="http://127.0.0.1:8000/api/integrations/atlassian/callback",
            started_at=datetime.now(UTC),
        )

    async def build_authorization_url(self, pending: AtlassianPending) -> str:
        return f"https://mcp.atlassian.com/v1/authorize?state={pending.state}"

    async def exchange_code(self, code: str, pending: AtlassianPending) -> OAuthTokens:
        assert code == "auth-code"
        assert pending.state == self.state
        return OAuthTokens(access_token="atlassian-access", expires_at=None)


class FakeGitHubOAuth:
    state = "github-state"

    def new_pending(self) -> GitHubPending:
        return GitHubPending(
            state=self.state,
            code_verifier="verifier",
            redirect_uri="http://127.0.0.1:8000/api/integrations/github/callback",
            started_at=datetime.now(UTC),
        )

    def build_authorization_url(self, pending: GitHubPending) -> str:
        return f"https://github.com/login/oauth/authorize?state={pending.state}"

    async def exchange_code(self, code: str, pending: GitHubPending) -> OAuthTokens:
        assert code == "auth-code"
        assert pending.state == self.state
        return OAuthTokens(access_token="github-access", expires_at=None)

    async def fetch_user(self, access_token: str) -> GitHubUser:
        assert access_token == "github-access"
        return GitHubUser(id=1, login="octocat", name="Octo Cat")


class FakeAtlassianAdapter:
    async def status(self, user_key: str) -> str:
        return "connected"

    async def find_issue(self, user_key: str, issue_key: str) -> IssueView:
        return IssueView(
            fields=[("Issue Key", issue_key.upper()), ("Summary", "Fix it")],
            structured=True,
        )

    async def add_comment(self, user_key: str, issue_key: str, comment: str) -> CommentResult:
        return CommentResult(issue_key=issue_key.upper(), tool_name="add_comment", raw_text="ok")

    def disconnect(self, user_key: str) -> None:
        return None


class FakeGitHubAdapter:
    async def status(self, user_key: str) -> str:
        return "connected"

    async def list_repositories(self, user_key: str, query: str | None = None):
        from code_factory.integrations.github.adapter import RepositoryListResult

        return RepositoryListResult(
            repositories=[
                RepositoryInfo(
                    owner="octo",
                    name="repo",
                    default_branch="main",
                    private=False,
                    url="https://github.com/octo/repo",
                )
            ],
            tool_name="search_repositories",
        )

    async def get_repository(self, user_key: str, owner: str, repo: str) -> RepositoryInfo:
        return RepositoryInfo(owner=owner, name=repo, default_branch="develop")


def login(client: TestClient) -> dict[str, object]:
    response = client.post("/api/auth/local-login")
    assert response.status_code == 200, response.text
    return response.json()


def test_local_login_sets_hardened_cookie_and_session(client: TestClient) -> None:
    body = login(client)

    assert body["authenticated"] is True
    assert body["user"]["provider"] == "local"
    cookie = client.cookies.get("code_factory_session")
    assert cookie
    set_cookie = client.post("/api/auth/local-login").headers.get("set-cookie", "")
    lowered = set_cookie.lower()
    assert "httponly" in lowered
    assert "samesite=lax" in lowered

    session = client.get("/api/auth/session")
    assert session.status_code == 200
    assert session.json()["user"]["user_key"] == "local-user"
    assert session.json()["csrf_token"]


def test_session_requires_authentication(client: TestClient) -> None:
    response = client.get("/api/auth/session")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "authentication_required"


def test_logout_requires_csrf_and_invalidates_session(client: TestClient) -> None:
    body = login(client)
    assert client.post("/api/auth/logout").status_code == 403

    client.headers["X-CSRF-Token"] = str(body["csrf_token"])
    logout = client.post("/api/auth/logout")
    assert logout.status_code == 200
    assert logout.json() == {"authenticated": False}
    assert client.get("/api/auth/session").status_code == 401


def test_login_allows_same_origin(client: TestClient) -> None:
    response = client.post("/api/auth/local-login", headers={"Origin": "http://testserver"})
    assert response.status_code == 200
    assert response.json()["authenticated"] is True


def test_login_allows_configured_cors_origin(client: TestClient) -> None:
    response = client.post("/api/auth/local-login", headers={"Origin": "http://localhost:5173"})
    assert response.status_code == 200


def test_login_rejects_disallowed_origin(client: TestClient) -> None:
    response = client.post("/api/auth/local-login", headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "origin_not_allowed"


def test_atlassian_connect_callback_status_and_disconnect(client: TestClient, app) -> None:
    body = login(client)
    app.state.atlassian_oauth = FakeAtlassianOAuth()
    client.headers["X-CSRF-Token"] = str(body["csrf_token"])

    connect = client.post("/api/integrations/atlassian/connect")
    assert connect.status_code == 200
    assert "authorize" in connect.json()["authorization_url"]
    attempt = connect.json()["attempt"]
    assert attempt == FakeAtlassianOAuth.state
    pending_status = client.get("/api/integrations/atlassian/status", params={"attempt": attempt})
    assert pending_status.json()["attempt_completed"] is False

    callback = client.get(
        "/api/integrations/atlassian/callback",
        params={"code": "auth-code", "state": FakeAtlassianOAuth.state},
    )
    assert callback.status_code == 200, callback.text
    assert callback.json()["status"] == "connected"

    status = client.get("/api/integrations/atlassian/status", params={"attempt": attempt})
    assert status.status_code == 200
    assert status.json()["status"] == "connected"
    assert status.json()["attempt_completed"] is True

    disconnect = client.post("/api/integrations/atlassian/disconnect")
    assert disconnect.status_code == 200
    assert client.get("/api/integrations/atlassian/status").json()["status"] == "not_connected"


def test_atlassian_callback_rejects_state_mismatch(client: TestClient, app) -> None:
    body = login(client)
    app.state.atlassian_oauth = FakeAtlassianOAuth()
    client.headers["X-CSRF-Token"] = str(body["csrf_token"])
    client.post("/api/integrations/atlassian/connect")

    callback = client.get(
        "/api/integrations/atlassian/callback",
        params={"code": "auth-code", "state": "wrong"},
    )
    assert callback.status_code == 400
    assert callback.json()["error"]["code"] == "oauth_state_mismatch"


def test_atlassian_callback_without_pending_is_rejected(client: TestClient) -> None:
    login(client)
    response = client.get(
        "/api/integrations/atlassian/callback",
        params={"code": "code", "state": "state"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "oauth_state_missing"


def test_oauth_error_callback_is_sanitized(client: TestClient) -> None:
    login(client)
    response = client.get(
        "/api/integrations/github/callback",
        params={"error": "access_denied", "error_description": "user denied"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "oauth_callback_error"
    assert "user denied" not in response.text


def test_atlassian_issue_and_comment_routes(client: TestClient, app) -> None:
    body = login(client)
    app.state.atlassian = FakeAtlassianAdapter()
    client.headers["X-CSRF-Token"] = str(body["csrf_token"])

    issue = client.get("/api/integrations/atlassian/issues/proj-1")
    assert issue.status_code == 200
    assert issue.json()["issue_key"] == "PROJ-1"
    assert issue.json()["fields"][0] == {"label": "Issue Key", "value": "PROJ-1"}

    comment = client.post(
        "/api/integrations/atlassian/issues/proj-1/comments",
        json={"comment": "Looks good"},
    )
    assert comment.status_code == 200
    assert comment.json()["issue_key"] == "PROJ-1"


def test_github_connect_callback_and_repository_routes(client: TestClient, app) -> None:
    body = login(client)
    app.state.github_oauth = FakeGitHubOAuth()
    client.headers["X-CSRF-Token"] = str(body["csrf_token"])

    connect = client.post("/api/integrations/github/connect")
    assert connect.status_code == 200
    attempt = connect.json()["attempt"]
    callback = client.get(
        "/api/integrations/github/callback",
        params={"code": "auth-code", "state": FakeGitHubOAuth.state},
    )
    assert callback.status_code == 200, callback.text
    assert callback.json()["login"] == "octocat"
    status = client.get("/api/integrations/github/status", params={"attempt": attempt})
    assert status.json()["status"] == "connected"
    assert status.json()["attempt_completed"] is True

    app.state.github = FakeGitHubAdapter()
    listed = client.get("/api/integrations/github/repositories")
    assert listed.status_code == 200
    assert listed.json()["repositories"][0]["full_name"] == "octo/repo"
    single = client.get("/api/integrations/github/repositories/octo/repo")
    assert single.status_code == 200
    assert single.json()["default_branch"] == "develop"


def test_github_connect_requires_configuration(client: TestClient, app) -> None:
    body = login(client)
    app.state.settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=app.state.settings.storage_root,
        token_encryption_key=app.state.settings.token_encryption_key,
    )
    client.headers["X-CSRF-Token"] = str(body["csrf_token"])
    response = client.post("/api/integrations/github/connect")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "github_not_configured"


def test_llm_readiness_requires_session_and_reports_cached_status(client: TestClient, app) -> None:
    assert client.get("/api/integrations/llm/readiness").status_code == 401
    login(client)
    app.state.llm_readiness = FakeReadiness()
    response = client.get("/api/integrations/llm/readiness")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["available"] is True
    assert body["reason"] is None
    assert body["model"] == "deepseek-chat"


def test_llm_readiness_refresh_requires_csrf_and_runs_the_check(client: TestClient, app) -> None:
    assert client.post("/api/integrations/llm/readiness/refresh").status_code == 401
    body = login(client)
    app.state.llm_readiness = FakeReadiness()
    # Session present but no CSRF token on the request.
    assert client.post("/api/integrations/llm/readiness/refresh").status_code == 403
    client.headers["X-CSRF-Token"] = str(body["csrf_token"])
    response = client.post("/api/integrations/llm/readiness/refresh")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert app.state.llm_readiness.refresh_calls == 1


def test_production_local_auth_opt_in_sets_secure_cookie(integration_settings: Settings) -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        storage_root=integration_settings.storage_root,
        token_encryption_key=integration_settings.token_encryption_key,
        local_auth_enabled=True,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.post("/api/auth/local-login")
    assert response.status_code == 200
    assert "secure" in response.headers["set-cookie"].lower()


def test_production_refuses_local_login(integration_settings: Settings) -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        storage_root=integration_settings.storage_root,
        token_encryption_key=integration_settings.token_encryption_key,
        local_auth_enabled=False,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.post("/api/auth/local-login")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "identity_not_configured"
