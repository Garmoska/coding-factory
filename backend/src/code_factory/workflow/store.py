"""Durable workflow results: stage reports, verdicts, and blocking findings.

The Agent Run Store remains the canonical per-invocation record. This store
provides one workflow-level record per Execution so History/UI can inspect the
role sequence without reconstructing it from individual run files.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from ..execution.models import SCHEMA_VERSION, as_iso, parse_iso
from ..execution.naming import canonical_execution_id, workflow_key
from ..storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError
from ..tools.redaction import SecretRedactor

logger = logging.getLogger(__name__)


class WorkflowStoreError(Exception):
    """A workflow record could not be read or written."""


@dataclass
class WorkflowStageRecord:
    agent_id: str
    order: int
    run_id: str | None
    status: str
    summary: str
    report_markdown: str
    structured_result: dict[str, Any]
    errors: list[str] = field(default_factory=list)
    requested_plan_revision: bool = False
    review_verdict: str | None = None
    tests_passed: bool | None = None
    review_round: int | None = None
    plan_revision: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "order": self.order,
            "run_id": self.run_id,
            "status": self.status,
            "summary": self.summary,
            "report_markdown": self.report_markdown,
            "structured_result": dict(self.structured_result),
            "errors": list(self.errors),
            "requested_plan_revision": self.requested_plan_revision,
            "review_verdict": self.review_verdict,
            "tests_passed": self.tests_passed,
            "review_round": self.review_round,
            "plan_revision": self.plan_revision,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> WorkflowStageRecord:
        return cls(
            agent_id=str(raw["agent_id"]),
            order=int(raw["order"]),
            run_id=raw.get("run_id"),
            status=str(raw["status"]),
            summary=str(raw.get("summary", "")),
            report_markdown=str(raw.get("report_markdown", "")),
            structured_result=dict(raw.get("structured_result") or {}),
            errors=[str(item) for item in (raw.get("errors") or [])],
            requested_plan_revision=bool(raw.get("requested_plan_revision", False)),
            review_verdict=raw.get("review_verdict"),
            tests_passed=raw.get("tests_passed"),
            review_round=raw.get("review_round"),
            plan_revision=int(raw.get("plan_revision", 1)),
        )


@dataclass
class WorkflowRecord:
    workflow_id: str
    execution_id: str
    owner_key: str
    plan_id: str
    plan_revision: int
    status: str
    started_at: datetime
    finished_at: datetime | None
    review_rounds: int
    stages: list[WorkflowStageRecord]
    blocking_findings: list[dict[str, Any]] = field(default_factory=list)
    error: dict[str, Any] | None = None
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "workflow_id": self.workflow_id,
            "execution_id": self.execution_id,
            "owner_key": self.owner_key,
            "plan_id": self.plan_id,
            "plan_revision": self.plan_revision,
            "status": self.status,
            "started_at": as_iso(self.started_at),
            "finished_at": as_iso(self.finished_at) if self.finished_at is not None else None,
            "review_rounds": self.review_rounds,
            "stages": [stage.to_dict() for stage in self.stages],
            "blocking_findings": [dict(item) for item in self.blocking_findings],
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> WorkflowRecord:
        if int(raw.get("schema_version", 0)) != SCHEMA_VERSION:
            raise ValueError("Unsupported workflow record schema version.")
        return cls(
            workflow_id=str(raw["workflow_id"]),
            execution_id=str(raw["execution_id"]),
            owner_key=str(raw["owner_key"]),
            plan_id=str(raw["plan_id"]),
            plan_revision=int(raw["plan_revision"]),
            status=str(raw["status"]),
            started_at=parse_iso(str(raw["started_at"])),
            finished_at=(
                parse_iso(str(raw["finished_at"])) if raw.get("finished_at") is not None else None
            ),
            review_rounds=int(raw.get("review_rounds", 0)),
            stages=[
                WorkflowStageRecord.from_dict(item)
                for item in (raw.get("stages") or [])
                if isinstance(item, dict)
            ],
            blocking_findings=[dict(item) for item in (raw.get("blocking_findings") or [])],
            error=raw.get("error"),
            schema_version=int(raw["schema_version"]),
        )

    def to_public_dict(self) -> dict[str, Any]:
        """API representation; no credentials or private reasoning."""
        return {
            "workflow_id": self.workflow_id,
            "execution_id": self.execution_id,
            "plan_id": self.plan_id,
            "plan_revision": self.plan_revision,
            "status": self.status,
            "started_at": as_iso(self.started_at),
            "finished_at": as_iso(self.finished_at) if self.finished_at is not None else None,
            "review_rounds": self.review_rounds,
            "stages": [stage.to_dict() for stage in self.stages],
            "blocking_findings": [dict(item) for item in self.blocking_findings],
            "error": self.error,
            "generated_by": "RUNTIME",
        }


class WorkflowStore(Protocol):
    def save(self, record: WorkflowRecord) -> None:
        """Persist or replace the workflow record for one Execution."""

    def get(self, *, user_key: str, execution_id: str) -> WorkflowRecord | None:
        """Return the workflow record for one Execution, or ``None``."""


class JsonWorkflowStore:
    """Filesystem/JSON implementation of ``WorkflowStore``."""

    def __init__(
        self,
        storage: StorageBackend,
        *,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self._storage = storage
        self._redactor = redactor or SecretRedactor()

    def save(self, record: WorkflowRecord) -> None:
        try:
            key = workflow_key(user_key=record.owner_key, execution_id=record.execution_id)
        except ValueError as exc:
            raise WorkflowStoreError("Invalid workflow record identity.") from exc
        try:
            payload = self._redactor.redact(record.to_dict())
            self._storage.write_json(key, payload)
        except Exception as exc:
            raise WorkflowStoreError("Could not persist the workflow record.") from exc

    def get(self, *, user_key: str, execution_id: str) -> WorkflowRecord | None:
        try:
            key = workflow_key(user_key=user_key, execution_id=execution_id)
            canonical = canonical_execution_id(execution_id)
        except ValueError:
            return None
        try:
            raw = self._storage.read_json(key)
        except StorageNotFoundError:
            return None
        except StorageCorruptionError as exc:
            logger.warning(
                "workflow_record_corrupt",
                extra={"context": {"reason": type(exc).__name__}},
            )
            return None
        if not isinstance(raw, dict) or str(raw.get("execution_id")) != canonical:
            return None
        try:
            return WorkflowRecord.from_dict(raw)
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning(
                "workflow_record_invalid",
                extra={"context": {"reason": type(exc).__name__}},
            )
            return None


__all__ = [
    "JsonWorkflowStore",
    "WorkflowRecord",
    "WorkflowStageRecord",
    "WorkflowStore",
    "WorkflowStoreError",
]
