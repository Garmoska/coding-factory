"""Atlassian Remote MCP OAuth 2.1 (metadata discovery, DCR, PKCE, refresh)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode, urlparse

import httpx

from ...core.config import Settings
from ...storage.base import StorageBackend, StorageError, StorageNotFoundError
from ..errors import (
    IntegrationReauthenticationRequired,
    IntegrationUnavailable,
    UpstreamError,
)
from ..oauth.pkce import challenge_s256, new_state, new_verifier
from ..oauth.tokens import OAuthTokens

logger = logging.getLogger(__name__)

_RESOURCE_METADATA = re.compile(r'resource_metadata="([^"]+)"')
_MAX_ERROR_DETAIL = 200
_REFRESH_INVALID_ERRORS = frozenset({"invalid_grant", "invalid_token", "unauthorized_client"})


class OAuthClientRegistry:
    """Persist public DCR client IDs per redirect URI across processes.

    Atlassian binds refresh tokens to the dynamically registered client that
    authorized them. Registering a fresh client after a process restart makes
    the stored refresh token invalid (``unauthorized_client``), so the public
    ``client_id`` is remembered per redirect URI. Only the client ID and the
    redirect URI are stored; no secret or token is persisted here.
    """

    storage_key = "integrations/atlassian/oauth_clients"

    def __init__(self, storage: StorageBackend | None = None) -> None:
        self._storage = storage

    def _empty(self) -> dict[str, Any]:
        return {"clients": {}, "last_redirect_uri": None}

    def _load(self) -> dict[str, Any]:
        if self._storage is None:
            return self._empty()
        try:
            raw = self._storage.read_json(self.storage_key)
        except StorageNotFoundError:
            return self._empty()
        except StorageError as exc:
            logger.warning(
                "atlassian_oauth_client_registry_load_failed",
                extra={"context": {"reason": type(exc).__name__}},
            )
            return self._empty()
        if not isinstance(raw, dict):
            return self._empty()
        stored_clients = raw.get("clients")
        clients: dict[str, str] = {}
        if isinstance(stored_clients, dict):
            for redirect_uri, client_id in stored_clients.items():
                if (
                    isinstance(redirect_uri, str)
                    and redirect_uri
                    and isinstance(client_id, str)
                    and client_id
                ):
                    clients[redirect_uri] = client_id
        last = raw.get("last_redirect_uri")
        return {
            "clients": clients,
            "last_redirect_uri": last if isinstance(last, str) and last in clients else None,
        }

    def client_for_redirect(self, redirect_uri: str) -> str | None:
        return self._load()["clients"].get(redirect_uri)

    def last_client(self) -> tuple[str, str] | None:
        """Return ``(client_id, redirect_uri)`` for the most recent registration."""
        data = self._load()
        last = data["last_redirect_uri"]
        if last is None:
            return None
        client_id = data["clients"].get(last)
        if client_id is None:
            return None
        return client_id, last

    def remember(self, redirect_uri: str, client_id: str) -> None:
        if self._storage is None:
            return
        data = self._load()
        data["clients"][redirect_uri] = client_id
        data["last_redirect_uri"] = redirect_uri
        try:
            self._storage.write_json(self.storage_key, data)
        except StorageError as exc:
            logger.warning(
                "atlassian_oauth_client_registry_save_failed",
                extra={"context": {"reason": type(exc).__name__}},
            )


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


@dataclass(frozen=True)
class AuthorizationServerMetadata:
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str


class AtlassianOAuthService:
    """Per-user OAuth for Atlassian's Remote MCP server."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
        *,
        client_registry: OAuthClientRegistry | None = None,
    ) -> None:
        self._settings = settings
        self._http = http_client or httpx.AsyncClient(
            timeout=settings.atlassian_request_timeout_seconds,
            follow_redirects=False,
        )
        self._clients = client_registry or OAuthClientRegistry()
        self._metadata: AuthorizationServerMetadata | None = None
        self._client_id: str | None = None
        self._client_redirect_uri: str | None = None

    @property
    def redirect_uri(self) -> str:
        return self._settings.atlassian_redirect_uri

    @property
    def resource_url(self) -> str:
        return self._settings.atlassian_mcp_url

    def new_pending(self, *, redirect_uri: str | None = None) -> PendingAuthorization:
        return PendingAuthorization(
            state=new_state(),
            code_verifier=new_verifier(),
            redirect_uri=redirect_uri or self.redirect_uri,
            started_at=datetime.now(UTC),
        )

    async def discover(self) -> AuthorizationServerMetadata:
        """Discover the authorization server metadata (cached)."""
        if self._metadata is not None:
            return self._metadata

        protected_url = await self._protected_resource_metadata_url()
        protected = await self._get_json(protected_url, "protected resource metadata")
        resource = protected.get("resource")
        if not isinstance(resource, str) or resource.rstrip("/") != self.resource_url.rstrip("/"):
            raise UpstreamError(
                "Atlassian protected-resource metadata names a different resource "
                "than the MCP endpoint."
            )

        servers = protected.get("authorization_servers")
        if not isinstance(servers, list) or not servers:
            raise UpstreamError("Atlassian metadata lists no authorization servers.")
        issuer = self._require_https(str(servers[0]), "authorization_servers[0]")

        metadata_url = f"{issuer.rstrip('/')}/.well-known/oauth-authorization-server"
        metadata = await self._get_json(metadata_url, "authorization server metadata")
        metadata_issuer = metadata.get("issuer")
        self._validate_issuer(issuer, metadata_url, metadata_issuer)

        self._metadata = AuthorizationServerMetadata(
            authorization_endpoint=self._require_https(
                str(metadata.get("authorization_endpoint", "")), "authorization_endpoint"
            ),
            token_endpoint=self._require_https(
                str(metadata.get("token_endpoint", "")), "token_endpoint"
            ),
            registration_endpoint=self._require_https(
                str(metadata.get("registration_endpoint", "")), "registration_endpoint"
            ),
        )
        logger.info(
            "atlassian_oauth_discovered",
            extra={"context": {"authorization_server": issuer}},
        )
        return self._metadata

    async def build_authorization_url(self, pending: PendingAuthorization) -> str:
        metadata = await self.discover()
        client_id = await self._get_client_id(metadata, pending.redirect_uri)
        params: dict[str, str] = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": pending.redirect_uri,
            "state": pending.state,
            "code_challenge": challenge_s256(pending.code_verifier),
            "code_challenge_method": "S256",
        }
        if self._settings.atlassian_scopes:
            params["scope"] = self._settings.atlassian_scopes
        if self._settings.atlassian_send_resource_indicator:
            params["resource"] = self.resource_url
        if self._settings.atlassian_send_audience_and_prompt:
            params["audience"] = "api.atlassian.com"
            params["prompt"] = "consent"
        return f"{metadata.authorization_endpoint}?{self._form(params)}"

    async def exchange_code(self, code: str, pending: PendingAuthorization) -> OAuthTokens:
        metadata = await self.discover()
        data: dict[str, str] = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending.redirect_uri,
            "client_id": await self._get_client_id(metadata, pending.redirect_uri),
            "code_verifier": pending.code_verifier,
        }
        if self._settings.atlassian_send_resource_indicator:
            data["resource"] = self.resource_url
        return await self._token_request(metadata.token_endpoint, data)

    async def refresh(self, current: OAuthTokens) -> OAuthTokens:
        if not current.refresh_token:
            raise IntegrationReauthenticationRequired(
                "No refresh token is available; reconnect to Atlassian."
            )
        metadata = await self.discover()
        data: dict[str, str] = {
            "grant_type": "refresh_token",
            "refresh_token": current.refresh_token,
            "client_id": await self._get_client_id(
                metadata,
                self._client_redirect_uri or self.redirect_uri,
                reuse_registered=True,
            ),
        }
        if self._settings.atlassian_send_resource_indicator:
            data["resource"] = self.resource_url
        return await self._token_request(
            metadata.token_endpoint, data, previous_refresh_token=current.refresh_token
        )

    # ---- internals -----------------------------------------------------

    async def _protected_resource_metadata_url(self) -> str:
        """Use the MCP 401 challenge when available, else the well-known path."""
        try:
            response = await self._http.post(
                self.resource_url,
                json={"jsonrpc": "2.0", "id": 0, "method": "ping"},
                headers={"Accept": "application/json, text/event-stream"},
            )
        except httpx.HTTPError as exc:
            raise IntegrationUnavailable("Could not reach the Atlassian MCP endpoint.") from exc
        if response.status_code == 401:
            challenge = response.headers.get("WWW-Authenticate", "")
            match = _RESOURCE_METADATA.search(challenge)
            if match:
                return self._require_https(match.group(1), "resource_metadata")
        parsed = urlparse(self.resource_url)
        return (
            f"{parsed.scheme}://{parsed.netloc}/.well-known/oauth-protected-resource{parsed.path}"
        )

    async def _get_json(self, url: str, what: str) -> dict[str, Any]:
        try:
            response = await self._http.get(url, headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise IntegrationUnavailable(f"Could not reach Atlassian {what}.") from exc
        if response.status_code // 100 != 2:
            raise UpstreamError(f"Could not load Atlassian {what}: HTTP {response.status_code}.")
        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamError(f"Atlassian {what} was not valid JSON.") from exc
        if not isinstance(payload, dict):
            raise UpstreamError(f"Atlassian {what} was not a JSON object.")
        return payload

    async def _get_client_id(
        self,
        metadata: AuthorizationServerMetadata,
        redirect_uri: str | None = None,
        *,
        reuse_registered: bool = False,
    ) -> str:
        configured = self._settings.atlassian_client_id
        if configured:
            return configured
        effective_redirect = redirect_uri or self.redirect_uri
        if self._client_id and (
            reuse_registered or self._client_redirect_uri == effective_redirect
        ):
            return self._client_id
        if reuse_registered:
            last = self._clients.last_client()
            if last is not None:
                self._client_id, self._client_redirect_uri = last
                return self._client_id
        else:
            stored = self._clients.client_for_redirect(effective_redirect)
            if stored:
                self._client_id = stored
                self._client_redirect_uri = effective_redirect
                return stored

        payload = {
            "client_name": self._settings.atlassian_client_name,
            "redirect_uris": [effective_redirect],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        }
        try:
            response = await self._http.post(
                metadata.registration_endpoint,
                json=payload,
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise IntegrationUnavailable(
                "Could not reach Atlassian dynamic client registration."
            ) from exc
        if response.status_code // 100 != 2:
            raise UpstreamError(
                f"Atlassian dynamic client registration failed: HTTP {response.status_code}."
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise UpstreamError(
                "Atlassian dynamic client registration returned invalid JSON."
            ) from exc
        client_id = body.get("client_id") if isinstance(body, dict) else None
        if not isinstance(client_id, str) or not client_id:
            raise UpstreamError("Atlassian dynamic client registration returned no client_id.")
        self._client_id = client_id
        self._client_redirect_uri = effective_redirect
        self._clients.remember(effective_redirect, client_id)
        logger.info("atlassian_oauth_client_registered")
        return client_id

    async def _token_request(
        self,
        token_endpoint: str,
        data: dict[str, str],
        *,
        previous_refresh_token: str | None = None,
    ) -> OAuthTokens:
        auth = None
        secret = self._settings.atlassian_client_secret
        client_id = self._settings.atlassian_client_id
        if secret is not None and client_id:
            auth = (client_id, secret.get_secret_value())
        try:
            response = await self._http.post(
                token_endpoint,
                data=data,
                auth=auth,
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise IntegrationUnavailable("Could not reach Atlassian token endpoint.") from exc
        if response.status_code // 100 != 2:
            error_value = self._error_value(response)
            if data.get("grant_type") == "refresh_token" and error_value in _REFRESH_INVALID_ERRORS:
                raise IntegrationReauthenticationRequired(
                    "The Atlassian refresh token is invalid or revoked; reconnect to Atlassian."
                )
            raise UpstreamError(
                f"Atlassian token request failed: HTTP {response.status_code}"
                + self._error_code(response)
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise UpstreamError("Atlassian token response was not valid JSON.") from exc
        if not isinstance(body, dict):
            raise UpstreamError("Atlassian token response was not a JSON object.")
        if body.get("error"):
            error_value = body.get("error")
            if data.get("grant_type") == "refresh_token" and error_value in _REFRESH_INVALID_ERRORS:
                raise IntegrationReauthenticationRequired(
                    "The Atlassian refresh token is invalid or revoked; reconnect to Atlassian."
                )
            raise UpstreamError(f"Atlassian rejected the token request ({error_value})")
        access_token = body.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise UpstreamError("Atlassian token response contained no access token.")
        refresh_token = body.get("refresh_token")
        if not isinstance(refresh_token, str) or not refresh_token:
            refresh_token = previous_refresh_token
        expires_in = body.get("expires_in")
        try:
            expires_seconds = int(expires_in) if expires_in is not None else 3600
        except (TypeError, ValueError):
            expires_seconds = 3600
        scope = body.get("scope")
        return OAuthTokens(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=datetime.now(UTC) + _seconds(expires_seconds),
            scope=scope if isinstance(scope, str) else self._settings.atlassian_scopes,
            token_type=str(body.get("token_type") or "Bearer"),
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
        """Return only the OAuth error code, never tokens or raw bodies."""
        try:
            body = response.json()
        except ValueError:
            return ""
        if not isinstance(body, dict):
            return ""
        error = body.get("error")
        if not isinstance(error, str) or not error:
            return ""
        description = body.get("error_description")
        if isinstance(description, str) and description:
            return f" ({error}: {description[:_MAX_ERROR_DETAIL]})"
        return f" ({error})"

    def _validate_issuer(self, issuer: str, metadata_url: str, metadata_issuer: Any) -> None:
        if not isinstance(metadata_issuer, str) or not metadata_issuer:
            raise UpstreamError("Atlassian authorization metadata has no issuer.")
        self._require_https(metadata_issuer, "issuer")
        if metadata_issuer.rstrip("/") == issuer.rstrip("/"):
            return
        # Narrow, documented exception for Atlassian's reported *.workers.dev
        # issuer. Do not silently relax this for other hosts.
        metadata_host = urlparse(metadata_url).hostname or ""
        issuer_host = urlparse(metadata_issuer).hostname or ""
        if metadata_host == "mcp.atlassian.com" and issuer_host.endswith(".workers.dev"):
            logger.warning("atlassian_oauth_issuer_mismatch_allowed")
            return
        raise UpstreamError("Atlassian authorization server metadata issuer does not match.")

    @staticmethod
    def _require_https(url: str, field: str) -> str:
        if not url.startswith("https://"):
            raise UpstreamError(f"Atlassian metadata has no https {field}.")
        return url

    @staticmethod
    def _form(params: dict[str, str]) -> str:
        # quote rather than quote_plus keeps spaces as %20, as Atlassian expects.
        return urlencode(params, quote_via=quote)


def _seconds(value: int) -> Any:
    from datetime import timedelta

    return timedelta(seconds=max(value, 0))
