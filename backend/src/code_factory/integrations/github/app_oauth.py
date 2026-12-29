"""GitHub App user authorization (browser OAuth web flow + refresh + revoke)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from ...core.config import Settings
from ..errors import (
    IntegrationNotConfigured,
    IntegrationReauthenticationRequired,
    IntegrationUnavailable,
    UpstreamError,
)
from ..oauth.pkce import new_state, new_verifier
from ..oauth.tokens import OAuthTokens
from .oauth import GitHubUser, PendingAuthorization

logger = logging.getLogger(__name__)


class GitHubAppOAuthService:
    """Per-user GitHub App authorization. Provider key: ``github_app``."""

    provider = "github_app"

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        self._http = http_client or httpx.AsyncClient(
            timeout=settings.github_request_timeout_seconds,
            follow_redirects=False,
        )

    @property
    def redirect_uri(self) -> str:
        return self._settings.github_app_redirect_uri

    def _credentials(self) -> tuple[str, str]:
        client_id = self._settings.github_app_client_id
        secret = self._settings.github_app_client_secret
        if not client_id or secret is None:
            raise IntegrationNotConfigured(
                "GitHub App is not configured. Set the GitHub App client ID and secret."
            )
        return client_id, secret.get_secret_value()

    def new_pending(self) -> PendingAuthorization:
        return PendingAuthorization(
            state=new_state(),
            code_verifier=new_verifier(),
            redirect_uri=self.redirect_uri,
            started_at=datetime.now(UTC),
        )

    @staticmethod
    def pending_from_dict(raw: dict[str, Any]) -> PendingAuthorization:
        return PendingAuthorization.from_dict(raw)

    def build_authorization_url(self, pending: PendingAuthorization) -> str:
        client_id, _ = self._credentials()
        params = {
            "client_id": client_id,
            "redirect_uri": pending.redirect_uri,
            "state": pending.state,
        }
        return f"{self._settings.github_app_authorize_url}?{urlencode(params, quote_via=quote)}"

    async def exchange_code(self, code: str, pending: PendingAuthorization) -> OAuthTokens:
        client_id, secret = self._credentials()
        return await self._token_request(
            {
                "client_id": client_id,
                "client_secret": secret,
                "code": code,
                "redirect_uri": pending.redirect_uri,
            },
            previous_refresh_token=None,
        )

    async def refresh(self, current: OAuthTokens) -> OAuthTokens:
        if not current.refresh_token:
            raise IntegrationReauthenticationRequired(
                "No GitHub App refresh token is available; reconnect to GitHub."
            )
        client_id, secret = self._credentials()
        return await self._token_request(
            {
                "client_id": client_id,
                "client_secret": secret,
                "grant_type": "refresh_token",
                "refresh_token": current.refresh_token,
            },
            previous_refresh_token=current.refresh_token,
        )

    async def fetch_user(self, access_token: str) -> GitHubUser:
        base = self._settings.github_app_api_base_url.rstrip("/")
        try:
            response = await self._http.get(
                f"{base}/user",
                headers={
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "code-factory",
                    "Authorization": f"Bearer {access_token}",
                },
            )
        except httpx.HTTPError as exc:
            raise IntegrationUnavailable("Could not reach GitHub.") from exc
        if response.status_code // 100 != 2:
            raise UpstreamError(f"GitHub user lookup failed: HTTP {response.status_code}.")
        try:
            body = response.json()
        except ValueError as exc:
            raise UpstreamError("GitHub user lookup returned invalid JSON.") from exc
        if not isinstance(body, dict):
            raise UpstreamError("GitHub user lookup returned an invalid object.")
        login = body.get("login")
        if not isinstance(login, str) or not login:
            raise UpstreamError("GitHub user lookup did not return a login.")
        return GitHubUser(
            id=int(body.get("id") or 0),
            login=login,
            name=body.get("name") if isinstance(body.get("name"), str) else None,
            avatar_url=(
                body.get("avatar_url") if isinstance(body.get("avatar_url"), str) else None
            ),
        )

    async def revoke(self, access_token: str) -> None:
        """Best-effort revocation of a GitHub App user access token."""
        try:
            client_id, secret = self._credentials()
        except IntegrationNotConfigured:
            return
        base = self._settings.github_app_api_base_url.rstrip("/")
        try:
            await self._http.request(
                "DELETE",
                f"{base}/applications/{quote(client_id, safe='')}/token",
                auth=(client_id, secret),
                json={"access_token": access_token},
                headers={
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "code-factory",
                },
            )
        except httpx.HTTPError:
            logger.warning("github_app_revoke_failed", extra={"context": {}})

    async def _token_request(
        self,
        data: dict[str, str],
        *,
        previous_refresh_token: str | None,
    ) -> OAuthTokens:
        try:
            response = await self._http.post(
                self._settings.github_app_token_url,
                data=data,
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise IntegrationUnavailable("Could not reach the GitHub token endpoint.") from exc
        if response.status_code // 100 != 2:
            raise UpstreamError(f"GitHub App token request failed: HTTP {response.status_code}.")
        try:
            body = response.json()
        except ValueError as exc:
            raise UpstreamError("GitHub App token response was not valid JSON.") from exc
        if not isinstance(body, dict):
            raise UpstreamError("GitHub App token response was not a JSON object.")
        if body.get("error"):
            error_value = str(body.get("error"))
            if data.get("grant_type") == "refresh_token" and error_value in {
                "invalid_grant",
                "bad_refresh_token",
            }:
                raise IntegrationReauthenticationRequired(
                    "The GitHub App refresh token is invalid or revoked; reconnect GitHub."
                )
            raise UpstreamError(f"GitHub rejected the token request ({error_value[:80]})")
        access_token = body.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise UpstreamError("GitHub App token response contained no access token.")
        refresh_token = body.get("refresh_token")
        if not isinstance(refresh_token, str) or not refresh_token:
            refresh_token = previous_refresh_token
        expires_in = body.get("expires_in")
        try:
            expires_seconds = int(expires_in) if expires_in is not None else None
        except (TypeError, ValueError):
            expires_seconds = None
        return OAuthTokens(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=(
                datetime.now(UTC) + timedelta(seconds=max(expires_seconds, 0))
                if expires_seconds is not None
                else None
            ),
            scope=body.get("scope") if isinstance(body.get("scope"), str) else None,
            token_type=str(body.get("token_type") or "bearer"),
        )
