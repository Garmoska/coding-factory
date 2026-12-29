"""Atlassian OAuth 2.0 3LO (authorization code) for per-user Jira access.

Implements the three-legged OAuth flow against Atlassian Cloud:
authorization URL with state, code exchange with client credentials, rotating
refresh tokens, accessible-resource discovery, and best-effort revocation.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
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
from ..oauth.pkce import new_state
from ..oauth.tokens import OAuthTokens

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PendingAuthorization3LO:
    state: str
    redirect_uri: str
    started_at: datetime

    def to_dict(self) -> dict[str, str]:
        return {
            "state": self.state,
            "redirect_uri": self.redirect_uri,
            "started_at": self.started_at.astimezone(UTC).isoformat(),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PendingAuthorization3LO:
        started = datetime.fromisoformat(str(raw["started_at"]))
        if started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        else:
            started = started.astimezone(UTC)
        return cls(
            state=str(raw["state"]),
            redirect_uri=str(raw["redirect_uri"]),
            started_at=started,
        )

    def __repr__(self) -> str:
        return (
            f"PendingAuthorization3LO(state=<redacted>, "
            f"redirect_uri={self.redirect_uri!r}, started_at={self.started_at!r})"
        )


@dataclass(frozen=True)
class AtlassianSite:
    cloud_id: str
    url: str
    name: str
    scopes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "cloud_id": self.cloud_id,
            "url": self.url,
            "name": self.name,
            "scopes": list(self.scopes),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AtlassianSite:
        scopes = raw.get("scopes")
        return cls(
            cloud_id=str(raw["cloud_id"]),
            url=str(raw.get("url") or ""),
            name=str(raw.get("name") or raw.get("url") or raw["cloud_id"]),
            scopes=tuple(str(scope) for scope in (scopes if isinstance(scopes, list) else ())),
        )


class Atlassian3LOAuthService:
    """Per-user Atlassian 3LO client. Provider key: ``atlassian_3lo``."""

    provider = "atlassian_3lo"

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        self._http = http_client or httpx.AsyncClient(
            timeout=settings.atlassian_request_timeout_seconds,
            follow_redirects=False,
        )

    @property
    def redirect_uri(self) -> str:
        return self._settings.atlassian_3lo_redirect_uri

    def _credentials(self) -> tuple[str, str]:
        client_id = self._settings.atlassian_3lo_client_id
        secret = self._settings.atlassian_3lo_client_secret
        if not client_id or secret is None:
            raise IntegrationNotConfigured(
                "Atlassian 3LO is not configured. Set CODE_FACTORY_ATLASSIAN_3LO_CLIENT_ID "
                "and CODE_FACTORY_ATLASSIAN_3LO_CLIENT_SECRET."
            )
        return client_id, secret.get_secret_value()

    def new_pending(self) -> PendingAuthorization3LO:
        return PendingAuthorization3LO(
            state=new_state(),
            redirect_uri=self.redirect_uri,
            started_at=datetime.now(UTC),
        )

    @staticmethod
    def pending_from_dict(raw: dict[str, Any]) -> PendingAuthorization3LO:
        return PendingAuthorization3LO.from_dict(raw)

    async def build_authorization_url(self, pending: PendingAuthorization3LO) -> str:
        client_id, _ = self._credentials()
        scopes = self._settings.atlassian_3lo_scopes.strip()
        params: dict[str, str] = {
            "audience": "api.atlassian.com",
            "client_id": client_id,
            "scope": scopes,
            "redirect_uri": pending.redirect_uri,
            "state": pending.state,
            "response_type": "code",
            "prompt": "consent",
        }
        form = urlencode(params, quote_via=quote)
        return f"{self._settings.atlassian_3lo_authorize_url}?{form}"

    async def exchange_code(self, code: str, pending: PendingAuthorization3LO) -> OAuthTokens:
        client_id, secret = self._credentials()
        return await self._token_request(
            {
                "grant_type": "authorization_code",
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
                "No Atlassian refresh token is available; reconnect to Atlassian."
            )
        client_id, secret = self._credentials()
        return await self._token_request(
            {
                "grant_type": "refresh_token",
                "client_id": client_id,
                "client_secret": secret,
                "refresh_token": current.refresh_token,
            },
            previous_refresh_token=current.refresh_token,
        )

    async def accessible_resources(self, access_token: str) -> list[AtlassianSite]:
        try:
            response = await self._http.get(
                self._settings.atlassian_3lo_accessible_resources_url,
                headers={
                    "Accept": "application/json",
                    "Authorization": f"Bearer {access_token}",
                    "User-Agent": "code-factory",
                },
            )
        except httpx.HTTPError as exc:
            raise IntegrationUnavailable("Could not reach Atlassian accessible resources.") from exc
        if response.status_code == 401:
            raise IntegrationReauthenticationRequired(
                "Atlassian rejected the token; reconnect to Atlassian."
            )
        if response.status_code // 100 != 2:
            raise UpstreamError(
                f"Atlassian accessible resources failed: HTTP {response.status_code}."
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamError("Atlassian accessible resources returned invalid JSON.") from exc
        if not isinstance(payload, list):
            raise UpstreamError("Atlassian accessible resources returned an invalid list.")
        sites: list[AtlassianSite] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            cloud_id = item.get("id")
            url = item.get("url")
            name = item.get("name")
            if not isinstance(cloud_id, str) or not cloud_id:
                continue
            if not isinstance(url, str) or not url:
                continue
            scopes = item.get("scopes")
            sites.append(
                AtlassianSite(
                    cloud_id=cloud_id,
                    url=url.rstrip("/"),
                    name=name if isinstance(name, str) and name else url,
                    scopes=tuple(str(s) for s in (scopes if isinstance(scopes, list) else ())),
                )
            )
        return sites

    async def revoke(self, token_value: str) -> None:
        """Best-effort token revocation at Atlassian."""
        try:
            client_id, _ = self._credentials()
        except IntegrationNotConfigured:
            return
        try:
            await self._http.post(
                self._settings.atlassian_3lo_revoke_url,
                json={"client_id": client_id, "token": token_value},
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError:
            logger.warning("atlassian_3lo_revoke_failed", extra={"context": {}})

    async def _token_request(
        self,
        data: dict[str, str],
        *,
        previous_refresh_token: str | None,
    ) -> OAuthTokens:
        try:
            response = await self._http.post(
                self._settings.atlassian_3lo_token_url,
                json=data,
                headers={"Accept": "application/json", "Content-Type": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise IntegrationUnavailable("Could not reach Atlassian token endpoint.") from exc
        if response.status_code // 100 != 2:
            error_value = self._error_value(response)
            if data.get("grant_type") == "refresh_token" and error_value in {
                "invalid_grant",
                "invalid_token",
            }:
                raise IntegrationReauthenticationRequired(
                    "The Atlassian refresh token is invalid or revoked; reconnect to Atlassian."
                )
            raise UpstreamError(
                f"Atlassian token request failed: HTTP {response.status_code}"
                + (f" ({error_value})" if error_value else "")
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise UpstreamError("Atlassian token response was not valid JSON.") from exc
        if not isinstance(body, dict):
            raise UpstreamError("Atlassian token response was not a JSON object.")
        access_token = body.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise UpstreamError("Atlassian token response contained no access token.")
        refresh_token = body.get("refresh_token")
        if not isinstance(refresh_token, str) or not refresh_token:
            refresh_token = previous_refresh_token
        try:
            expires_seconds = int(body.get("expires_in", 3600))
        except (TypeError, ValueError):
            expires_seconds = 3600
        scope = body.get("scope")
        return OAuthTokens(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=datetime.now(UTC) + timedelta(seconds=max(expires_seconds, 0)),
            scope=scope if isinstance(scope, str) else self._settings.atlassian_3lo_scopes,
            token_type=str(body.get("token_type") or "Bearer"),
        )

    @staticmethod
    def _error_value(response: httpx.Response) -> str | None:
        try:
            body = response.json()
        except ValueError:
            return None
        if not isinstance(body, dict):
            return None
        error = body.get("error")
        return error if isinstance(error, str) and error else None
