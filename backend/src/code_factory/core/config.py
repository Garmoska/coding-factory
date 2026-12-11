"""Validated, environment-driven application settings."""

import shlex
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Code Factory backend settings.

    Values are read from ``CODE_FACTORY_``-prefixed environment variables or a
    local ``.env`` file. Defaults are safe for local development only.
    """

    model_config = SettingsConfigDict(
        env_prefix="CODE_FACTORY_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Code Factory"
    app_env: Literal["development", "test", "production"] = "development"
    api_prefix: str = "/api"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    storage_root: Path = Path("var/storage")
    cors_origins: str = "http://localhost:5173"
    secret_key: SecretStr | None = None

    # Identity and sessions (open-source default: local user).
    local_auth_enabled: bool | None = None
    local_user_id: str = "local-user"
    local_display_name: str | None = None
    session_cookie_name: str = "code_factory_session"
    session_idle_timeout_minutes: int = 60
    session_absolute_timeout_hours: int = 12
    session_cookie_secure: bool | None = None
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    session_cookie_domain: str | None = None

    # Per-user OAuth token encryption at rest.
    token_encryption_key: SecretStr | None = None
    token_encryption_key_version: int = 1

    # Atlassian Remote MCP.
    atlassian_site_url: str | None = None
    atlassian_mcp_base_uri: str = "https://mcp.atlassian.com"
    atlassian_mcp_endpoint: str = "/v2/mcp"
    atlassian_client_name: str = "Code Factory"
    atlassian_client_id: str | None = None
    atlassian_client_secret: SecretStr | None = None
    atlassian_redirect_uri: str = "http://127.0.0.1:8000/api/integrations/atlassian/callback"
    atlassian_scopes: str | None = None
    atlassian_cloud_id: str | None = None
    atlassian_request_timeout_seconds: float = 30.0
    atlassian_send_resource_indicator: bool = True
    atlassian_send_audience_and_prompt: bool = False

    # GitHub OAuth App + self-hosted Remote MCP.
    github_client_id: str | None = None
    github_client_secret: SecretStr | None = None
    github_redirect_uri: str = "http://127.0.0.1:8000/api/integrations/github/callback"
    github_scopes: str = "read:user public_repo"
    github_authorize_url: str = "https://github.com/login/oauth/authorize"
    github_token_url: str = "https://github.com/login/oauth/access_token"
    github_api_base_url: str = "https://api.github.com"
    github_metadata_mode: Literal["rest", "mcp"] = "rest"
    github_mcp_url: str | None = None
    github_mcp_read_only: bool = True
    github_request_timeout_seconds: float = 30.0

    # Execution infrastructure and Workspaces.
    workspace_root: Path = Path("var/workspaces")
    workspace_retention_days: int = 14
    git_executable: str = "git"
    git_clone_timeout_seconds: float = 300.0
    github_clone_base_url: str = "https://github.com"
    # Runtime-owned publication identity and Jira retry policy.
    git_commit_author_name: str = "Code Factory"
    git_commit_author_email: str = "code-factory@localhost"
    jira_publication_max_attempts: int = 3
    jira_publication_retry_delays_seconds: str = "2,4"
    # Semicolon-separated Jira status names that block a new Execution. The
    # launch reads the ticket status first and only proceeds when it is readable
    # and not in this list.
    jira_non_launchable_statuses: str = "In Review;Done"

    # OpenAI-compatible LLM provider (DeepSeek development default).
    llm_base_url: str = "https://api.deepseek.com"
    llm_chat_path: str = "/chat/completions"
    llm_model: str = "deepseek-chat"
    llm_api_key: SecretStr | None = None
    llm_auth_header: str = "Authorization"
    llm_auth_scheme: str = "Bearer"
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 3
    # DeepSeek's chat model defaults to 4096 completion tokens; 8192 prevents
    # long agent envelopes from being truncated mid-JSON.
    llm_max_tokens: int = 8192
    llm_verify_tls: bool = True
    llm_readiness_timeout_seconds: float = 10.0
    # Periodic system-level capability refresh. Defaults to enabled outside the
    # test environment; tests opt in explicitly with a fake provider.
    llm_capability_check_enabled: bool | None = None
    llm_readiness_refresh_seconds: float = 300.0
    # Empty string keeps the platform default trust store. A path selects a
    # corporate CA bundle for a self-hosted endpoint.
    llm_ca_bundle: str | None = None

    # Agent Registry, Tool Registry, and Runtime foundation (Phase 4).
    agents_root: Path = Path(__file__).resolve().parents[4] / ".claude" / "agents"
    agent_tool_timeout_seconds: float = 30.0
    agent_tool_max_result_chars: int = 20000
    # The Developer/Tester rounds receive the task text, repository profile,
    # and prior reports; a full specification plus codebase map alone can be
    # ~26k characters. 200k gives generous headroom for review/fix rounds
    # while staying inside the configured model's context window.
    agent_context_max_chars: int = 200000
    agent_runtime_max_tool_rounds: int = 8
    agent_workflow_max_review_attempts: int = 5
    agent_workflow_max_plan_revisions: int = 2
    planner_context_max_chars: int = 200000
    # User-supplied configuration values are written by the Backend only. The
    # request blocks an agent tool call until the user submits or it times out.
    configuration_request_timeout_seconds: float = 1800.0
    configuration_max_value_chars: int = 4096
    configuration_max_fields: int = 50
    # Semicolon-separated argv prefixes, e.g. "pytest;ruff check;npm test".
    # Empty disables the command tool.
    tool_command_allowlist: str = ""

    @field_validator("api_prefix")
    @classmethod
    def _validate_api_prefix(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("api_prefix must start with '/'.")
        return value.rstrip("/") or "/"

    @field_validator(
        "atlassian_request_timeout_seconds",
        "github_request_timeout_seconds",
        "git_clone_timeout_seconds",
        "llm_timeout_seconds",
        "llm_readiness_timeout_seconds",
        "llm_readiness_refresh_seconds",
        "agent_tool_timeout_seconds",
        "configuration_request_timeout_seconds",
    )
    @classmethod
    def _validate_positive_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("Timeouts must be positive.")
        return value

    @field_validator("llm_max_tokens")
    @classmethod
    def _validate_llm_max_tokens(cls, value: int) -> int:
        if not 1 <= value <= 65_536:
            raise ValueError("llm_max_tokens must be between 1 and 65536.")
        return value

    @field_validator("jira_publication_max_attempts")
    @classmethod
    def _validate_jira_attempts(cls, value: int) -> int:
        if not 1 <= value <= 5:
            raise ValueError("jira_publication_max_attempts must be between 1 and 5.")
        return value

    @field_validator("git_commit_author_name", "git_commit_author_email")
    @classmethod
    def _validate_commit_identity(cls, value: str) -> str:
        if not value.strip() or "\n" in value or "\r" in value:
            raise ValueError("The Git commit author name/email must be a non-empty single line.")
        return value.strip()

    @field_validator(
        "agent_tool_max_result_chars",
        "agent_context_max_chars",
        "agent_runtime_max_tool_rounds",
        "planner_context_max_chars",
        "configuration_max_value_chars",
        "configuration_max_fields",
    )
    @classmethod
    def _validate_positive_agent_limit(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("Agent limits must be positive.")
        return value

    @field_validator(
        "agent_workflow_max_review_attempts",
        "agent_workflow_max_plan_revisions",
    )
    @classmethod
    def _validate_workflow_limit(cls, value: int) -> int:
        if not 1 <= value <= 5:
            raise ValueError("Agent workflow limits must be between 1 and 5.")
        return value

    @field_validator("llm_base_url")
    @classmethod
    def _validate_llm_base_url(cls, value: str) -> str:
        if not value.strip():
            return value
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("llm_base_url must be an http(s) URL.")
        if parsed.username or parsed.password:
            raise ValueError("llm_base_url must not embed credentials.")
        return value.rstrip("/")

    @field_validator("workspace_retention_days")
    @classmethod
    def _validate_retention(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("workspace_retention_days must be positive.")
        return value

    @field_validator("github_clone_base_url")
    @classmethod
    def _validate_clone_base_url(cls, value: str) -> str:
        if not value.startswith(("https://", "http://")):
            raise ValueError("github_clone_base_url must be an http(s) URL.")
        return value.rstrip("/")

    @field_validator("session_idle_timeout_minutes", "session_absolute_timeout_hours")
    @classmethod
    def _validate_positive_session_timeout(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("Session timeouts must be positive.")
        return value

    @field_validator("llm_max_retries")
    @classmethod
    def _validate_retries(cls, value: int) -> int:
        if value < 0:
            raise ValueError("llm_max_retries must not be negative.")
        return value

    @field_validator("atlassian_mcp_base_uri")
    @classmethod
    def _validate_atlassian_mcp_base(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("atlassian_mcp_base_uri must use https://.")
        return value.rstrip("/")

    @field_validator("atlassian_mcp_endpoint")
    @classmethod
    def _validate_atlassian_mcp_endpoint(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("atlassian_mcp_endpoint must start with '/'.")
        return value

    @field_validator("llm_chat_path")
    @classmethod
    def _validate_llm_chat_path(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("llm_chat_path must start with '/'.")
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        """Return configured CORS origins as a clean list."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def local_auth_effective(self) -> bool:
        """Whether local identity is enabled for this environment."""
        if self.local_auth_enabled is not None:
            return self.local_auth_enabled
        return self.app_env != "production"

    @property
    def session_cookie_secure_effective(self) -> bool:
        """Whether the session cookie carries the Secure flag."""
        if self.session_cookie_secure is not None:
            return self.session_cookie_secure
        return self.app_env == "production"

    @property
    def atlassian_mcp_url(self) -> str:
        """Full Atlassian Remote MCP endpoint."""
        return f"{self.atlassian_mcp_base_uri}{self.atlassian_mcp_endpoint}"

    @property
    def llm_chat_url(self) -> str:
        """Full OpenAI-compatible chat-completions URL."""
        return f"{self.llm_base_url.rstrip('/')}{self.llm_chat_path}"

    @property
    def llm_configured(self) -> bool:
        """Whether an LLM endpoint and model are configured."""
        return bool(self.llm_base_url.strip() and self.llm_model.strip())

    @property
    def llm_capability_check_effective(self) -> bool:
        """Whether the periodic capability check runs.

        Tests are offline by default; an explicit value always wins.
        """
        if self.llm_capability_check_enabled is not None:
            return self.llm_capability_check_enabled
        return self.app_env != "test"

    @property
    def llm_tls_verify(self) -> bool | str:
        """httpx ``verify`` value: an optional corporate CA bundle or a bool."""
        return self.llm_ca_bundle or self.llm_verify_tls

    @property
    def jira_publication_delays(self) -> tuple[float, ...]:
        """Parsed, positive retry delays for Jira publication."""
        delays: list[float] = []
        for raw in self.jira_publication_retry_delays_seconds.split(","):
            raw = raw.strip()
            if not raw:
                continue
            try:
                value = float(raw)
            except ValueError:
                continue
            if value > 0:
                delays.append(value)
        return tuple(delays) or (2.0, 4.0)

    @property
    def jira_non_launchable_status_names(self) -> tuple[str, ...]:
        """Configured Jira status names that reject a new Execution."""
        return tuple(
            part.strip() for part in self.jira_non_launchable_statuses.split(";") if part.strip()
        )

    @property
    def jira_non_launchable_statuses_set(self) -> frozenset[str]:
        """Case-folded Jira status names that reject a new Execution."""
        return frozenset(name.casefold() for name in self.jira_non_launchable_status_names)

    @property
    def tool_command_prefixes(self) -> tuple[tuple[str, ...], ...]:
        """Parsed allowlist of argv prefixes for the command tool."""
        prefixes: list[tuple[str, ...]] = []
        for raw in self.tool_command_allowlist.split(";"):
            if not raw.strip():
                continue
            try:
                parts = tuple(shlex.split(raw))
            except ValueError:
                continue
            if parts:
                prefixes.append(parts)
        return tuple(prefixes)

    @property
    def atlassian_configured(self) -> bool:
        """Whether the Atlassian integration has enough configuration to connect."""
        return bool(self.atlassian_mcp_base_uri.strip() and self.atlassian_mcp_endpoint.strip())

    @property
    def github_configured(self) -> bool:
        """Whether GitHub OAuth and repository metadata access are configured."""
        if not (self.github_client_id and self.github_client_secret):
            return False
        if self.github_metadata_mode == "mcp":
            return bool(self.github_mcp_url)
        return bool(self.github_api_base_url.strip())


def load_settings() -> Settings:
    """Load settings from the process environment and optional local ``.env``."""
    return Settings()
