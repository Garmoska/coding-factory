"""Verified principal resolution for MCP transports.

Remote HTTP derives identity exclusively from the verified OAuth access token
subject. Local STDIO/HTTP derives identity from the configured local provider.
Tool arguments are never consulted for identity.
"""

from __future__ import annotations

from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import Context

from ..core.config import Settings
from ..identity.base import IdentityError, UserIdentity
from ..identity.local import LocalIdentityProvider
from ..identity.users import UserStore
from .server import McpAuthenticationError, PrincipalResolver


def local_principal_resolver(
    settings: Settings,
    users: UserStore,
) -> PrincipalResolver:
    """Resolve the configured local user (no remote OAuth flow)."""
    provider = LocalIdentityProvider(settings)

    def resolve(_ctx: Context[Any, Any]) -> UserIdentity:
        try:
            identity = provider.authenticate()
        except IdentityError as exc:
            raise McpAuthenticationError(str(exc)) from exc
        user = users.ensure_local_user(
            identity.user_key,
            display_name=identity.display_name,
            auth_identity=f"{identity.provider}:{identity.user_key}",
            provider=identity.provider,
        )
        if not user.is_active:
            raise McpAuthenticationError("The local user account is disabled.")
        return UserIdentity(
            user_key=user.user_id,
            display_name=user.display_name,
            provider=user.provider,
        )

    return resolve


def remote_principal_resolver(users: UserStore) -> PrincipalResolver:
    """Resolve the Code Factory user from a verified MCP access token."""

    def resolve(_ctx: Context[Any, Any]) -> UserIdentity:
        token = get_access_token()
        if token is None or not token.subject:
            raise McpAuthenticationError("Authentication required.")
        user = users.get_by_id(token.subject)
        if user is None or not user.is_active:
            raise McpAuthenticationError("The authenticated user is not active.")
        return UserIdentity(
            user_key=user.user_id,
            display_name=user.display_name,
            provider=user.provider,
        )

    return resolve
