"""OAuth 2.1 authorization server provider for remote Code Factory MCP.

Implements the MCP SDK authorization-server provider contract with opaque,
audience-bound access tokens, rotating refresh tokens with reuse detection,
explicit revocation, and user status checks on every verification.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    IdentityAssertionParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from ..identity.users import UserStore
from .oauth_store import McpOAuthStore, OAuthStoreError, RefreshGrantError

logger = logging.getLogger(__name__)

_PKCE_CHALLENGE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43,128}$")
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_MAX_REDIRECT_URIS = 10
_MAX_REDIRECT_URI_LENGTH = 1024


def normalize_url(url: str | None) -> str:
    return (url or "").strip().rstrip("/")


class CodeFactoryOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    """Code Factory's own authorization server for MCP access tokens."""

    def __init__(
        self,
        *,
        store: McpOAuthStore,
        users: UserStore,
        issuer_url: str,
        resource_url: str,
        required_scopes: list[str],
        access_ttl_seconds: int,
        refresh_ttl_seconds: int,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._users = users
        self._issuer_url = normalize_url(issuer_url)
        self._resource_url = normalize_url(resource_url)
        self._required_scopes = list(required_scopes or ["mcp:tools"])
        self._access_ttl = access_ttl_seconds
        self._refresh_ttl = refresh_ttl_seconds
        self._now = now

    @property
    def resource_url(self) -> str:
        return self._resource_url

    @property
    def issuer_url(self) -> str:
        return self._issuer_url

    # ---- clients --------------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self._store.get_client(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = client_info.redirect_uris or []
        if not uris:
            raise RegistrationError(
                "invalid_redirect_uri", "At least one redirect_uri is required."
            )
        if len(uris) > _MAX_REDIRECT_URIS:
            raise RegistrationError("invalid_redirect_uri", "Too many redirect_uris.")
        for uri in uris:
            raw = str(uri)
            if len(raw) > _MAX_REDIRECT_URI_LENGTH:
                raise RegistrationError("invalid_redirect_uri", "redirect_uri is too long.")
            parsed = urlsplit(raw)
            host = (parsed.hostname or "").lower()
            if parsed.username or parsed.password or parsed.fragment:
                raise RegistrationError(
                    "invalid_redirect_uri",
                    "redirect_uri must not contain credentials or a fragment.",
                )
            if parsed.scheme == "https":
                continue
            if parsed.scheme == "http" and host in _LOOPBACK_HOSTS:
                continue
            raise RegistrationError(
                "invalid_redirect_uri",
                "redirect_uri must use https (http is allowed only for loopback hosts).",
            )
        try:
            self._store.save_client(client_info)
        except OAuthStoreError as exc:
            raise RegistrationError("invalid_client_metadata", str(exc)) from exc
        logger.info(
            "mcp_oauth_client_registered",
            extra={
                "context": {
                    "client_id": client_info.client_id,
                    "redirect_uris": len(uris),
                }
            },
        )

    # ---- authorization --------------------------------------------------

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        if params.resource is not None and normalize_url(params.resource) != self._resource_url:
            raise AuthorizeError("invalid_target", "The requested resource is not this MCP server.")
        if not _PKCE_CHALLENGE_PATTERN.fullmatch(params.code_challenge or ""):
            raise AuthorizeError(
                "invalid_request", "A valid PKCE code_challenge (S256) is required."
            )
        requested_scopes = list(params.scopes) if params.scopes else list(self._required_scopes)
        if not requested_scopes:
            raise AuthorizeError("invalid_scope", "At least one scope is required.")
        allowed = list(self._required_scopes)
        if any(scope not in allowed for scope in requested_scopes):
            raise AuthorizeError("invalid_scope", "Requested scope is not supported.")
        registered = {str(uri) for uri in (client.redirect_uris or [])}
        if str(params.redirect_uri) not in registered:
            raise AuthorizeError("invalid_request", "redirect_uri is not registered.")
        record = self._store.create_request(
            client=client,
            params=params,
            scopes=requested_scopes,
            resource=self._resource_url,
        )
        return f"{self._issuer_url}/oauth/authorize?request_id={record['request_id']}"

    def get_pending_request(self, request_id: str) -> dict[str, Any] | None:
        return self._store.get_request(request_id)

    def approve_request(self, request_id: str, user_id: str) -> dict[str, Any] | None:
        """Approve a pending request for an authenticated active user."""
        user = self._users.get_by_id(user_id)
        if user is None or not user.is_active:
            return None
        created = self._store.create_code_for_request(request_id, user_id)
        if created is None:
            return None
        code, request = created
        logger.info(
            "mcp_oauth_authorization_approved",
            extra={
                "context": {
                    "client_id": request.get("client_id"),
                    "user_id": user_id,
                    "scopes": request.get("scopes"),
                }
            },
        )
        return {
            "code": code,
            "redirect_uri": request["redirect_uri"],
            "state": request.get("state"),
            "client_id": request.get("client_id"),
        }

    def deny_request(self, request_id: str) -> dict[str, Any] | None:
        request = self._store.take_request(request_id)
        if request is not None:
            logger.info(
                "mcp_oauth_authorization_denied",
                extra={"context": {"client_id": request.get("client_id")}},
            )
        return request

    # ---- authorization code grant --------------------------------------

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        record = self._store.get_code(authorization_code)
        if record is None or record.get("client_id") != client.client_id:
            return None
        try:
            return AuthorizationCode(
                code=authorization_code,
                scopes=list(record.get("scopes") or []),
                expires_at=float(record["expires_at"]),
                client_id=str(record["client_id"]),
                code_challenge=str(record["code_challenge"]),
                redirect_uri=AnyUrl(str(record["redirect_uri"])),
                redirect_uri_provided_explicitly=bool(
                    record.get("redirect_uri_provided_explicitly", True)
                ),
                resource=record.get("resource"),
                subject=record.get("subject"),
            )
        except (KeyError, TypeError, ValueError):
            return None

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        record = self._store.consume_code(authorization_code.code)
        if record is None or record.get("client_id") != client.client_id:
            raise TokenError("invalid_grant", "authorization code is invalid or already used")
        if normalize_url(str(record.get("resource") or "")) != self._resource_url:
            raise TokenError("invalid_target", "authorization code is bound to another resource")
        user_id = str(record.get("subject") or "")
        user = self._users.get_by_id(user_id)
        if user is None or not user.is_active:
            raise TokenError("invalid_grant", "the user is not active")
        scopes = list(record.get("scopes") or [])
        issued = self._store.issue_token_pair(
            client_id=client.client_id,
            user_id=user_id,
            scopes=scopes,
            resource=self._resource_url,
        )
        logger.info(
            "mcp_oauth_token_issued",
            extra={
                "context": {
                    "client_id": client.client_id,
                    "user_id": user_id,
                    "scopes": scopes,
                    "family_id": issued["family_id"],
                }
            },
        )
        return OAuthToken(
            access_token=issued["access_token"],
            token_type="Bearer",
            expires_in=issued["expires_in"],
            scope=" ".join(scopes),
            refresh_token=issued["refresh_token"],
        )

    # ---- refresh grant --------------------------------------------------

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        record = self._store.get_refresh_record(refresh_token)
        if record is None or record.get("client_id") != client.client_id:
            return None
        if record.get("revoked"):
            return None
        expires_at = int(float(record.get("expires_at", 0)))
        return RefreshToken(
            token=refresh_token,
            client_id=str(record["client_id"]),
            scopes=list(record.get("scopes") or []),
            expires_at=expires_at,
            resource=record.get("resource"),
            subject=record.get("user_id"),
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        try:
            issued = self._store.rotate_refresh(
                refresh_token=refresh_token.token,
                client_id=client.client_id,
                scopes=scopes,
            )
        except RefreshGrantError as exc:
            logger.warning(
                "mcp_oauth_refresh_rejected",
                extra={
                    "context": {
                        "client_id": client.client_id,
                        "reason": str(exc),
                        "reuse_detected": exc.reuse_detected,
                    }
                },
            )
            raise TokenError("invalid_grant", str(exc)) from exc
        user_id = str(issued["access_record"]["user_id"])
        user = self._users.get_by_id(user_id)
        if user is None or not user.is_active:
            self._store.revoke_family(str(issued["family_id"]))
            raise TokenError("invalid_grant", "the user is not active")
        logger.info(
            "mcp_oauth_token_refreshed",
            extra={
                "context": {
                    "client_id": client.client_id,
                    "user_id": user_id,
                    "family_id": issued["family_id"],
                }
            },
        )
        return OAuthToken(
            access_token=issued["access_token"],
            token_type="Bearer",
            expires_in=issued["expires_in"],
            scope=" ".join(issued["scopes"]),
            refresh_token=issued["refresh_token"],
        )

    # ---- access token verification & revocation ------------------------

    async def load_access_token(self, token: str) -> AccessToken | None:
        if not token:
            return None
        record = self._store.get_access_record(token)
        if record is None or record.get("revoked"):
            return None
        now = self._now()
        if float(record.get("expires_at", 0)) <= now:
            return None
        if normalize_url(str(record.get("resource") or "")) != self._resource_url:
            return None
        user_id = str(record.get("user_id") or "")
        if not user_id:
            return None
        user = self._users.get_by_id(user_id)
        if user is None or not user.is_active:
            return None
        self._store.touch_access(token)
        return AccessToken(
            token=token,
            client_id=str(record.get("client_id") or ""),
            scopes=list(record.get("scopes") or []),
            expires_at=int(float(record.get("expires_at", 0))),
            resource=str(record.get("resource")),
            subject=user_id,
            claims={"iss": self._issuer_url},
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        token_value = getattr(token, "token", None)
        if not token_value:
            return
        revoked = self._store.revoke_token(str(token_value))
        logger.info(
            "mcp_oauth_token_revoked",
            extra={
                "context": {
                    "client_id": getattr(token, "client_id", None),
                    "revoked": revoked,
                }
            },
        )

    async def exchange_identity_assertion(
        self, client: OAuthClientInformationFull, params: IdentityAssertionParams
    ) -> OAuthToken:
        raise TokenError(
            "unsupported_grant_type",
            "The JWT bearer grant is not supported by this authorization server",
        )

    # ---- UI management helpers -----------------------------------------

    def list_authorizations(self, user_id: str) -> list[dict[str, Any]]:
        return self._store.list_authorizations(user_id)

    def revoke_family_for_user(self, user_id: str, family_id: str) -> bool:
        revoked = self._store.revoke_family_for_user(user_id, family_id)
        if revoked:
            logger.info(
                "mcp_oauth_connection_revoked",
                extra={"context": {"user_id": user_id, "family_id": family_id}},
            )
        return revoked
