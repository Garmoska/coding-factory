"""GitHub OAuth App flow (PKCE, state, token exchange, user lookup)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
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
from ..oauth.pkce import challenge_s256, new_state, new_verifier
from ..oauth.tokens import OAuthTokens

logger = logging.getLogger(__name__)

_MAX_ERROR_DETAIL = 200


@dataclass(frozen=True)
class GitHubUser:
    id: int
    login: str
    name: str | None = None
    avatar_url: str | None = None

    @property
    def display_name(self) -> str:
        return self.name.strip() if self.name and self.name.strip() else self.login

    @property
    def no_reply_email(self) -> str:
        return f"{self.id}+{self.login}@users.noreply.github.com"


@dataclass(frozen=True)
class PendingAuthorization:
    state: str
    code_verifier: str
    redirect_uri: str
    started_at: datetime

    def to_dict(self) -> dict[str, str]:
        return {
            "state": self.state,
            "code_verifier": self.code_verifier,
            "redirect_uri": self.redirect_uri,
            "started_at": self.started_at.astimezone(UTC).isoformat(),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PendingAuthorization:
        started = datetime.fromisoformat(str(raw["started_at"]))
        if started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        else:
            started = started.astimezone(UTC)
        return cls(
            state=str(raw["state"]),
            code_verifier=str(raw["code_verifier"]),
            redirect_uri=str(raw["redirect_uri"]),
            started_at=started,
        )

    def __repr__(self) -> str:
        return (
            f"PendingAuthorization(state=<redacted>, code_verifier=<redacted>, "
            f"redirect_uri={self.redirect_uri!r}, started_at={self.started_at!r})"
        )


class GitHubOAuthService:
    """Per-user GitHub OAuth App authorization."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._http = http_client or httpx.AsyncClient(
            timeout=settings.github_request_timeout_seconds,
            follow_redirects=False,
        )

    @property
    def redirect_uri(self) -> str:
        return self._settings.github_redirect_uri

    def _require_configuration(self) -> tuple[str, str]:
        client_id = self._settings.github_client_id
        secret = self._settings.github_client_secret
        if not client_id or secret is None:
            raise IntegrationNotConfigured(
                "GitHub OAuth is not configured. Set CODE_FACTORY_GITHUB_CLIENT_ID and "
                "CODE_FACTORY_GITHUB_CLIENT_SECRET."
            )
        return client_id, secret.get_secret_value()

    def new_pending(self) -> PendingAuthorization:
        return PendingAuthorization(
            state=new_state(),
            code_verifier=new_verifier(),
            redirect_uri=self.redirect_uri,
            started_at=datetime.now(UTC),
        )

    def build_authorization_url(self, pending: PendingAuthorization) -> str:
        client_id, _ = self._require_configuration()
        params: dict[str, str] = {
            "client_id": client_id,
            "redirect_uri": pending.redirect_uri,
            "state": pending.state,
            "code_challenge": challenge_s256(pending.code_verifier),
            "code_challenge_method": "S256",
        }
        if self._settings.github_scopes.strip():
            params["scope"] = self._settings.github_scopes.strip()
        return f"{self._settings.github_authorize_url}?{self._form(params)}"

    async def exchange_code(self, code: str, pending: PendingAuthorization) -> OAuthTokens:
        client_id, secret = self._require_configuration()
        data = {
            "client_id": client_id,
            "client_secret": secret,
            "code": code,
            "redirect_uri": pending.redirect_uri,
            "code_verifier": pending.code_verifier,
        }
        return await self._token_request(data)

    async def refresh(self, current: OAuthTokens) -> OAuthTokens:
        if not current.refresh_token:
            raise IntegrationReauthenticationRequired(
                "No GitHub refresh token is available; reconnect to GitHub."
            )
        client_id, secret = self._require_configuration()
        data = {
            "client_id": client_id,
            "client_secret": secret,
            "grant_type": "refresh_token",
            "refresh_token": current.refresh_token,
        }
        return await self._token_request(data, previous_refresh_token=current.refresh_token)

    async def fetch_user(self, access_token: str) -> GitHubUser:
        try:
            response = await self._http.get(
                f"{self._settings.github_api_base_url.rstrip('/')}/user",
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
            avatar_url=body.get("avatar_url") if isinstance(body.get("avatar_url"), str) else None,
        )

    async def _token_request(
        self,
        data: dict[str, str],
        *,
        previous_refresh_token: str | None = None,
    ) -> OAuthTokens:
        try:
            response = await self._http.post(
                self._settings.github_token_url,
                data=data,
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise IntegrationUnavailable("Could not reach the GitHub token endpoint.") from exc
        if response.status_code // 100 != 2:
            error_value = self._error_value(response)
            if data.get("grant_type") == "refresh_token" and error_value in {
                "invalid_grant",
                "bad_refresh_token",
            }:
                raise IntegrationReauthenticationRequired(
                    "The GitHub refresh token is invalid or revoked; reconnect to GitHub."
                )
            raise UpstreamError(
                f"GitHub token request failed: HTTP {response.status_code}"
                + self._error_code(response)
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise UpstreamError("GitHub token response was not valid JSON.") from exc
        if not isinstance(body, dict):
            raise UpstreamError("GitHub token response was not a JSON object.")
        if body.get("error"):
            error_value = body.get("error")
            if data.get("grant_type") == "refresh_token" and error_value in {
                "invalid_grant",
                "bad_refresh_token",
            }:
                raise IntegrationReauthenticationRequired(
                    "The GitHub refresh token is invalid or revoked; reconnect to GitHub."
                )
            description = body.get("error_description")
            message = f"GitHub rejected the token request ({body['error']})"
            if isinstance(description, str) and description:
                message += f": {description[:_MAX_ERROR_DETAIL]}"
            raise UpstreamError(message)
        access_token = body.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise UpstreamError("GitHub token response contained no access token.")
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
                datetime.now(UTC) + _seconds(expires_seconds)
                if expires_seconds is not None
                else None
            ),
            scope=body.get("scope") if isinstance(body.get("scope"), str) else None,
            token_type=str(body.get("token_type") or "bearer"),
        )

    def _error_value(self, response: httpx.Response) -> str | None:
        try:
            body = response.json()
        except ValueError:
            return None
        if not isinstance(body, dict):
            return None
        error = body.get("error")
        return error if isinstance(error, str) and error else None

    def _error_code(self, response: httpx.Response) -> str:
        error = self._error_value(response)
        return f" ({error})" if error else ""

    @staticmethod
    def _form(params: dict[str, str]) -> str:
        return urlencode(params, quote_via=quote)


def _seconds(value: int) -> Any:
    from datetime import timedelta

    return timedelta(seconds=max(value, 0))
