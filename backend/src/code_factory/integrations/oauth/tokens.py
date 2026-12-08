"""Per-user OAuth token bundle with redacted representations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


@dataclass
class OAuthTokens:
    """Tokens for one user and one provider."""

    access_token: str
    refresh_token: str | None = None
    expires_at: datetime | None = None
    scope: str | None = None
    token_type: str = "Bearer"

    def is_expired(
        self, *, now: datetime | None = None, skew: timedelta = timedelta(seconds=60)
    ) -> bool:
        if self.expires_at is None:
            return False
        current = now or datetime.now(UTC)
        return current + skew >= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at.astimezone(UTC).isoformat() if self.expires_at else None,
            "scope": self.scope,
            "token_type": self.token_type,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> OAuthTokens:
        access_token = raw.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise ValueError("Token bundle has no access token.")
        return cls(
            access_token=access_token,
            refresh_token=raw.get("refresh_token"),
            expires_at=_parse_iso(raw.get("expires_at")),
            scope=raw.get("scope"),
            token_type=str(raw.get("token_type") or "Bearer"),
        )

    def __repr__(self) -> str:
        refresh = "<redacted>" if self.refresh_token else "none"
        return (
            f"OAuthTokens(access_token=<redacted>, refresh_token={refresh}, "
            f"expires_at={self.expires_at!r}, scope={self.scope!r}, token_type={self.token_type!r})"
        )

    __str__ = __repr__
