"""Append-only Execution History, independent from Workspaces.

History events are immutable, individually written JSON files. That avoids
read-modify-write races and guarantees History survives Workspace deletion.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Protocol

from ..storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError
from .models import SCHEMA_VERSION, ExecutionRecord, as_iso, utc_now
from .naming import canonical_execution_id, history_event_key, history_prefix

logger = logging.getLogger(__name__)


class ExecutionHistory(Protocol):
    """Business-logic contract for durable, ticket-grouped history."""

    def append(
        self,
        record: ExecutionRecord,
        event_type: str,
        *,
        at: datetime | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        """Append one immutable event."""

    def list_events(
        self, *, user_key: str, jira_issue_key: str, execution_id: str
    ) -> list[dict[str, Any]]:
        """Return the execution's events in recorded order."""


class JsonExecutionHistory:
    """Filesystem/JSON implementation of ``ExecutionHistory``."""

    def __init__(self, storage: StorageBackend) -> None:
        self._storage = storage

    def append(
        self,
        record: ExecutionRecord,
        event_type: str,
        *,
        at: datetime | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        recorded_at = at or utc_now()
        payload = {
            "schema_version": SCHEMA_VERSION,
            "event_type": event_type,
            "execution_id": record.execution_id,
            "owner": record.owner.to_dict(),
            "jira_issue_key": record.jira_issue_key,
            "status": record.status.value,
            "phase": record.phase,
            "recorded_at": as_iso(recorded_at),
            "details": dict(details or {}),
        }
        key = history_event_key(
            user_key=record.owner.user_key,
            jira_issue_key=record.jira_issue_key,
            event_id=uuid.uuid4().hex[:16],
        )
        self._storage.write_json(key, payload)

    def list_events(
        self, *, user_key: str, jira_issue_key: str, execution_id: str
    ) -> list[dict[str, Any]]:
        prefix = history_prefix(
            user_key=user_key,
            jira_issue_key=jira_issue_key,
        )
        canonical = canonical_execution_id(execution_id)
        events: list[dict[str, Any]] = []
        for key in self._storage.list_keys():
            if not key.startswith(f"{prefix}/"):
                continue
            try:
                raw = self._storage.read_json(key)
            except (StorageNotFoundError, StorageCorruptionError) as exc:
                logger.warning(
                    "history_event_corrupt",
                    extra={"context": {"key": key, "reason": type(exc).__name__}},
                )
                continue
            if isinstance(raw, dict) and str(raw.get("execution_id")) == canonical:
                events.append(raw)
        events.sort(key=lambda item: (str(item.get("recorded_at", "")), str(item)))
        return events
