"""Shared GitHub adapter behavior (configuration, status, token refresh)."""

from __future__ import annotations

from ...core.config import Settings
from ..errors import (
    IntegrationError,
    IntegrationNotConfigured,
    IntegrationNotConnected,
    IntegrationReauthenticationRequired,
    IntegrationUnavailable,
)
from ..models import RepositoryInfo, RepositoryListResult
from ..oauth.token_store import TokenStore
from .oauth import GitHubOAuthService


class GitHubAdapterBase:
    """Common per-user GitHub credential handling for REST and MCP adapters."""

    provider = "github"

    def __init__(
        self,
        settings: Settings,
        oauth: GitHubOAuthService,
        tokens: TokenStore,
    ) -> None:
        self._settings = settings
        self._oauth = oauth
        self._tokens = tokens

    def is_configured(self) -> bool:
        return bool(self._settings.github_client_id and self._settings.github_client_secret)

    async def status(self, user_key: str) -> str:
        if not self.is_configured():
            return "not_configured"
        try:
            tokens = self._tokens.get(self.provider, user_key)
        except IntegrationError:
            return "unavailable"
        if tokens is None:
            return "not_connected"
        if tokens.is_expired() and not tokens.refresh_token:
            return "reauth_required"
        return "connected"

    def disconnect(self, user_key: str) -> None:
        self._tokens.delete(self.provider, user_key)

    async def list_repositories(
        self, user_key: str, query: str | None = None
    ) -> RepositoryListResult:
        raise NotImplementedError

    async def get_repository(self, user_key: str, owner: str, repo: str) -> RepositoryInfo:
        raise NotImplementedError

    async def access_token(self, user_key: str) -> str:
        """Return a valid per-user token for Runtime Git System Operations.

        Never call this from an agent tool; the value is passed only to the
        backend Git CLI environment.
        """
        return await self._access_token(user_key)

    async def _access_token(self, user_key: str) -> str:
        if not self.is_configured():
            raise IntegrationNotConfigured(
                "GitHub is not configured. Set the OAuth client and metadata mode."
            )
        try:
            tokens = self._tokens.get(self.provider, user_key)
        except IntegrationError as exc:
            raise IntegrationUnavailable(
                "GitHub credentials are unavailable; reconnect to GitHub."
            ) from exc
        if tokens is None:
            raise IntegrationNotConnected("Not connected to GitHub. Connect first.")
        if not tokens.is_expired():
            return tokens.access_token
        if not tokens.refresh_token:
            raise IntegrationReauthenticationRequired(
                "The GitHub token expired; reconnect to GitHub."
            )
        try:
            refreshed = await self._oauth.refresh(tokens)
        except IntegrationReauthenticationRequired:
            self._tokens.delete(self.provider, user_key)
            raise
        except IntegrationError as exc:
            raise IntegrationUnavailable(
                "GitHub token refresh failed temporarily; try again later."
            ) from exc
        self._tokens.set(self.provider, user_key, refreshed)
        return refreshed.access_token
