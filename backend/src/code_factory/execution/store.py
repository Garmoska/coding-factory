"""Execution record storage behind an interface, with a JSON adapter."""

from __future__ import annotations

import logging
from typing import Protocol

from ..storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError
from .models import ExecutionRecord, ExecutionRecordError
from .naming import canonical_execution_id, execution_key

logger = logging.getLogger(__name__)


class ExecutionStoreError(Exception):
    """A durable Execution record could not be read or written."""


class ExecutionStore(Protocol):
    """Business-logic contract; independent of the JSON file layout."""

    def create(self, record: ExecutionRecord) -> None:
        """Persist a new record, refusing to overwrite an existing ID."""

    def save(self, record: ExecutionRecord) -> None:
        """Replace an existing record atomically."""

    def get(self, execution_id: str) -> ExecutionRecord | None:
        """Return a record or ``None``."""

    def list_all(self) -> list[ExecutionRecord]:
        """Return all readable records; corrupt records are logged and skipped."""

    def list_for_owner(self, user_key: str) -> list[ExecutionRecord]:
        """Return the user's records, newest first."""


class JsonExecutionStore:
    """Filesystem/JSON implementation of ``ExecutionStore``."""

    def __init__(self, storage: StorageBackend) -> None:
        self._storage = storage

    def create(self, record: ExecutionRecord) -> None:
        key = execution_key(record.execution_id)
        if self._storage.exists(key):
            raise ExecutionStoreError(f"Execution {record.execution_id} already exists.")
        self.save(record)

    def save(self, record: ExecutionRecord) -> None:
        self._storage.write_json(execution_key(record.execution_id), record.to_dict())

    def get(self, execution_id: str) -> ExecutionRecord | None:
        try:
            key = execution_key(execution_id)
        except ValueError:
            return None
        try:
            raw = self._storage.read_json(key)
        except StorageNotFoundError:
            return None
        except StorageCorruptionError as exc:
            raise ExecutionStoreError(f"Execution {execution_id} is corrupt.") from exc
        try:
            return ExecutionRecord.from_dict(raw)
        except ExecutionRecordError as exc:
            raise ExecutionStoreError(f"Execution {execution_id} is corrupt.") from exc

    def list_all(self) -> list[ExecutionRecord]:
        records: list[ExecutionRecord] = []
        for key in self._storage.list_keys():
            if not key.startswith("executions/"):
                continue
            try:
                raw = self._storage.read_json(key)
                records.append(ExecutionRecord.from_dict(raw))
            except (StorageCorruptionError, ExecutionRecordError) as exc:
                # Never delete or silently rewrite a corrupt record; surface it
                # in logs and continue so one bad file cannot block recovery.
                logger.warning(
                    "execution_record_corrupt",
                    extra={"context": {"key": key, "reason": type(exc).__name__}},
                )
        records.sort(key=lambda item: item.created_at, reverse=True)
        return records

    def list_for_owner(self, user_key: str) -> list[ExecutionRecord]:
        return [record for record in self.list_all() if record.owner.user_key == user_key]

    # Kept for callers that need a validated ID without a record lookup.
    @staticmethod
    def canonical_id(execution_id: str) -> str:
        return canonical_execution_id(execution_id)
