"""Single-flight OAuth token refresh with rotating refresh-token safety.

Atlassian (and GitHub App user tokens) can rotate refresh tokens: every
successful refresh may invalidate the previous one. Concurrent refresh attempts
must therefore be serialized, the stored pair must be re-read after acquiring
the lock, and the rotated pair must be persisted atomically.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from ..errors import (
    IntegrationError,
    IntegrationNotConnected,
    IntegrationReauthenticationRequired,
    IntegrationUnavailable,
)
from .token_store import TokenStore
from .tokens import OAuthTokens

if sys.platform == "win32":  # pragma: no cover - platform specific
    import msvcrt
else:  # pragma: no cover - platform specific
    import fcntl

_LOCK_ACQUIRE_TIMEOUT_SECONDS = 30.0


class _FileMutex:
    """Blocking cross-process exclusive lock backed by an OS advisory lock."""

    def __init__(self, path: Path, *, timeout: float = _LOCK_ACQUIRE_TIMEOUT_SECONDS) -> None:
        self._path = path
        self._timeout = timeout
        self._fd: int | None = None

    def acquire(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"\0")
            deadline = time.monotonic() + self._timeout
            while True:
                try:
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    if sys.platform == "win32":
                        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                    else:
                        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
        except Exception:
            os.close(descriptor)
            raise
        self._fd = descriptor

    def release(self) -> None:
        descriptor = self._fd
        self._fd = None
        if descriptor is None:
            return
        try:
            os.lseek(descriptor, 0, os.SEEK_SET)
            if sys.platform == "win32":
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            os.close(descriptor)


class TokenRefreshCoordinator:
    """Serialize refresh per provider/user and re-read before refreshing."""

    def __init__(
        self,
        tokens: TokenStore,
        *,
        lock_dir: Path | str | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._tokens = tokens
        self._lock_dir = Path(lock_dir) if lock_dir is not None else None
        self._now = now
        self._guard = threading.Lock()
        self._async_locks: dict[tuple[str, str], asyncio.Lock] = {}

    def _async_lock(self, key: tuple[str, str]) -> asyncio.Lock:
        with self._guard:
            lock = self._async_locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._async_locks[key] = lock
            return lock

    def _mutex(self, provider: str, user_key: str) -> _FileMutex | None:
        if self._lock_dir is None:
            return None
        digest = hashlib.sha256(f"{provider}:{user_key}".encode()).hexdigest()
        return _FileMutex(self._lock_dir / f"token-{digest}.lock")

    @staticmethod
    def _is_expired(tokens: OAuthTokens) -> bool:
        return tokens.is_expired()

    async def get_tokens(
        self,
        provider: str,
        user_key: str,
        oauth: Any,
    ) -> OAuthTokens:
        """Return valid tokens, refreshing once under a per-user lock."""
        try:
            tokens = self._tokens.get(provider, user_key)
        except IntegrationError as exc:
            raise IntegrationUnavailable(
                "Stored credentials are unavailable; reconnect the integration."
            ) from exc
        if tokens is None:
            raise IntegrationNotConnected("Integration is not connected. Connect first.")
        if not self._is_expired(tokens):
            return tokens
        if not tokens.refresh_token:
            raise IntegrationReauthenticationRequired(
                "The stored token expired; reconnect the integration."
            )

        async with self._async_lock((provider, user_key)):
            current = self._tokens.get(provider, user_key)
            if current is None:
                raise IntegrationNotConnected("Integration is not connected. Connect first.")
            # Another task/process may have rotated the token while we waited.
            if current.access_token != tokens.access_token and not self._is_expired(current):
                return current
            if not self._is_expired(current):
                return current
            if not current.refresh_token:
                raise IntegrationReauthenticationRequired(
                    "The stored token expired; reconnect the integration."
                )
            mutex = self._mutex(provider, user_key)
            if mutex is not None:
                try:
                    await asyncio.to_thread(mutex.acquire)
                except OSError as exc:
                    raise IntegrationUnavailable(
                        "Could not coordinate token refresh; try again later."
                    ) from exc
            try:
                # Re-read again after the cross-process lock.
                locked = self._tokens.get(provider, user_key)
                if locked is None:
                    raise IntegrationNotConnected("Integration is not connected. Connect first.")
                if not self._is_expired(locked):
                    return locked
                if not locked.refresh_token:
                    raise IntegrationReauthenticationRequired(
                        "The stored token expired; reconnect the integration."
                    )
                try:
                    refreshed = await oauth.refresh(locked)
                except IntegrationReauthenticationRequired:
                    self._tokens.delete(provider, user_key)
                    raise
                except IntegrationError as exc:
                    raise IntegrationUnavailable(
                        "Token refresh failed temporarily; try again later."
                    ) from exc
                self._tokens.set(provider, user_key, refreshed)
                return refreshed
            finally:
                if mutex is not None:
                    mutex.release()

    async def get_access_token(self, provider: str, user_key: str, oauth: Any) -> str:
        tokens = await self.get_tokens(provider, user_key, oauth)
        return tokens.access_token
