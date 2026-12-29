"""Server-side sessions with opaque identifiers and CSRF tokens.

Session state never lives in the browser cookie. The cookie carries only an
opaque random identifier; the record is persisted through the storage
abstraction.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from ..storage.base import StorageBackend, StorageNotFoundError
from .base import UserIdentity


def utc_now() -> datetime:
    return datetime.now(UTC)


def _as_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


@dataclass
class Session:
    """One authenticated browser session."""

    user_key: str
    display_name: str | None
    provider: str
    created_at: datetime
    last_seen: datetime
    expires_at: datetime
    csrf_token: str
    pending: dict[str, Any] = field(default_factory=dict)
    oauth_completed: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_key": self.user_key,
            "display_name": self.display_name,
            "provider": self.provider,
            "created_at": _as_iso(self.created_at),
            "last_seen": _as_iso(self.last_seen),
            "expires_at": _as_iso(self.expires_at),
            "csrf_token": self.csrf_token,
            "pending": self.pending,
            "oauth_completed": self.oauth_completed,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Session:
        completed = raw.get("oauth_completed")
        return cls(
            user_key=str(raw["user_key"]),
            display_name=raw.get("display_name"),
            provider=str(raw.get("provider", "local")),
            created_at=_parse_iso(raw["created_at"]),
            last_seen=_parse_iso(raw["last_seen"]),
            expires_at=_parse_iso(raw["expires_at"]),
            csrf_token=str(raw["csrf_token"]),
            pending=dict(raw.get("pending") or {}),
            oauth_completed={
                str(provider): str(attempt)
                for provider, attempt in (completed.items() if isinstance(completed, dict) else ())
            },
        )


@dataclass
class _SessionLock:
    lock: threading.RLock = field(default_factory=threading.RLock)
    users: int = 0


class SessionStore:
    """Persist sessions behind the storage interface."""

    def __init__(
        self,
        storage: StorageBackend,
        *,
        idle_timeout: timedelta,
        absolute_timeout: timedelta,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._storage = storage
        self._idle_timeout = idle_timeout
        self._absolute_timeout = absolute_timeout
        self._now = now
        self._lock_registry = threading.Lock()
        self._session_locks: dict[str, _SessionLock] = {}

    @contextmanager
    def _locked(self, session_id: str) -> Iterator[None]:
        key = self._key(session_id)
        with self._lock_registry:
            entry = self._session_locks.get(key)
            if entry is None:
                entry = _SessionLock()
                self._session_locks[key] = entry
            entry.users += 1
        try:
            with entry.lock:
                yield
        finally:
            with self._lock_registry:
                entry.users -= 1
                if entry.users == 0:
                    self._session_locks.pop(key, None)

    @staticmethod
    def _key(session_id: str) -> str:
        digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        return f"sessions/{digest}"

    def _save(self, session_id: str, session: Session) -> None:
        self._storage.write_json(self._key(session_id), session.to_dict())

    def _delete_quietly(self, session_id: str) -> None:
        try:
            self._storage.delete(self._key(session_id))
        except StorageNotFoundError:
            pass

    def create(self, user: UserIdentity) -> tuple[str, Session]:
        """Create a session and return the opaque ID and record."""
        now = self._now()
        session_id = secrets.token_urlsafe(32)
        session = Session(
            user_key=user.user_key,
            display_name=user.display_name,
            provider=user.provider,
            created_at=now,
            last_seen=now,
            expires_at=now + min(self._idle_timeout, self._absolute_timeout),
            csrf_token=secrets.token_urlsafe(32),
        )
        self._save(session_id, session)
        return session_id, session

    def get(self, session_id: str) -> Session | None:
        """Return a live session, refreshing its idle expiry."""
        with self._locked(session_id):
            return self._get_locked(session_id)

    def _get_locked(self, session_id: str) -> Session | None:
        try:
            raw = self._storage.read_json(self._key(session_id))
        except StorageNotFoundError:
            return None
        session = Session.from_dict(raw)
        now = self._now()
        if now >= session.expires_at:
            self._delete_quietly(session_id)
            return None

        session.last_seen = now
        session.expires_at = min(
            now + self._idle_timeout,
            session.created_at + self._absolute_timeout,
        )
        self._save(session_id, session)
        return session

    def delete(self, session_id: str) -> None:
        with self._locked(session_id):
            self._delete_quietly(session_id)

    def set_pending(
        self, session_id: str, provider: str, pending: dict[str, Any]
    ) -> Session | None:
        """Store a one-time pending authorization for a provider."""
        with self._locked(session_id):
            session = self._get_locked(session_id)
            if session is None:
                return None
            session.pending[provider] = pending
            self._save(session_id, session)
            return session

    def take_pending(self, session_id: str, provider: str) -> dict[str, Any] | None:
        """Remove and return a pending authorization (one-time use)."""
        with self._locked(session_id):
            session = self._get_locked(session_id)
            if session is None:
                return None
            pending = session.pending.pop(provider, None)
            self._save(session_id, session)
            return pending

    def mark_oauth_completed(self, session_id: str, provider: str, attempt: str) -> bool:
        """Record that the OAuth attempt identified by its state completed."""
        if not attempt:
            return False
        with self._locked(session_id):
            session = self._get_locked(session_id)
            if session is None:
                return False
            session.oauth_completed[provider] = attempt
            self._save(session_id, session)
            return True

    def oauth_attempt_completed(self, session_id: str, provider: str, attempt: str) -> bool:
        """Return whether the specific OAuth attempt completed for this session."""
        if not attempt:
            return False
        with self._locked(session_id):
            session = self._get_locked(session_id)
            if session is None:
                return False
            completed = session.oauth_completed.get(provider)
            return bool(completed and secrets.compare_digest(completed, attempt))

    # ---- own-session management -----------------------------------------

    @staticmethod
    def session_ref(session_id: str) -> str:
        """Return a non-secret reference for a session (never the cookie value)."""
        return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]

    def _iter_live_sessions(self) -> Iterator[tuple[str, str, Session]]:
        """Yield (storage key, session ref, session) for non-expired sessions."""
        now = self._now()
        for key in self._storage.list_keys():
            if not key.startswith("sessions/"):
                continue
            try:
                raw = self._storage.read_json(key)
            except StorageNotFoundError:
                continue
            except Exception:
                continue
            try:
                session = Session.from_dict(raw)
            except (KeyError, TypeError, ValueError):
                continue
            if now >= session.expires_at:
                continue
            yield key, key.rsplit("/", 1)[-1][:24], session

    def list_user_sessions(
        self, user_key: str, *, current_session_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Return safe metadata for this user's live sessions."""
        current_ref = self.session_ref(current_session_id) if current_session_id else None
        rows: list[dict[str, Any]] = []
        for _key, ref, session in self._iter_live_sessions():
            if session.user_key != user_key:
                continue
            rows.append(
                {
                    "ref": ref,
                    "current": bool(current_ref and secrets.compare_digest(ref, current_ref)),
                    "provider": session.provider,
                    "display_name": session.display_name,
                    "created_at": _as_iso(session.created_at),
                    "last_seen_at": _as_iso(session.last_seen),
                    "expires_at": _as_iso(session.expires_at),
                }
            )
        rows.sort(key=lambda row: row["created_at"])
        return rows

    def revoke_user_session(
        self,
        user_key: str,
        ref: str,
        *,
        current_session_id: str | None = None,
    ) -> tuple[bool, bool]:
        """Revoke one owned session by its non-secret ref.

        Returns ``(revoked, was_current)`` where ``was_current`` tells the caller
        whether the revoked session was the active cookie-bearing session.
        """
        if not ref or len(ref) != 24:
            return False, False
        current_ref = self.session_ref(current_session_id) if current_session_id else None
        revoked = False
        was_current = False
        for key, candidate_ref, session in list(self._iter_live_sessions()):
            if session.user_key != user_key:
                continue
            if not secrets.compare_digest(candidate_ref, ref):
                continue
            try:
                self._storage.delete(key)
            except StorageNotFoundError:
                pass
            revoked = True
            if current_ref and secrets.compare_digest(candidate_ref, current_ref):
                was_current = True
            break
        return revoked, was_current

    def revoke_all_user_sessions(self, user_key: str, *, keep_session_id: str | None = None) -> int:
        """Revoke every session for this user except an optional kept session."""
        keep_ref = self.session_ref(keep_session_id) if keep_session_id else None
        revoked = 0
        for key, ref, session in list(self._iter_live_sessions()):
            if session.user_key != user_key:
                continue
            if keep_ref and secrets.compare_digest(ref, keep_ref):
                continue
            try:
                self._storage.delete(key)
            except StorageNotFoundError:
                continue
            revoked += 1
        return revoked
