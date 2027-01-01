"""Shared OAuth callback completion for the Web UI and local MCP connect.

Both the HTTP callback routes and the MCP browser-connect flow exchange the
authorization code, persist encrypted tokens, update non-secret integration
metadata, and run the adapter's post-connect hook through these helpers so the
two connect paths cannot drift.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from .errors import IntegrationError
from .github.oauth import GitHubUser
from .oauth.tokens import OAuthTokens


def update_integration_metadata(
    users: Any, user_key: str, provider: str, fields: dict[str, Any]
) -> None:
    """Merge non-secret integration metadata into the user record."""
    if users is None:
        return
    user = users.get_by_id(user_key)
    existing = dict(user.integrations.get(provider, {})) if user else {}
    users.update_integration(user_key, provider, {**existing, **fields})


async def complete_atlassian_authorization(
    *,
    settings: Any,
    oauth: Any,
    tokens: Any,
    adapter: Any,
    users: Any,
    user_key: str,
    pending: Any,
    code: str,
) -> OAuthTokens:
    """Exchange the Atlassian code and persist the resulting connection."""
    provider_key = getattr(oauth, "provider", "atlassian")
    exchanged = await oauth.exchange_code(code, pending)
    tokens.set(provider_key, user_key, exchanged)
    update_integration_metadata(
        users,
        user_key,
        "atlassian",
        {
            "mode": settings.atlassian_auth_mode,
            "last_connected_at": datetime.now(UTC).isoformat(),
        },
    )
    if hasattr(adapter, "after_connect"):
        await adapter.after_connect(user_key)
    return exchanged


async def complete_github_authorization(
    *,
    settings: Any,
    oauth: Any,
    tokens: Any,
    adapter: Any,
    users: Any,
    user_key: str,
    pending: Any,
    code: str,
) -> GitHubUser:
    """Exchange the GitHub code, resolve the user, and persist the connection."""
    provider_key = getattr(oauth, "provider", "github")
    exchanged = await oauth.exchange_code(code, pending)
    user = await oauth.fetch_user(exchanged.access_token)
    tokens.set(provider_key, user_key, exchanged)
    update_integration_metadata(
        users,
        user_key,
        "github",
        {
            "mode": settings.github_effective_auth_mode,
            "account": user.login,
            "account_name": user.display_name,
            "last_connected_at": datetime.now(UTC).isoformat(),
        },
    )
    if hasattr(adapter, "on_connected"):
        try:
            await adapter.on_connected(user_key, user)
        except IntegrationError:
            # Authorization is stored; installation discovery can be retried.
            pass
    return user
