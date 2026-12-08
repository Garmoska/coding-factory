"""Authenticated encryption for persisted per-user tokens."""

from __future__ import annotations

from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr

from ..errors import IntegrationUnavailable


class TokenEncryptionUnavailable(IntegrationUnavailable):
    """Raised when no usable encryption key is configured."""


class TokenDecryptionError(IntegrationUnavailable):
    """Raised when a stored token envelope cannot be decrypted."""


class TokenCipher:
    """Fernet-based authenticated encryption with a key version."""

    def __init__(self, key: str | SecretStr | None, *, key_version: int = 1) -> None:
        if key is None:
            raise TokenEncryptionUnavailable(
                "CODE_FACTORY_TOKEN_ENCRYPTION_KEY is not configured; refusing to persist tokens."
            )
        raw_key = key.get_secret_value() if isinstance(key, SecretStr) else key
        try:
            self._fernet = Fernet(raw_key.encode("utf-8"))
        except (ValueError, TypeError) as exc:
            raise TokenEncryptionUnavailable(
                "CODE_FACTORY_TOKEN_ENCRYPTION_KEY is not a valid Fernet key."
            ) from exc
        self._key_version = key_version

    @staticmethod
    def generate_key() -> str:
        """Return a new Fernet key for local configuration."""
        return Fernet.generate_key().decode("ascii")

    @property
    def key_version(self) -> int:
        return self._key_version

    def encrypt(self, plaintext: bytes) -> dict[str, Any]:
        return {
            "version": self._key_version,
            "ciphertext": self._fernet.encrypt(plaintext).decode("ascii"),
        }

    def decrypt(self, envelope: dict[str, Any]) -> bytes:
        ciphertext = envelope.get("ciphertext")
        if not isinstance(ciphertext, str):
            raise TokenDecryptionError("Stored token envelope is missing ciphertext.")
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii"))
        except (InvalidToken, ValueError) as exc:
            raise TokenDecryptionError("Stored token envelope could not be decrypted.") from exc
