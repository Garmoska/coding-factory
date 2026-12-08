"""Durable current Execution Plan records.

There is deliberately no plan-version history: a revision replaces the current
plan and increments ``revision`` while retaining the change note.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from ..execution.models import SCHEMA_VERSION, as_iso, parse_iso
from ..execution.naming import plan_key
from ..storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError
from ..tools.redaction import SecretRedactor

logger = logging.getLogger(__name__)


class PlanStoreError(Exception):
    """A current plan record could not be read or written."""


@dataclass
class PlanRecord:
    """Runtime metadata around one validated current plan."""

    plan_id: str
    execution_id: str
    owner_key: str
    revision: int
    plan: dict[str, Any]
    status: str
    created_at: datetime
    updated_at: datetime
    change_note: str | None = None
    attempts: int = 1
    model: str | None = None
    usage: dict[str, int] = field(default_factory=dict)
    generated_by: str = "PLANNER_AGENT"
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "plan_id": self.plan_id,
            "execution_id": self.execution_id,
            "owner_key": self.owner_key,
            "revision": self.revision,
            "plan": self.plan,
            "status": self.status,
            "created_at": as_iso(self.created_at),
            "updated_at": as_iso(self.updated_at),
            "change_note": self.change_note,
            "attempts": self.attempts,
            "model": self.model,
            "usage": dict(self.usage),
            "generated_by": self.generated_by,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PlanRecord:
        if int(raw.get("schema_version", 0)) != SCHEMA_VERSION:
            raise ValueError("Unsupported plan record schema version.")
        plan = raw.get("plan")
        if not isinstance(plan, dict):
            raise ValueError("The plan record has no plan object.")
        try:
            return cls(
                plan_id=str(raw["plan_id"]),
                execution_id=str(raw["execution_id"]),
                owner_key=str(raw["owner_key"]),
                revision=int(raw["revision"]),
                plan=plan,
                status=str(raw["status"]),
                created_at=parse_iso(str(raw["created_at"])),
                updated_at=parse_iso(str(raw["updated_at"])),
                change_note=raw.get("change_note"),
                attempts=int(raw.get("attempts", 1)),
                model=raw.get("model"),
                usage={
                    str(key): int(value)
                    for key, value in (raw.get("usage") or {}).items()
                    if isinstance(value, int) and not isinstance(value, bool)
                },
                generated_by=str(raw.get("generated_by", "PLANNER_AGENT")),
                schema_version=int(raw["schema_version"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Plan record is invalid: {exc}") from exc

    def to_public_dict(self) -> dict[str, Any]:
        """API representation; contains no credentials or prompts."""
        return {
            "plan_id": self.plan_id,
            "execution_id": self.execution_id,
            "revision": self.revision,
            "status": self.status,
            "plan": self.plan,
            "created_at": as_iso(self.created_at),
            "updated_at": as_iso(self.updated_at),
            "change_note": self.change_note,
            "attempts": self.attempts,
            "model": self.model,
            "usage": dict(self.usage),
            "generated_by": self.generated_by,
        }


class PlanStore(Protocol):
    """Business-logic contract for the current plan."""

    def save(self, record: PlanRecord) -> None:
        """Persist or replace the current plan record."""

    def get(self, *, user_key: str, execution_id: str) -> PlanRecord | None:
        """Return the current plan for one Execution, or ``None``."""


class JsonPlanStore:
    """Filesystem/JSON implementation of ``PlanStore``."""

    def __init__(
        self,
        storage: StorageBackend,
        *,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self._storage = storage
        self._redactor = redactor or SecretRedactor()

    def save(self, record: PlanRecord) -> None:
        try:
            key = plan_key(user_key=record.owner_key, execution_id=record.execution_id)
        except ValueError as exc:
            raise PlanStoreError("Invalid plan record identity.") from exc
        try:
            payload = record.to_dict()
            # Usage values are numeric metadata. The redactor treats keys such
            # as ``prompt_tokens`` as secret-like, which would replace counts
            # with a string; keep the numeric usage intact.
            usage = payload.pop("usage", {})
            payload = self._redactor.redact(payload)
            payload["usage"] = usage
            self._storage.write_json(key, payload)
        except Exception as exc:
            raise PlanStoreError("Could not persist the current plan.") from exc

    def get(self, *, user_key: str, execution_id: str) -> PlanRecord | None:
        try:
            key = plan_key(user_key=user_key, execution_id=execution_id)
        except ValueError:
            return None
        try:
            raw = self._storage.read_json(key)
        except StorageNotFoundError:
            return None
        except StorageCorruptionError as exc:
            logger.warning(
                "plan_record_corrupt",
                extra={"context": {"reason": type(exc).__name__}},
            )
            return None
        if not isinstance(raw, dict):
            return None
        try:
            return PlanRecord.from_dict(raw)
        except ValueError as exc:
            logger.warning(
                "plan_record_invalid",
                extra={"context": {"reason": type(exc).__name__}},
            )
            return None


__all__ = ["JsonPlanStore", "PlanRecord", "PlanStore", "PlanStoreError"]
