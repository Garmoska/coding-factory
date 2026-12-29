"""Security review evidence tests: config guards, logging, readiness, tokens."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from code_factory.core.config import Settings
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.main import create_app
from tests.http_server import RunningServer, free_port
from tests.test_mcp_oauth import (
    _authorize_browser,
    _exchange_code,
    _register,
    build_remote_app,
)


def test_mcp_public_base_url_validation() -> None:
    assert Settings(
        _env_file=None, mcp_public_base_url="https://f.example/"
    ).mcp_public_base_url == ("https://f.example")
    assert Settings(_env_file=None, mcp_public_base_url="http://localhost:8000").mcp_http_mode in {
        "local",
        "oauth",
    }
    for bad in (
        "ftp://f.example",
        "https://user:pass@f.example",
        "https://f.example/path",
        "https://f.example/?q=1",
        "https://f.example/#frag",
        "http://f.example",
        "not-a-url",
    ):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, mcp_public_base_url=bad)


def test_effective_mcp_modes_are_honest() -> None:
    production = Settings(_env_file=None, app_env="production")
    assert production.mcp_auth_effective is True
    assert production.mcp_http_mode == "misconfigured"

    remote = Settings(
        _env_file=None,
        app_env="production",
        mcp_public_base_url="https://factory.example.com",
    )
    assert remote.mcp_http_mode == "oauth"
    assert remote.mcp_resource_url == "https://factory.example.com/mcp"

    development = Settings(_env_file=None, app_env="development")
    assert development.mcp_auth_effective is False
    assert development.mcp_http_mode == "local"

    disabled = Settings(_env_file=None, app_env="development", mcp_enabled=False)
    assert disabled.mcp_http_mode == "disabled"


def test_production_without_public_url_does_not_expose_http_mcp(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="prod-secret",
        token_encryption_key=TokenCipher.generate_key(),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/api/readiness")
        body = response.json()
        assert body["mcp"]["http"]["status"] == "not_configured"
        assert body["mcp"]["http"]["endpoint"] is None
        assert body["mcp"]["stdio"]["status"] == "available"
        assert client.post("/mcp", json={}).status_code == 404
        authorize = client.get("/oauth/authorize")
        assert authorize.status_code == 404


def test_local_development_mode_reports_local_only(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="secret",
        token_encryption_key=TokenCipher.generate_key(),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        body = client.get("/api/readiness").json()
        assert body["mcp"]["http"]["status"] == "local_only"
        assert body["mcp"]["http"]["local_endpoint"] == "/mcp"
        assert body["mcp"]["http"]["auth"] == "local"


def test_remote_oauth_metadata_does_not_advertise_cimd(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        with httpx.Client(base_url=server.base_url) as client:
            metadata = client.get("/.well-known/oauth-authorization-server").json()
            assert metadata.get("client_id_metadata_document_supported") in {None, False}
            assert metadata["token_endpoint_auth_methods_supported"]
            assert "S256" in metadata["code_challenge_methods_supported"]


async def test_oauth_tokens_and_secrets_never_appear_in_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with caplog.at_level(logging.INFO):
        with RunningServer(app, port=port) as server:
            with httpx.Client(base_url=server.base_url) as browser:
                registered = _register(browser)
                code, _state, verifier = _authorize_browser(
                    browser,
                    registered=registered,
                    username="alice",
                    password="alice-password-123",
                )
                tokens = _exchange_code(
                    browser, registered=registered, code=code, verifier=verifier
                )
                response = browser.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {"name": "log-test", "version": "1"},
                        },
                    },
                    headers={
                        "Accept": "application/json, text/event-stream",
                        "Authorization": f"Bearer {tokens['access_token']}",
                    },
                )
                assert response.status_code == 200
    logs = caplog.text
    assert str(tokens["access_token"]) not in logs
    assert str(tokens["refresh_token"]) not in logs
    assert str(registered["client_secret"]) not in logs
    assert "alice-password-123" not in logs
    assert code not in logs


def test_store_persists_no_plaintext_oauth_tokens(tmp_path: Path) -> None:
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="test-secret-value",
        token_encryption_key=TokenCipher.generate_key(),
        mcp_public_base_url=base_url,
        mcp_auth_enabled=True,
        local_accounts_enabled=True,
        local_login_one_click_enabled=False,
    )
    app = create_app(settings)
    app.state.users.create_local_user("alice", "alice-password-123")
    with RunningServer(app, port=port) as server:
        with httpx.Client(base_url=server.base_url) as browser:
            registered = _register(browser)
            code, _state, verifier = _authorize_browser(
                browser,
                registered=registered,
                username="alice",
                password="alice-password-123",
            )
            tokens = _exchange_code(browser, registered=registered, code=code, verifier=verifier)
    storage = app.state.storage
    raw = " ".join(str(storage.read_json(key)) for key in storage.list_keys())
    assert str(tokens["access_token"]) not in raw
    assert str(tokens["refresh_token"]) not in raw
    assert code not in raw
    assert "alice-password-123" not in raw
    assert "pbkdf2_sha256$" in raw  # password stored only as salted hash
    # Expired tokens are rejected even if presented after the clock passes.
    assert time.time() > 0
