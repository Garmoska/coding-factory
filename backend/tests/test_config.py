"""Configuration loading and validation tests."""

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from code_factory.core.config import Settings


def test_defaults_are_safe_for_development() -> None:
    settings = Settings(_env_file=None)
    assert settings.app_env == "development"
    assert settings.api_prefix == "/api"
    assert settings.log_level == "INFO"
    assert settings.secret_key is None


def test_default_oauth_redirect_uris_use_canonical_localhost() -> None:
    settings = Settings(_env_file=None)
    assert (
        settings.atlassian_redirect_uri
        == "http://localhost:8000/api/integrations/atlassian/callback"
    )
    assert settings.github_redirect_uri == "http://localhost:8000/api/integrations/github/callback"


def test_invalid_log_level_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, log_level="verbose")


def test_default_llm_max_tokens_is_8192() -> None:
    assert Settings(_env_file=None).llm_max_tokens == 8192


def test_context_limits_keep_generous_headroom() -> None:
    settings = Settings(_env_file=None)
    assert settings.agent_context_max_chars == 200_000
    assert settings.planner_context_max_chars == 200_000


def test_default_non_launchable_jira_statuses() -> None:
    assert Settings(_env_file=None).jira_non_launchable_statuses_set == frozenset(
        {"in review", "done"}
    )


def test_non_launchable_jira_statuses_are_parsed_and_case_folded() -> None:
    settings = Settings(
        _env_file=None,
        jira_non_launchable_statuses="Blocked ; On Hold;",
    )
    assert settings.jira_non_launchable_statuses_set == frozenset({"blocked", "on hold"})


def test_llm_max_tokens_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_max_tokens=0)


def test_api_prefix_requires_leading_slash() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, api_prefix="api")


def test_api_prefix_is_normalized() -> None:
    assert Settings(_env_file=None, api_prefix="/api/").api_prefix == "/api"


def test_cors_origins_are_split() -> None:
    settings = Settings(_env_file=None, cors_origins="http://a.test, http://b.test")
    assert settings.cors_origin_list == ["http://a.test", "http://b.test"]


def test_secret_key_is_masked_in_representation() -> None:
    settings = Settings(_env_file=None, secret_key="super-secret")
    assert isinstance(settings.secret_key, SecretStr)
    assert "super-secret" not in repr(settings)
    assert settings.secret_key.get_secret_value() == "super-secret"


def test_environment_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODE_FACTORY_LOG_LEVEL", "DEBUG")
    assert Settings(_env_file=None).log_level == "DEBUG"


def test_storage_root_is_path(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, storage_root=tmp_path / "data")
    assert isinstance(settings.storage_root, Path)
