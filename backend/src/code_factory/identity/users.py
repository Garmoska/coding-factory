"""Multi-user account model and local account store.

The open-source default remains a configured local user; additional local
accounts enable shared/remote deployments without presenting local identity as
SSO. Passwords are hashed with PBKDF2-HMAC-SHA256 (stdlib) and a per-user salt.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from ..storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError

_USERNAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_PBKDF2_ITERATIONS = 600_000
_PBKDF2_ALGORITHM = "pbkdf2_sha256"


def utc_now() -> datetime:
    return datetime.now(UTC)


def _as_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _key(prefix: str, value: str) -> str:
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    return f"users/{prefix}/{digest}"


def hash_password(password: str, *, iterations: int = _PBKDF2_ITERATIONS) -> str:
    """Hash a password with PBKDF2-HMAC-SHA256 and a random 16-byte salt."""
    if not password:
        raise ValueError("Password must not be empty.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "$".join(
        (
            _PBKDF2_ALGORITHM,
            str(iterations),
            base64.b64encode(salt).decode("ascii"),
            base64.b64encode(digest).decode("ascii"),
        )
    )


def verify_password(password: str, encoded: str | None) -> bool:
    """Constant-time password verification; unknown/malformed hashes fail closed."""
    if not password or not encoded:
        return False
    parts = encoded.split("$")
    if len(parts) != 4 or parts[0] != _PBKDF2_ALGORITHM:
        return False
    try:
        iterations = int(parts[1])
        salt = base64.b64decode(parts[2].encode("ascii"))
        expected = base64.b64decode(parts[3].encode("ascii"))
    except (ValueError, TypeError):
        return False
    if iterations <= 0 or not salt or not expected:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


class UserError(Exception):
    """Base class for user store errors."""


class UserAlreadyExists(UserError):
    """A user with the same identifier already exists."""


class InvalidUserInput(UserError):
    """User attributes failed validation."""


@dataclass
class User:
    """One Code Factory user account.

    ``user_id`` is the stable internal key used for ownership, token storage,
    sessions, and Execution history. ``auth_identity`` records which external
    or local identity authenticates this account.
    """

    user_id: str
    auth_identity: str
    provider: str = "local"
    username: str | None = None
    display_name: str | None = None
    status: str = "active"
    created_at: datetime = field(default_factory=utc_now)
    last_login_at: datetime | None = None
    password_hash: str | None = None
    policies: dict[str, Any] = field(default_factory=dict)
    integrations: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def is_active(self) -> bool:
        return self.status == "active"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "user_id": self.user_id,
            "auth_identity": self.auth_identity,
            "provider": self.provider,
            "username": self.username,
            "display_name": self.display_name,
            "status": self.status,
            "created_at": _as_iso(self.created_at),
            "last_login_at": _as_iso(self.last_login_at) if self.last_login_at else None,
            "password_hash": self.password_hash,
            "policies": dict(self.policies),
            "integrations": dict(self.integrations),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> User:
        try:
            if int(raw.get("schema_version", 0)) != 1:
                raise ValueError("Unsupported user schema version.")
            integrations = raw.get("integrations")
            return cls(
                user_id=str(raw["user_id"]),
                auth_identity=str(raw["auth_identity"]),
                provider=str(raw.get("provider", "local")),
                username=raw.get("username"),
                display_name=raw.get("display_name"),
                status=str(raw.get("status", "active")),
                created_at=_parse_iso(raw["created_at"]) or utc_now(),
                last_login_at=_parse_iso(raw.get("last_login_at")),
                password_hash=raw.get("password_hash"),
                policies=dict(raw.get("policies") or {}),
                integrations={
                    str(key): dict(value)
                    for key, value in (
                        integrations.items() if isinstance(integrations, dict) else ()
                    )
                    if isinstance(value, dict)
                },
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise UserError("User record is invalid.") from exc

    def to_public_dict(self) -> dict[str, Any]:
        """Safe representation: never includes password hashes or auth identity."""
        return {
            "user_id": self.user_id,
            "username": self.username,
            "display_name": self.display_name,
            "provider": self.provider,
            "status": self.status,
            "created_at": _as_iso(self.created_at),
            "last_login_at": _as_iso(self.last_login_at) if self.last_login_at else None,
            "policies": dict(self.policies),
            "integrations": dict(self.integrations),
        }


class UserStore:
    """Persist users through the storage abstraction with isolation by user ID."""

    def __init__(
        self,
        storage: StorageBackend,
        *,
        now: Callable[[], datetime] = utc_now,
        password_iterations: int = _PBKDF2_ITERATIONS,
    ) -> None:
        self._storage = storage
        self._now = now
        self._iterations = password_iterations
        self._lock = threading.RLock()

    def _read(self, user_id: str) -> User | None:
        try:
            raw = self._storage.read_json(_key("id", user_id))
        except StorageNotFoundError:
            return None
        except StorageCorruptionError as exc:
            raise UserError("User record is corrupt.") from exc
        return User.from_dict(raw)

    def _write(self, user: User) -> None:
        self._storage.write_json(_key("id", user.user_id), user.to_dict())
        self._storage.write_json(
            _key("identity", user.auth_identity),
            {"user_id": user.user_id},
        )

    def get_by_id(self, user_id: str) -> User | None:
        with self._lock:
            return self._read(user_id)

    def get_by_identity(self, auth_identity: str) -> User | None:
        with self._lock:
            try:
                index = self._storage.read_json(_key("identity", auth_identity))
            except StorageNotFoundError:
                return None
            except StorageCorruptionError as exc:
                raise UserError("User identity index is corrupt.") from exc
            user_id = index.get("user_id") if isinstance(index, dict) else None
            if not isinstance(user_id, str):
                return None
            return self._read(user_id)

    def list_users(self) -> list[User]:
        with self._lock:
            users: list[User] = []
            for key in self._storage.list_keys():
                if not key.startswith("users/id/"):
                    continue
                try:
                    raw = self._storage.read_json(key)
                except StorageCorruptionError:
                    continue
                try:
                    users.append(User.from_dict(raw))
                except UserError:
                    continue
            return sorted(users, key=lambda user: user.user_id)

    def _ensure_unique_identity(self, auth_identity: str) -> None:
        existing = self.get_by_identity(auth_identity)
        if existing is not None:
            raise UserAlreadyExists(f"User identity {auth_identity!r} already exists.")

    def create_local_user(
        self,
        username: str,
        password: str,
        *,
        display_name: str | None = None,
        policies: dict[str, Any] | None = None,
    ) -> User:
        """Create a password-backed local account. Admin/CLI operation."""
        normalized = username.strip().lower()
        if not _USERNAME_PATTERN.fullmatch(normalized):
            raise InvalidUserInput(
                "Username must be 2-64 chars: lowercase letters, digits, '.', '_' or '-'."
            )
        if not password or len(password) < 8 or len(password) > 256:
            raise InvalidUserInput("Password must be between 8 and 256 characters.")
        with self._lock:
            if self._read(normalized) is not None:
                raise UserAlreadyExists("Username already exists.")
            identity = f"local:{normalized}"
            self._ensure_unique_identity(identity)
            user = User(
                user_id=normalized,
                auth_identity=identity,
                provider="local",
                username=normalized,
                display_name=display_name,
                status="active",
                created_at=self._now(),
                password_hash=hash_password(password, iterations=self._iterations),
                policies=dict(policies or {"can_launch": True}),
            )
            self._write(user)
            return user

    def ensure_local_user(
        self,
        user_id: str,
        *,
        display_name: str | None = None,
        auth_identity: str | None = None,
        provider: str = "local",
    ) -> User:
        """Return the user or bootstrap the configured local identity once."""
        normalized = user_id.strip()
        if not normalized or len(normalized) > 128 or any(ch in normalized for ch in "\r\n\x00"):
            raise InvalidUserInput("User ID is invalid.")
        with self._lock:
            existing = self._read(normalized)
            if existing is not None:
                return existing
            identity = auth_identity or f"{provider}:{normalized}"
            indexed = self.get_by_identity(identity)
            if indexed is not None:
                return indexed
            user = User(
                user_id=normalized,
                auth_identity=identity,
                provider=provider,
                username=normalized if provider == "local" else None,
                display_name=display_name,
                status="active",
                created_at=self._now(),
                policies={"can_launch": True},
            )
            self._write(user)
            return user

    def authenticate_password(self, username: str, password: str) -> User | None:
        """Authenticate an active local account and record last login."""
        normalized = (username or "").strip().lower()
        with self._lock:
            user = self.get_by_identity(f"local:{normalized}") if normalized else None
            if user is None or not user.password_hash:
                # Keep timing close to the valid-user path so usernames cannot
                # be enumerated through response latency.
                hashlib.pbkdf2_hmac(
                    "sha256",
                    (password or "").encode("utf-8"),
                    b"\x00" * 16,
                    self._iterations,
                )
                return None
            if not verify_password(password, user.password_hash):
                return None
            if not user.is_active:
                return None
            user.last_login_at = self._now()
            self._write(user)
            return user

    def record_login(self, user_id: str) -> User | None:
        with self._lock:
            user = self._read(user_id)
            if user is None or not user.is_active:
                return None
            user.last_login_at = self._now()
            self._write(user)
            return user

    def set_status(self, user_id: str, status: str) -> User:
        if status not in {"active", "disabled"}:
            raise InvalidUserInput("Status must be 'active' or 'disabled'.")
        with self._lock:
            user = self._read(user_id)
            if user is None:
                raise UserError("User not found.")
            user.status = status
            self._write(user)
            return user

    def update_integration(
        self, user_id: str, provider: str, metadata: dict[str, Any]
    ) -> User | None:
        """Store non-secret integration display metadata for a user."""
        with self._lock:
            user = self._read(user_id)
            if user is None:
                return None
            user.integrations[provider] = dict(metadata)
            self._write(user)
            return user

    def remove_integration(self, user_id: str, provider: str) -> User | None:
        with self._lock:
            user = self._read(user_id)
            if user is None:
                return None
            user.integrations.pop(provider, None)
            self._write(user)
            return user
