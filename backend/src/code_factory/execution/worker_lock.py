"""Atomic global Worker lock and durable claim metadata.

The lock is an operating-system advisory lock (``msvcrt.locking`` on Windows,
``fcntl.flock`` on POSIX) held for the life of one claimed Execution. The OS
releases it automatically when the process dies, so a crash never leaves a
permanent stale lock. The lock file itself is never deleted, because deleting
and recreating a lock file is racy.

The claim metadata is written *while the lock is held* and cleared *before* the
lock is released, so a new owner cannot be overwritten by the previous one.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from ..storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError
from .models import SCHEMA_VERSION, as_iso, parse_iso

if sys.platform == "win32":
    import msvcrt
else:  # pragma: no cover - platform-specific
    import fcntl

logger = logging.getLogger(__name__)

_CLAIM_KEY = "worker/current"


class WorkerLockError(Exception):
    """The global Worker lock could not be acquired or released."""


class WorkerLock:
    """Cross-process exclusive lock held for one active Execution."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        self._fd: int | None = None

    @property
    def path(self) -> Path:
        return self._path

    @property
    def held(self) -> bool:
        return self._fd is not None

    def try_acquire(self) -> bool:
        """Attempt a non-blocking exclusive claim. Never waits."""
        if self._fd is not None:
            return True
        self._path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"\0")
                os.fsync(descriptor)
            os.lseek(descriptor, 0, os.SEEK_SET)
            if sys.platform == "win32":
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            else:  # pragma: no cover - platform-specific
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(descriptor)
            return False
        self._fd = descriptor
        return True

    def release(self) -> None:
        descriptor = self._fd
        self._fd = None
        if descriptor is None:
            return
        try:
            os.lseek(descriptor, 0, os.SEEK_SET)
            if sys.platform == "win32":
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            else:  # pragma: no cover - platform-specific
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        except OSError:
            logger.warning("worker_lock_release_failed", extra={"context": {}})
        finally:
            os.close(descriptor)


@dataclass(frozen=True)
class WorkerClaim:
    """Durable description of the currently active Execution."""

    execution_id: str
    owner_key: str
    jira_issue_key: str
    repository_full_name: str
    phase: str | None
    started_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "execution_id": self.execution_id,
            "owner_key": self.owner_key,
            "jira_issue_key": self.jira_issue_key,
            "repository_full_name": self.repository_full_name,
            "phase": self.phase,
            "started_at": as_iso(self.started_at),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> WorkerClaim:
        if int(raw.get("schema_version", 0)) != SCHEMA_VERSION:
            raise WorkerLockError("Unsupported worker claim schema version.")
        return cls(
            execution_id=str(raw["execution_id"]),
            owner_key=str(raw["owner_key"]),
            jira_issue_key=str(raw["jira_issue_key"]),
            repository_full_name=str(raw["repository_full_name"]),
            phase=raw.get("phase"),
            started_at=parse_iso(raw["started_at"]),
        )


class WorkerClaimStore:
    """Persist the claim metadata through the storage abstraction."""

    def __init__(self, storage: StorageBackend) -> None:
        self._storage = storage

    def write(self, claim: WorkerClaim) -> None:
        self._storage.write_json(_CLAIM_KEY, claim.to_dict())

    def read(self) -> WorkerClaim | None:
        try:
            raw = self._storage.read_json(_CLAIM_KEY)
        except StorageNotFoundError:
            return None
        except StorageCorruptionError:
            logger.warning("worker_claim_corrupt", extra={"context": {}})
            return None
        try:
            return WorkerClaim.from_dict(raw)
        except (WorkerLockError, KeyError, TypeError, ValueError):
            logger.warning("worker_claim_invalid", extra={"context": {}})
            return None

    def clear(self) -> None:
        try:
            self._storage.delete(_CLAIM_KEY)
        except StorageNotFoundError:
            pass


class WorkerGuard:
    """Combine the OS lock, durable claim, and an in-process mutex."""

    def __init__(self, lock: WorkerLock, claims: WorkerClaimStore) -> None:
        self._lock = lock
        self._claims = claims
        self._mutex = threading.Lock()
        self._claim: WorkerClaim | None = None
        self._recovery = False

    @property
    def lock_path(self) -> Path:
        return self._lock.path

    def try_claim(self, claim: WorkerClaim) -> bool:
        with self._mutex:
            if self._claim is not None or self._recovery:
                return False
            if not self._lock.try_acquire():
                return False
            try:
                self._claims.write(claim)
            except Exception:
                self._lock.release()
                raise
            self._claim = claim
            return True

    def update_phase(self, execution_id: str, phase: str | None) -> bool:
        with self._mutex:
            if self._claim is None or self._claim.execution_id != execution_id:
                return False
            # Keep the in-process view accurate even if the advisory claim file
            # cannot be rewritten; the durable Execution record is canonical.
            self._claim = replace(self._claim, phase=phase)
            self._claims.write(self._claim)
            return True

    def release(self, execution_id: str | None = None) -> bool:
        with self._mutex:
            if self._claim is None:
                return False
            if execution_id is not None and self._claim.execution_id != execution_id:
                return False
            try:
                self._claims.clear()
            except Exception:
                logger.warning("worker_claim_clear_failed", extra={"context": {}})
            finally:
                self._claim = None
                self._lock.release()
            return True

    def current(self) -> WorkerClaim | None:
        with self._mutex:
            return self._claim

    def observe(self) -> WorkerClaim | None:
        """Return the active claim, including one held by another process.

        If the lock is free, any leftover claim is stale and is ignored.
        """
        with self._mutex:
            if self._claim is not None:
                return self._claim
        probe = WorkerLock(self._lock.path)
        if probe.try_acquire():
            probe.release()
            return None
        return self._claims.read()

    def acquire_recovery(self) -> bool:
        """Acquire the lock exclusively to perform startup recovery."""
        with self._mutex:
            if self._claim is not None or self._recovery:
                return False
            if not self._lock.try_acquire():
                return False
            self._recovery = True
            return True

    def release_recovery(self) -> None:
        with self._mutex:
            if not self._recovery:
                return
            try:
                self._claims.clear()
            except Exception:
                logger.warning("worker_claim_clear_failed", extra={"context": {}})
            finally:
                self._recovery = False
                self._lock.release()

    def release_on_shutdown(self) -> None:
        """Release an active claim without changing the execution status.

        The durable record remains ``Running``; the next startup marks it
        ``Interrupted``. This mirrors a crash, as required by the lifecycle.
        """
        with self._mutex:
            if self._claim is not None:
                try:
                    self._claims.clear()
                except Exception:
                    logger.warning("worker_claim_clear_failed", extra={"context": {}})
                self._claim = None
                self._lock.release()
            if self._recovery:
                self._recovery = False
                self._lock.release()
