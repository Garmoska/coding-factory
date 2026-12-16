"""Shared test fixtures."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from code_factory.core.config import Settings
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.main import create_app


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        secret_key="test-secret-value",
        token_encryption_key=TokenCipher.generate_key(),
    )


@pytest.fixture
def integration_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        secret_key="test-secret-value",
        token_encryption_key=TokenCipher.generate_key(),
        github_client_id="test-client-id",
        github_client_secret="test-client-secret",
        github_mcp_url="http://127.0.0.1:8082/mcp",
        atlassian_site_url="https://example.atlassian.net",
    )


@pytest.fixture
def app(settings: Settings):
    return create_app(settings)


@pytest.fixture
def client(app) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def integration_app(integration_settings: Settings):
    return create_app(integration_settings)


@pytest.fixture
def integration_client(integration_app) -> Iterator[TestClient]:
    with TestClient(integration_app) as test_client:
        yield test_client
