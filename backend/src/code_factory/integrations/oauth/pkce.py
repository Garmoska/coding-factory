"""OAuth state and PKCE helpers (RFC 7636, S256 only)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets


def _random_urlsafe(num_bytes: int) -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(num_bytes)).rstrip(b"=").decode("ascii")


def new_verifier() -> str:
    """Return a 43-character PKCE verifier (32 random bytes)."""
    return _random_urlsafe(32)


def new_state() -> str:
    """Return an unguessable OAuth state value."""
    return _random_urlsafe(24)


def challenge_s256(verifier: str) -> str:
    """Return BASE64URL(SHA256(ASCII(verifier)))."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def states_match(expected: str | None, actual: str | None) -> bool:
    """Constant-time comparison for OAuth state values."""
    if not expected or not actual:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), actual.encode("utf-8"))
