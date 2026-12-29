"""Token refresh coordinator tests: single-flight, rotation, concurrency."""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from code_factory.integrations.errors import (
    IntegrationReauthenticationRequired,
    IntegrationUnavailable,
)
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.integrations.oauth.refresh import TokenRefreshCoordinator
from code_factory.integrations.oauth.token_store import EncryptedTokenStore
from code_factory.integrations.oauth.tokens import OAuthTokens
from code_factory.storage.filesystem import JsonFileStorage


def expired_tokens(refresh: str = "refresh-1") -> OAuthTokens:
    return OAuthTokens(
        access_token="old-access",
        refresh_token=refresh,
        expires_at=datetime.now(UTC) - timedelta(minutes=5),
    )


class SlowOAuth:
    def __init__(
        self,
        *,
        name: str = "new",
        calls: list[str] | None = None,
        delay: float = 0.05,
        error: Exception | None = None,
        rotate: bool = True,
    ) -> None:
        self.name = name
        self.calls = calls if calls is not None else []
        self.delay = delay
        self.error = error
        self.rotate = rotate
        self.lock = threading.Lock()

    async def refresh(self, current: OAuthTokens) -> OAuthTokens:
        with self.lock:
            self.calls.append(current.refresh_token or "")
        await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return OAuthTokens(
            access_token=f"{self.name}-access",
            refresh_token=f"{self.name}-refresh" if self.rotate else current.refresh_token,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )


def make_store(tmp_path: Path) -> EncryptedTokenStore:
    return EncryptedTokenStore(
        JsonFileStorage(tmp_path / "storage"), TokenCipher(TokenCipher.generate_key())
    )


async def test_concurrent_refresh_is_single_flight(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.set("atlassian_3lo", "alice", expired_tokens())
    calls: list[str] = []
    oauth = SlowOAuth(calls=calls)
    coordinator = TokenRefreshCoordinator(store)

    async def fetch() -> str:
        return await coordinator.get_access_token("atlassian_3lo", "alice", oauth)

    results = await asyncio.gather(*(fetch() for _ in range(8)))

    assert results == ["new-access"] * 8
    assert calls == ["refresh-1"]
    stored = store.get("atlassian_3lo", "alice")
    assert stored is not None
    assert stored.access_token == "new-access"
    assert stored.refresh_token == "new-refresh"


async def test_rotated_refresh_token_is_persisted_atomically(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.set("atlassian_3lo", "alice", expired_tokens("refresh-old"))
    oauth = SlowOAuth(rotate=True)
    coordinator = TokenRefreshCoordinator(store)

    token = await coordinator.get_access_token("atlassian_3lo", "alice", oauth)
    assert token == "new-access"
    stored = store.get("atlassian_3lo", "alice")
    assert stored.refresh_token == "new-refresh"
    raw = " ".join(
        str(store._storage.read_json(key))  # noqa: SLF001
        for key in store._storage.list_keys()  # noqa: SLF001
    )
    assert "new-access" not in raw
    assert "new-refresh" not in raw


async def test_reauth_failure_removes_tokens(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.set("atlassian_3lo", "alice", expired_tokens())
    oauth = SlowOAuth(error=IntegrationReauthenticationRequired("revoked"))
    coordinator = TokenRefreshCoordinator(store)

    with pytest.raises(IntegrationReauthenticationRequired):
        await coordinator.get_access_token("atlassian_3lo", "alice", oauth)

    assert store.get("atlassian_3lo", "alice") is None


async def test_temporary_failure_preserves_stored_bundle(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.set("atlassian_3lo", "alice", expired_tokens("keep-refresh"))
    oauth = SlowOAuth(error=IntegrationUnavailable("outage"))
    coordinator = TokenRefreshCoordinator(store)

    with pytest.raises(IntegrationUnavailable):
        await coordinator.get_access_token("atlassian_3lo", "alice", oauth)

    stored = store.get("atlassian_3lo", "alice")
    assert stored is not None
    assert stored.refresh_token == "keep-refresh"
    assert stored.access_token == "old-access"


async def test_valid_token_is_returned_without_refresh(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.set(
        "atlassian_3lo",
        "alice",
        OAuthTokens(
            access_token="valid",
            refresh_token="r",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        ),
    )
    oauth = SlowOAuth()
    coordinator = TokenRefreshCoordinator(store)

    assert await coordinator.get_access_token("atlassian_3lo", "alice", oauth) == "valid"
    assert oauth.calls == []


def test_cross_thread_and_file_lock_serializes_refresh(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    cipher = TokenCipher(TokenCipher.generate_key())
    store_a = EncryptedTokenStore(storage, cipher)
    store_b = EncryptedTokenStore(storage, cipher)
    store_a.set("github_app", "alice", expired_tokens("thread-refresh"))
    lock_dir = tmp_path / "locks"
    calls: list[str] = []
    oauth_a = SlowOAuth(name="first", calls=calls, delay=0.15)
    oauth_b = SlowOAuth(name="second", calls=calls, delay=0.05)
    coordinator_a = TokenRefreshCoordinator(store_a, lock_dir=lock_dir)
    coordinator_b = TokenRefreshCoordinator(store_b, lock_dir=lock_dir)
    results: dict[str, str] = {}
    started = threading.Barrier(2)

    def run(name: str, coordinator: TokenRefreshCoordinator, oauth: SlowOAuth) -> None:
        started.wait()
        results[name] = asyncio.run(coordinator.get_access_token("github_app", "alice", oauth))

    threads = [
        threading.Thread(target=run, args=("a", coordinator_a, oauth_a)),
        threading.Thread(target=run, args=("b", coordinator_b, oauth_b)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert calls == ["thread-refresh"]
    # Whichever thread refreshed first, both receive the same rotated token.
    assert len(set(results.values())) == 1
    assert results["a"] in {"first-access", "second-access"}
    stored = store_a.get("github_app", "alice")
    winner = "first" if results["a"] == "first-access" else "second"
    assert stored.access_token == results["a"]
    assert stored.refresh_token == f"{winner}-refresh"


def test_missing_or_disconnected_tokens(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    coordinator = TokenRefreshCoordinator(store)
    with pytest.raises(Exception) as missing:
        asyncio.run(coordinator.get_access_token("atlassian_3lo", "alice", SlowOAuth()))
    assert getattr(missing.value, "code", None) == "integration_not_connected"

    store.set(
        "atlassian_3lo",
        "alice",
        OAuthTokens(access_token="old", refresh_token=None, expires_at=datetime.now(UTC)),
    )
    started = time.monotonic()
    with pytest.raises(IntegrationReauthenticationRequired):
        asyncio.run(coordinator.get_access_token("atlassian_3lo", "alice", SlowOAuth()))
    assert time.monotonic() - started < 5
