"""Phase 5 Stage 5: local/remote deployment, restart recovery, and readiness."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from code_factory.core.config import Settings
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.integrations.oauth.pkce import challenge_s256, new_verifier
from code_factory.integrations.oauth.tokens import OAuthTokens
from code_factory.main import create_app
from tests.fakes import (
    FakeCredentialProvider,
    FakeGitRunner,
    FakeJiraIssueDetails,
    FakeJiraIssueStatus,
    FakePlannerService,
    FakeReadiness,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _base_settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "storage_root": tmp_path / "storage",
        "workspace_root": tmp_path / "workspaces",
        "secret_key": "phase5-deploy-secret",
        "token_encryption_key": TokenCipher.generate_key(),
        "llm_capability_check_enabled": False,
    }
    values.update(overrides)
    return Settings(**values)


def _fake_app(settings: Settings):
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


def test_local_startup_works_without_remote_oauth(tmp_path: Path) -> None:
    settings = _base_settings(tmp_path, app_env="development")
    app = create_app(settings, git_runner=FakeGitRunner())
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        readiness = client.get("/api/readiness")
        assert readiness.status_code == 200
        body = readiness.json()
        assert body["status"] == "ready"
        assert body["identity"] == {"mode": "local", "status": "ok"}
        assert body["mcp"]["http"] == {
            "status": "local_only",
            "endpoint": None,
            "local_endpoint": "/mcp",
            "auth": "local",
        }
        assert body["mcp"]["stdio"]["status"] == "available"

        methods = client.get("/api/auth/methods").json()
        assert methods == {"local_login": True, "local_accounts": False}
        login = client.post("/api/auth/local-login")
        assert login.status_code == 200
        assert client.get("/api/auth/session").status_code == 200

        # Local mode does not mount remote OAuth authorization-server routes.
        assert client.get("/authorize").status_code == 404
        assert client.post("/token", data={}).status_code == 404
        assert client.post("/register", json={}).status_code == 404
        assert client.get("/.well-known/oauth-authorization-server").status_code == 404

    assert (tmp_path / "storage" / "meta" / "storage_schema.json").exists()


def test_production_readiness_reports_misconfiguration_honestly(tmp_path: Path) -> None:
    # Production defaults: local auth off, no public MCP URL.
    bare = create_app(
        _base_settings(tmp_path / "bare", app_env="production"), git_runner=FakeGitRunner()
    )
    with TestClient(bare) as client:
        response = client.get("/api/readiness")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "not_ready"
        assert body["identity"] == {"mode": "sso", "status": "not_configured"}
        assert body["mcp"]["http"]["status"] == "not_configured"
        assert body["checks"]["mcp_http"]["status"] == "not_configured"
        assert client.post("/mcp", json={}).status_code == 404

    # Local accounts configured without enabling local authentication.
    mismatch = create_app(
        _base_settings(
            tmp_path / "mismatch",
            app_env="production",
            local_accounts_enabled=True,
            local_login_one_click_enabled=False,
        ),
        git_runner=FakeGitRunner(),
    )
    with TestClient(mismatch) as client:
        response = client.get("/api/readiness")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "not_ready"
        assert body["identity"] == {"mode": "local", "status": "misconfigured"}
        assert body["mcp"]["http"]["status"] == "not_configured"


def test_remote_production_configuration_is_ready_and_serves_oauth_metadata(
    tmp_path: Path,
) -> None:
    settings = _base_settings(
        tmp_path,
        app_env="production",
        local_auth_enabled=True,
        local_accounts_enabled=True,
        local_login_one_click_enabled=False,
        mcp_public_base_url="https://factory.example.com",
        mcp_auth_enabled=True,
    )
    app = _fake_app(settings)
    app.state.users.create_local_user("alice", "alice-password-123")
    with TestClient(app, base_url="https://factory.example.com") as client:
        readiness = client.get("/api/readiness")
        assert readiness.status_code == 200, readiness.text
        body = readiness.json()
        assert body["status"] == "ready"
        assert body["identity"] == {"mode": "local", "status": "ok"}
        assert body["mcp"]["http"] == {
            "status": "configured",
            "endpoint": "https://factory.example.com/mcp",
            "local_endpoint": None,
            "auth": "oauth",
        }
        # Host/forwarded-header spoofing cannot change advertised URLs.
        spoofed = client.get(
            "/api/readiness",
            headers={"Host": "evil.example", "X-Forwarded-Host": "evil.example"},
        )
        assert spoofed.json()["mcp"]["http"]["endpoint"] == "https://factory.example.com/mcp"

        prm = client.get("/.well-known/oauth-protected-resource/mcp")
        assert prm.status_code == 200
        assert prm.json()["resource"] == "https://factory.example.com/mcp"
        metadata = client.get("/.well-known/oauth-authorization-server")
        assert metadata.status_code == 200
        assert metadata.json()["issuer"].rstrip("/") == "https://factory.example.com"
        assert metadata.json()["authorization_response_iss_parameter_supported"] is True

        challenge = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "phase5", "version": "1"},
                },
            },
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert challenge.status_code == 401
        assert (
            "https://factory.example.com/.well-known/oauth-protected-resource/mcp"
            in challenge.headers["www-authenticate"]
        )

        login = client.post(
            "/api/auth/account-login",
            json={"username": "alice", "password": "alice-password-123"},
            headers={"Origin": "https://factory.example.com", "X-Forwarded-Proto": "http"},
        )
        assert login.status_code == 200, login.text
        assert "Secure" in login.headers["set-cookie"]


def test_production_oauth_login_requires_local_auth_enabled(tmp_path: Path) -> None:
    settings = _base_settings(
        tmp_path,
        app_env="production",
        local_accounts_enabled=True,
        local_login_one_click_enabled=False,
        mcp_public_base_url="https://factory.example.com",
    )
    app = _fake_app(settings)
    app.state.users.create_local_user("alice", "alice-password-123")
    with TestClient(app, base_url="https://factory.example.com") as client:
        assert client.get("/api/readiness").status_code == 503
        registered = client.post(
            "/register",
            json={
                "client_name": "Harness",
                "redirect_uris": ["http://127.0.0.1:9999/callback"],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "scope": "mcp:tools",
            },
        )
        assert registered.status_code == 201, registered.text
        authorize = client.get(
            "/authorize",
            follow_redirects=False,
            params={
                "response_type": "code",
                "client_id": registered.json()["client_id"],
                "redirect_uri": "http://127.0.0.1:9999/callback",
                "state": "s",
                "code_challenge": challenge_s256(new_verifier()),
                "code_challenge_method": "S256",
                "scope": "mcp:tools",
                "resource": "https://factory.example.com/mcp",
            },
        )
        assert authorize.status_code == 302
        request_id = authorize.headers["location"].split("request_id=", 1)[1]
        # Local authentication is disabled, so the OAuth login page refuses
        # even a correct local-account password and never sets a session.
        response = client.post(
            "/oauth/authorize/login",
            data={"request_id": request_id, "username": "alice", "password": "alice-password-123"},
        )
        assert response.status_code == 200
        assert "not enabled" in response.text
        assert "code_factory_session" not in response.headers.get("set-cookie", "")


def test_restart_recovery_marks_running_interrupted_and_preserves_state(tmp_path: Path) -> None:
    settings = _base_settings(tmp_path)
    app1 = _fake_app(settings)
    with TestClient(app1) as client:
        login = client.post("/api/auth/local-login").json()
        launched = client.post(
            "/api/executions",
            json={"jira_issue_key": "ABC-1", "repository": {"owner": "org", "name": "repo"}},
            headers={"X-CSRF-Token": login["csrf_token"]},
        )
        assert launched.status_code == 201, launched.text
        execution_id = launched.json()["execution_id"]
        assert launched.json()["status"] == "Running"
        app1.state.tokens.set(
            "github", "local-user", OAuthTokens(access_token="persisted-token", expires_at=None)
        )
        schema_doc = app1.state.storage.read_json("meta/storage_schema")
        applied_at = schema_doc["applied_at"]

    # A new process starts against the same storage.
    app2 = _fake_app(settings)
    with TestClient(app2) as client:
        assert app2.state.storage.read_json("meta/storage_schema")["applied_at"] == applied_at
        assert app2.state.tokens.get("github", "local-user").access_token == "persisted-token"

        login = client.post("/api/auth/local-login").json()
        record = client.get(f"/api/executions/{execution_id}").json()
        assert record["status"] == "Interrupted"
        assert record["error"]["code"] == "server_restart"
        history = client.get(f"/api/executions/{execution_id}/history").json()
        assert any(
            event["event_type"] == "status_changed"
            and event["details"].get("reason") == "server_restart"
            for event in history["events"]
        )
        # Recovery never duplicates or auto-resumes unfinished Executions.
        records = client.get("/api/executions").json()["executions"]
        assert [item["execution_id"] for item in records] == [execution_id]
        assert client.get("/api/worker").json() == {"status": "idle"}

        # The Worker is free for a new Execution after recovery.
        launched_again = client.post(
            "/api/executions",
            json={"jira_issue_key": "ABC-2", "repository": {"owner": "org", "name": "repo"}},
            headers={"X-CSRF-Token": login["csrf_token"]},
        )
        assert launched_again.status_code == 201
        assert launched_again.json()["status"] == "Running"
        client.post(
            f"/api/executions/{launched_again.json()['execution_id']}/cancel",
            headers={"X-CSRF-Token": login["csrf_token"]},
        )


def test_deployment_artifacts_security_and_proxy_routing_static_checks() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    backend = compose["services"]["backend"]
    frontend = compose["services"]["frontend"]
    assert not backend.get("ports"), "backend port must not be published"
    assert backend.get("env_file") == [".env"]
    assert any(volume.startswith("code_factory_storage:") for volume in backend["volumes"])
    assert any(volume.startswith("code_factory_workspaces:") for volume in backend["volumes"])
    assert all(str(port).startswith("127.0.0.1:") for port in frontend["ports"])
    compose_text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "BEGIN PRIVATE KEY" not in compose_text
    assert not re.search(r"sk-[A-Za-z0-9]{20,}", compose_text)

    dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "USER factory" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "BEGIN PRIVATE KEY" not in dockerfile

    nginx = (REPO_ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    for required in (
        "location /api/",
        "location = /mcp",
        "location /oauth/",
        "location ~ ^/(authorize|token|register|revoke)$",
        "location /.well-known/",
        "proxy_buffering off",
        "proxy_read_timeout 3600s",
        "client_max_body_size",
        "Content-Security-Policy",
        "X-Frame-Options DENY",
        "Referrer-Policy no-referrer",
        "X-Content-Type-Options nosniff",
        "Permissions-Policy",
    ):
        assert required in nginx, required
    root_env = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "CODE_FACTORY_LOCAL_AUTH_ENABLED=true" in root_env
    assert "CODE_FACTORY_LOCAL_ACCOUNTS_ENABLED=true" in root_env
    assert "CODE_FACTORY_SESSION_COOKIE_SECURE=true" in root_env
    assert "CODE_FACTORY_MCP_AUTH_ENABLED=true" in root_env

    remote_docs = (REPO_ROOT / "docs" / "mcp" / "REMOTE_DEPLOYMENT.md").read_text(encoding="utf-8")
    assert "CODE_FACTORY_LOCAL_AUTH_ENABLED=true" in remote_docs
    for path in (
        "/api/",
        "/mcp",
        "/oauth/",
        "/authorize",
        "/token",
        "/register",
        "/revoke",
        "/.well-known/",
    ):
        assert path in remote_docs
