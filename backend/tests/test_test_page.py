"""Development integration test page tests."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from code_factory.core.config import Settings
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.main import create_app


def test_test_page_is_served_in_development(client: TestClient) -> None:
    response = client.get("/test")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Integration Test Page" in response.text
    assert "Connect Atlassian" in response.text
    assert "Connect GitHub" in response.text
    assert "Local login" in response.text
    assert "access token" in response.text
    assert "http://localhost:8000/test" in response.text


def test_test_page_is_not_served_in_production(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        storage_root=tmp_path / "storage",
        token_encryption_key=TokenCipher.generate_key(),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/test")
    assert response.status_code == 404
