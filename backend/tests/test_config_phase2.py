"""Phase 2 configuration defaults and validation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from code_factory.core.config import Settings


def test_open_source_local_identity_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.local_auth_effective is True
    assert settings.local_user_id == "local-user"
    assert settings.session_cookie_secure_effective is False


def test_production_disables_local_identity_by_default() -> None:
    settings = Settings(_env_file=None, app_env="production")
    assert settings.local_auth_effective is False
    assert settings.session_cookie_secure_effective is True


def test_atlassian_and_llm_urls() -> None:
    settings = Settings(_env_file=None)
    assert settings.atlassian_mcp_url == "https://mcp.atlassian.com/v2/mcp"
    assert settings.llm_chat_url == "https://api.deepseek.com/chat/completions"
    assert settings.llm_configured is True
    assert settings.atlassian_configured is True


def test_github_configured_defaults_to_rest() -> None:
    assert Settings(_env_file=None).github_configured is False
    rest = Settings(
        _env_file=None,
        github_client_id="id",
        github_client_secret="secret",
    )
    assert rest.github_metadata_mode == "rest"
    assert rest.github_configured is True


def test_github_mcp_mode_requires_mcp_url() -> None:
    without_url = Settings(
        _env_file=None,
        github_client_id="id",
        github_client_secret="secret",
        github_metadata_mode="mcp",
    )
    assert without_url.github_configured is False
    with_url = Settings(
        _env_file=None,
        github_client_id="id",
        github_client_secret="secret",
        github_metadata_mode="mcp",
        github_mcp_url="http://127.0.0.1:8082/mcp",
    )
    assert with_url.github_configured is True


def test_invalid_github_metadata_mode_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, github_metadata_mode="graphql")


def test_atlassian_mcp_requires_https() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, atlassian_mcp_base_uri="http://mcp.atlassian.com")


def test_invalid_timeouts_and_retries_are_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_timeout_seconds=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_max_retries=-1)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, session_idle_timeout_minutes=0)


def test_paths_must_start_with_slash() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, atlassian_mcp_endpoint="v2/mcp")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_chat_path="chat/completions")
