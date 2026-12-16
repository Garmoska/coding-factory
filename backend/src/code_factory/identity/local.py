"""Open-source local identity provider.

This is deliberately not SSO. It supplies a configured stable user key for
local and self-hosted use; an OIDC/SSO adapter replaces it in enterprise
deployments.
"""

from __future__ import annotations

from ..core.config import Settings
from .base import IdentityNotConfigured, UserIdentity


class LocalIdentityProvider:
    """Authenticate the configured local user."""

    name = "local"

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def available(self) -> bool:
        return self._settings.local_auth_effective

    def authenticate(self) -> UserIdentity:
        if not self.available():
            raise IdentityNotConfigured(
                "Local authentication is disabled. Configure OIDC/SSO or enable "
                "CODE_FACTORY_LOCAL_AUTH_ENABLED for local use."
            )
        return UserIdentity(
            user_key=self._settings.local_user_id,
            display_name=self._settings.local_display_name,
            provider=self.name,
        )
