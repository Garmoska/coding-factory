"""Persistence of final agent results; never prompts or private reasoning."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from ..execution.models import as_iso, parse_iso, utc_now
from ..execution.naming import canonical_execution_id, grouped_owner_hash
from ..storage.base import StorageBackend
from ..tools.redaction import SecretRedactor

_RUN_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


@dataclass
class AgentRunRecord:
    """The durable, minimal record of one agent invocation."""

    run_id: str
    execution_id: str
    owner_key: str
    agent_id: str
    status: str
    started_at: datetime
    finished_at: datetime
    attempts: int
    envelope: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    usage: dict[str, int] = field(default_factory=dict)
    model: str | None = None
    schema_version: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "execution_id": self.execution_id,
            "owner_key": self.owner_key,
            "agent_id": self.agent_id,
            "status": self.status,
            "started_at": as_iso(self.started_at),
            "finished_at": as_iso(self.finished_at),
            "attempts": self.attempts,
            "envelope": self.envelope,
            "error": self.error,
            "usage": dict(self.usage),
            "model": self.model,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AgentRunRecord:
        return cls(
            run_id=str(raw["run_id"]),
            execution_id=str(raw["execution_id"]),
            owner_key=str(raw["owner_key"]),
            agent_id=str(raw["agent_id"]),
            status=str(raw["status"]),
            started_at=parse_iso(str(raw["started_at"])),
            finished_at=parse_iso(str(raw["finished_at"])),
            attempts=int(raw.get("attempts", 1)),
            envelope=raw.get("envelope"),
            error=raw.get("error"),
            usage={
                str(key): value
                for key, value in (raw.get("usage") or {}).items()
                if isinstance(value, int) and not isinstance(value, bool)
            },
            model=raw.get("model"),
            schema_version=int(raw.get("schema_version", 1)),
        )


class AgentRunStore(Protocol):
    def save(self, record: AgentRunRecord) -> None:
        """Persist one final result (success or failure)."""


class JsonAgentRunStore:
    """Filesystem/JSON adapter behind the ``AgentRunStore`` interface."""

    def __init__(self, storage: StorageBackend, *, redactor: SecretRedactor | None = None) -> None:
        self._storage = storage
        self._redactor = redactor or SecretRedactor()

    def save(self, record: AgentRunRecord) -> None:
        execution_id = canonical_execution_id(record.execution_id)
        if not _RUN_ID_PATTERN.fullmatch(record.run_id):
            raise ValueError("Agent run ID must be a 32-character hex string.")
        payload = self._redactor.redact(record.to_dict())
        key = f"runtime/{grouped_owner_hash(record.owner_key)}/{execution_id}/{record.run_id}"
        self._storage.write_json(key, payload)

    @staticmethod
    def new_run_id() -> str:
        return uuid.uuid4().hex

    @staticmethod
    def now() -> datetime:
        return utc_now()
