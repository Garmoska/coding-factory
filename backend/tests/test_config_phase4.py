"""Phase 4 configuration defaults and validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from code_factory.core.config import Settings


def test_agents_root_defaults_to_repository_claude_agents() -> None:
    repository_root = Path(__file__).resolve().parents[2]
    settings = Settings(_env_file=None)
    assert settings.agents_root == repository_root / ".claude" / "agents"


def test_capability_check_is_enabled_outside_tests_and_overridable() -> None:
    assert Settings(_env_file=None, app_env="development").llm_capability_check_effective is True
    assert Settings(_env_file=None, app_env="test").llm_capability_check_effective is False
    assert (
        Settings(
            _env_file=None, app_env="test", llm_capability_check_enabled=True
        ).llm_capability_check_effective
        is True
    )
    assert (
        Settings(
            _env_file=None, app_env="development", llm_capability_check_enabled=False
        ).llm_capability_check_effective
        is False
    )


def test_tls_verify_accepts_a_corporate_ca_bundle() -> None:
    assert Settings(_env_file=None).llm_tls_verify is True
    configured = Settings(_env_file=None, llm_ca_bundle="C:/certs/corporate-ca.pem")
    assert configured.llm_tls_verify == "C:/certs/corporate-ca.pem"


def test_command_allowlist_parses_argv_prefixes() -> None:
    settings = Settings(
        _env_file=None,
        tool_command_allowlist="pytest;ruff check;npm run build;;",
    )
    assert settings.tool_command_prefixes == (
        ("pytest",),
        ("ruff", "check"),
        ("npm", "run", "build"),
    )
    assert Settings(_env_file=None).tool_command_prefixes == ()


def test_llm_base_url_must_be_http_and_credential_free() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_base_url="ftp://example.test")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_base_url="https://user:pass@example.test")


def test_agent_limits_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, agent_context_max_chars=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, agent_runtime_max_tool_rounds=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, agent_runtime_max_tool_calls=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, agent_runtime_max_tool_calls_per_round=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_readiness_refresh_seconds=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, planner_context_max_chars=0)


def test_planner_context_default() -> None:
    assert Settings(_env_file=None).planner_context_max_chars == 200_000


def test_agent_tool_call_budget_default() -> None:
    assert Settings(_env_file=None).agent_runtime_max_tool_calls == 96
