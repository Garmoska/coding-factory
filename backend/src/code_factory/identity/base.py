"""Identity provider contracts.

The open-source default is a local user. An OIDC/Corporate SSO adapter can be
added later without changing ownership, session, or token-store code.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class IdentityError(Exception):
    """Base class for identity failures."""


class IdentityNotConfigured(IdentityError):
    """Raised when the configured identity provider is unavailable."""


@dataclass(frozen=True)
class UserIdentity:
    """Stable identity used for ownership and per-user token storage."""

    user_key: str
    display_name: str | None = None
    provider: str = "local"


class IdentityProvider(Protocol):
    """Supplies an authenticated user identity."""

    name: str

    def available(self) -> bool:
        """Return whether this provider can authenticate users."""

    def authenticate(self) -> UserIdentity:
        """Return the current identity or raise ``IdentityError``."""
