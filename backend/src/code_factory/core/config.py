"""Validated, environment-driven application settings."""

from pathlib import Path
from typing import Literal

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

    @field_validator("api_prefix")
    @classmethod
    def _validate_api_prefix(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("api_prefix must start with '/'.")
        return value.rstrip("/") or "/"

    @property
    def cors_origin_list(self) -> list[str]:
        """Return configured CORS origins as a clean list."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


def load_settings() -> Settings:
    """Load settings from the process environment and optional local ``.env``."""
    return Settings()
