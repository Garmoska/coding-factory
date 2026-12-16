"""Durable INIT operation records, separate from Ticket Execution state."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

from ..execution.models import SCHEMA_VERSION, as_iso, parse_iso
from ..execution.naming import init_key
from ..storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError

logger = logging.getLogger(__name__)


class InitStatus(StrEnum):
    """INIT has its own status vocabulary, separate from Execution states."""

    NOT_REQUIRED = "not_required"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class InitRecord:
    """One INIT operation tied to a Ticket Execution."""

    init_id: str
    execution_id: str
    owner_key: str
    status: InitStatus
    trigger: str | None
    started_at: datetime
    finished_at: datetime | None = None
    profile_path: str | None = None
    profile_last_updated: str | None = None
    profile_sha256: str | None = None
    profile_bytes: int | None = None
    error: dict[str, Any] | None = None
    diagnostics: list[str] = field(default_factory=list)
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "init_id": self.init_id,
            "execution_id": self.execution_id,
            "owner_key": self.owner_key,
            "status": self.status.value,
            "trigger": self.trigger,
            "started_at": as_iso(self.started_at),
            "finished_at": as_iso(self.finished_at) if self.finished_at else None,
            "profile_path": self.profile_path,
            "profile_last_updated": self.profile_last_updated,
            "profile_sha256": self.profile_sha256,
            "profile_bytes": self.profile_bytes,
            "error": self.error,
            "diagnostics": list(self.diagnostics),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> InitRecord:
        if int(raw.get("schema_version", 0)) != SCHEMA_VERSION:
            raise ValueError("Unsupported INIT record schema version.")
        finished_at = raw.get("finished_at")
        try:
            return cls(
                init_id=str(raw["init_id"]),
                execution_id=str(raw["execution_id"]),
                owner_key=str(raw["owner_key"]),
                status=InitStatus(str(raw["status"])),
                trigger=raw.get("trigger"),
                started_at=parse_iso(raw["started_at"]),
                finished_at=parse_iso(finished_at) if finished_at else None,
                profile_path=raw.get("profile_path"),
                profile_last_updated=raw.get("profile_last_updated"),
                profile_sha256=raw.get("profile_sha256"),
                profile_bytes=raw.get("profile_bytes"),
                error=raw.get("error"),
                diagnostics=[str(item) for item in (raw.get("diagnostics") or [])],
                schema_version=int(raw["schema_version"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"INIT record is invalid: {exc}") from exc

    def to_public_dict(self) -> dict[str, Any]:
        """API representation; contains no credentials or file contents."""
        return {
            "init_id": self.init_id,
            "execution_id": self.execution_id,
            "status": self.status.value,
            "trigger": self.trigger,
            "started_at": as_iso(self.started_at),
            "finished_at": as_iso(self.finished_at) if self.finished_at else None,
            "profile_path": self.profile_path,
            "profile_last_updated": self.profile_last_updated,
            "profile_sha256": self.profile_sha256,
            "profile_bytes": self.profile_bytes,
            "error": self.error,
            "diagnostics": list(self.diagnostics),
        }


class InitStore(Protocol):
    """Business-logic contract for INIT records."""

    def save(self, record: InitRecord) -> None:
        """Persist or replace the INIT record for its Execution."""

    def get(self, *, user_key: str, execution_id: str) -> InitRecord | None:
        """Return the INIT record for one Execution, or ``None``."""


class InitStoreError(Exception):
    """An INIT record could not be read or written."""


class JsonInitStore:
    """Filesystem/JSON implementation of ``InitStore``."""

    def __init__(self, storage: StorageBackend) -> None:
        self._storage = storage

    def save(self, record: InitRecord) -> None:
        try:
            key = init_key(user_key=record.owner_key, execution_id=record.execution_id)
        except ValueError as exc:
            raise InitStoreError("Invalid INIT record identity.") from exc
        try:
            self._storage.write_json(key, record.to_dict())
        except Exception as exc:
            raise InitStoreError("Could not persist the INIT record.") from exc

    def get(self, *, user_key: str, execution_id: str) -> InitRecord | None:
        try:
            key = init_key(user_key=user_key, execution_id=execution_id)
        except ValueError:
            return None
        try:
            raw = self._storage.read_json(key)
        except StorageNotFoundError:
            return None
        except StorageCorruptionError as exc:
            logger.warning(
                "init_record_corrupt",
                extra={"context": {"reason": type(exc).__name__}},
            )
            return None
        if not isinstance(raw, dict):
            return None
        try:
            return InitRecord.from_dict(raw)
        except ValueError as exc:
            logger.warning(
                "init_record_invalid",
                extra={"context": {"reason": type(exc).__name__}},
            )
            return None


__all__ = [
    "InitRecord",
    "InitStatus",
    "InitStore",
    "InitStoreError",
    "JsonInitStore",
]
