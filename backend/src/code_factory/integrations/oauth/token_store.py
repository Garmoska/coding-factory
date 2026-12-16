"""Encrypted per-user token storage behind an interface."""

from __future__ import annotations

import hashlib
import json
from typing import Protocol

from ...storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError
from .crypto import TokenCipher, TokenDecryptionError, TokenEncryptionUnavailable
from .tokens import OAuthTokens


class TokenStore(Protocol):
    """Persistence contract for per-user OAuth tokens."""

    def get(self, provider: str, user_key: str) -> OAuthTokens | None:
        """Return stored tokens or ``None``."""

    def set(self, provider: str, user_key: str, tokens: OAuthTokens) -> None:
        """Persist tokens encrypted."""

    def delete(self, provider: str, user_key: str) -> None:
        """Remove stored tokens."""

    def exists(self, provider: str, user_key: str) -> bool:
        """Return whether tokens are stored."""


class DisabledTokenStore:
    """Refuse token persistence when no encryption key is configured."""

    def __init__(self, reason: str) -> None:
        self._reason = reason

    def get(self, provider: str, user_key: str) -> OAuthTokens | None:
        raise TokenEncryptionUnavailable(self._reason)

    def set(self, provider: str, user_key: str, tokens: OAuthTokens) -> None:
        raise TokenEncryptionUnavailable(self._reason)

    def delete(self, provider: str, user_key: str) -> None:
        return None

    def exists(self, provider: str, user_key: str) -> bool:
        return False


class EncryptedTokenStore:
    """Encrypt token bundles before writing them through the storage interface."""

    def __init__(self, storage: StorageBackend, cipher: TokenCipher) -> None:
        self._storage = storage
        self._cipher = cipher

    @staticmethod
    def _key(provider: str, user_key: str) -> str:
        digest = hashlib.sha256(user_key.encode("utf-8")).hexdigest()
        return f"integrations/{provider}/{digest}"

    def get(self, provider: str, user_key: str) -> OAuthTokens | None:
        key = self._key(provider, user_key)
        try:
            envelope = self._storage.read_json(key)
        except StorageNotFoundError:
            return None
        except StorageCorruptionError as exc:
            raise TokenDecryptionError("Stored token envelope is not valid JSON.") from exc

        plaintext = self._cipher.decrypt(envelope)
        try:
            raw = json.loads(plaintext.decode("utf-8"))
            return OAuthTokens.from_dict(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise TokenDecryptionError("Decrypted token bundle is invalid.") from exc

    def set(self, provider: str, user_key: str, tokens: OAuthTokens) -> None:
        payload = json.dumps(tokens.to_dict(), separators=(",", ":")).encode("utf-8")
        envelope = self._cipher.encrypt(payload)
        envelope["provider"] = provider
        self._storage.write_json(self._key(provider, user_key), envelope)

    def delete(self, provider: str, user_key: str) -> None:
        try:
            self._storage.delete(self._key(provider, user_key))
        except StorageNotFoundError:
            pass

    def exists(self, provider: str, user_key: str) -> bool:
        return self._storage.exists(self._key(provider, user_key))
