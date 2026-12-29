"""GitHub App JWT signing (RS256) using the ``cryptography`` library."""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ...core.config import Settings
from ..errors import IntegrationNotConfigured


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def load_private_key_pem(settings: Settings) -> str:
    """Return the configured PEM contents; supports inline or file path."""
    if settings.github_app_private_key is not None:
        value = settings.github_app_private_key.get_secret_value()
        return value.replace("\\n", "\n")
    if settings.github_app_private_key_path:
        try:
            return Path(settings.github_app_private_key_path).read_text(encoding="utf-8")
        except OSError as exc:
            raise IntegrationNotConfigured(
                "The GitHub App private key file could not be read."
            ) from exc
    raise IntegrationNotConfigured("GitHub App private key is not configured.")


def create_app_jwt(
    *,
    app_id: str,
    private_key_pem: str,
    now: Callable[[], float] = time.time,
) -> str:
    """Create a short-lived RS256 GitHub App JWT (iat now-60, exp now+540)."""
    try:
        key = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
    except (ValueError, TypeError) as exc:
        raise IntegrationNotConfigured("The GitHub App private key is not valid.") from exc
    if not isinstance(key, rsa.RSAPrivateKey):
        raise IntegrationNotConfigured("The GitHub App private key must be an RSA key.")
    issued_at = int(now())
    header = _b64url(
        json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8")
    )
    payload = _b64url(
        json.dumps(
            {"iat": issued_at - 60, "exp": issued_at + 540, "iss": str(app_id)},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{_b64url(signature)}"
