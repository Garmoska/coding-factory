"""Local identity and server-side session tests."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from code_factory.core.config import Settings
from code_factory.identity.base import IdentityNotConfigured, UserIdentity
from code_factory.identity.local import LocalIdentityProvider
from code_factory.identity.sessions import SessionStore
from code_factory.storage.filesystem import JsonFileStorage


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: int) -> None:
        self.now += timedelta(**kwargs)


def make_store(tmp_path: Path, clock: Clock) -> SessionStore:
    return SessionStore(
        JsonFileStorage(tmp_path / "storage"),
        idle_timeout=timedelta(minutes=10),
        absolute_timeout=timedelta(hours=1),
        now=clock,
    )


def test_local_identity_uses_configured_user() -> None:
    settings = Settings(_env_file=None, local_user_id="alice", local_display_name="Alice")
    user = LocalIdentityProvider(settings).authenticate()
    assert user == UserIdentity(user_key="alice", display_name="Alice", provider="local")


def test_local_identity_can_be_disabled() -> None:
    settings = Settings(_env_file=None, local_auth_enabled=False)
    with pytest.raises(IdentityNotConfigured):
        LocalIdentityProvider(settings).authenticate()


def test_local_identity_is_off_by_default_in_production() -> None:
    settings = Settings(_env_file=None, app_env="production")
    assert settings.local_auth_effective is False
    assert settings.session_cookie_secure_effective is True


def test_production_local_auth_requires_explicit_opt_in() -> None:
    settings = Settings(_env_file=None, app_env="production", local_auth_enabled=True)
    assert settings.local_auth_effective is True


def test_session_round_trip_and_opaque_cookie(tmp_path: Path) -> None:
    clock = Clock()
    store = make_store(tmp_path, clock)
    session_id, session = store.create(UserIdentity(user_key="alice", display_name="Alice"))

    assert session_id not in str(store._storage.list_keys())
    loaded = store.get(session_id)
    assert loaded is not None
    assert loaded.user_key == "alice"
    assert loaded.csrf_token == session.csrf_token


def test_session_idle_expiry(tmp_path: Path) -> None:
    clock = Clock()
    store = make_store(tmp_path, clock)
    session_id, _ = store.create(UserIdentity(user_key="alice"))

    clock.advance(minutes=5)
    assert store.get(session_id) is not None
    clock.advance(minutes=11)
    assert store.get(session_id) is None


def test_session_absolute_expiry_wins(tmp_path: Path) -> None:
    clock = Clock()
    store = make_store(tmp_path, clock)
    session_id, _ = store.create(UserIdentity(user_key="alice"))

    for _ in range(5):
        clock.advance(minutes=9)
        assert store.get(session_id) is not None
    clock.advance(minutes=16)
    assert store.get(session_id) is None


def test_pending_authorization_is_single_use(tmp_path: Path) -> None:
    clock = Clock()
    store = make_store(tmp_path, clock)
    session_id, _ = store.create(UserIdentity(user_key="alice"))

    assert store.set_pending(session_id, "atlassian", {"state": "abc"}) is not None
    assert store.take_pending(session_id, "atlassian") == {"state": "abc"}
    assert store.take_pending(session_id, "atlassian") is None


def test_delete_removes_session(tmp_path: Path) -> None:
    clock = Clock()
    store = make_store(tmp_path, clock)
    session_id, _ = store.create(UserIdentity(user_key="alice"))
    store.delete(session_id)
    assert store.get(session_id) is None


def test_concurrent_pending_consumers_are_serialized(tmp_path: Path) -> None:
    class SlowStorage(JsonFileStorage):
        def __init__(self, root: Path) -> None:
            super().__init__(root)
            self.active_reads = 0
            self.max_active_reads = 0
            self.guard = threading.Lock()

        def read_json(self, key: str):
            with self.guard:
                self.active_reads += 1
                self.max_active_reads = max(self.max_active_reads, self.active_reads)
            try:
                time.sleep(0.03)
                return super().read_json(key)
            finally:
                with self.guard:
                    self.active_reads -= 1

    clock = Clock()
    storage = SlowStorage(tmp_path / "storage")
    store = SessionStore(
        storage,
        idle_timeout=timedelta(minutes=10),
        absolute_timeout=timedelta(hours=1),
        now=clock,
    )
    session_id, _ = store.create(UserIdentity(user_key="alice"))
    store.set_pending(session_id, "atlassian", {"state": "one-time"})
    start = threading.Barrier(2)

    def consume() -> dict[str, str] | None:
        start.wait()
        return store.take_pending(session_id, "atlassian")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _index: consume(), range(2)))

    assert results.count({"state": "one-time"}) == 1
    assert results.count(None) == 1
    assert storage.max_active_reads == 1
