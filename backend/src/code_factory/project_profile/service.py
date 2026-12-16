"""INIT operation: freshness decision, full regeneration, and result status."""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from ..execution.cancellation import CancellationController
from ..execution.models import utc_now
from .analyzer import analyze_repository
from .profile import (
    PROFILE_FILENAME,
    ProfileFormatError,
    decide_init,
    profile_path,
    validate_profile,
)
from .store import InitRecord, InitStatus, InitStore

logger = logging.getLogger(__name__)

Analyzer = Callable[..., str]


class InitFailure(Exception):
    """INIT could not complete; the Ticket Execution must not start."""

    def __init__(
        self,
        message: str,
        *,
        record: InitRecord,
        cancelled: bool = False,
    ) -> None:
        self.message = message
        self.record = record
        self.cancelled = cancelled
        super().__init__(message)


def _atomic_write(target: Path, content: str) -> None:
    """Write the profile atomically, leaving the old file untouched on failure."""
    descriptor, temporary = tempfile.mkstemp(
        prefix=".CODE_FACTORY.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


class InitService:
    """Run INIT in a Workspace with its own durable status/result."""

    def __init__(
        self,
        store: InitStore,
        *,
        now: Callable[[], datetime] = utc_now,
        analyzer: Analyzer = analyze_repository,
    ) -> None:
        self._store = store
        self._now = now
        self._analyzer = analyzer

    def get(self, *, user_key: str, execution_id: str) -> InitRecord | None:
        return self._store.get(user_key=user_key, execution_id=execution_id)

    def run_if_needed(
        self,
        *,
        workspace_path: Path | str,
        owner_key: str,
        execution_id: str,
        repository_full_name: str,
        issue_key: str,
        default_branch: str,
        task_branch: str,
        branch_created: bool,
        convention_description: str,
        convention_source: str,
        cancellation: CancellationController | None = None,
    ) -> InitRecord:
        """Regenerate the profile when missing/stale, or record ``not_required``."""
        started_at = self._now()
        target = profile_path(workspace_path)
        decision = decide_init(target, today=started_at.date())
        record = InitRecord(
            init_id=str(uuid.uuid4()),
            execution_id=execution_id,
            owner_key=owner_key,
            status=InitStatus.NOT_REQUIRED if not decision.required else InitStatus.RUNNING,
            trigger=decision.reason,
            started_at=started_at,
            profile_path=str(target),
        )

        if not decision.required:
            self._capture_existing_profile(record, target, decision.last_updated)
            record.finished_at = self._now()
            self._save(record)
            return record

        try:
            # Persist the running status before doing work so diagnostics
            # survive a crash.
            self._save(record)
            if cancellation is not None and cancellation.is_cancelled:
                raise _Cancelled()

            generated = self._analyzer(
                workspace_path,
                repository_full_name=repository_full_name,
                issue_key=issue_key,
                default_branch=default_branch,
                task_branch=task_branch,
                branch_created=branch_created,
                convention_description=convention_description,
                convention_source=convention_source,
                updated=started_at.date(),
            )
            if cancellation is not None and cancellation.is_cancelled:
                raise _Cancelled()
            validate_profile(generated)
            _atomic_write(target, generated)

            encoded = generated.encode("utf-8")
            record.status = InitStatus.COMPLETED
            record.finished_at = self._now()
            record.profile_last_updated = started_at.date().isoformat()
            record.profile_sha256 = hashlib.sha256(encoded).hexdigest()
            record.profile_bytes = len(encoded)
            self._save(record)
            return record
        except _Cancelled:
            record.status = InitStatus.CANCELLED
            record.finished_at = self._now()
            record.error = {
                "code": "cancelled",
                "message": "The INIT operation was cancelled.",
            }
            self._save_best_effort(record)
            raise InitFailure(
                "The INIT operation was cancelled.",
                record=record,
                cancelled=True,
            ) from None
        except Exception as exc:
            cancelled = cancellation is not None and cancellation.is_cancelled
            record.status = InitStatus.CANCELLED if cancelled else InitStatus.FAILED
            record.finished_at = self._now()
            record.error = {
                "code": "cancelled" if cancelled else "init_failed",
                "message": self._safe_message(exc),
            }
            if isinstance(exc, ProfileFormatError):
                record.error["code"] = "invalid_profile"
            if isinstance(exc, OSError):
                record.diagnostics = [str(exc)]
            self._save_best_effort(record)
            logger.warning(
                "init_failed",
                extra={
                    "context": {
                        "execution_id": execution_id,
                        "code": record.error["code"],
                    }
                },
            )
            raise InitFailure(
                "The INIT operation failed; the Ticket Execution was not started.",
                record=record,
                cancelled=cancelled,
            ) from exc

    def _capture_existing_profile(
        self,
        record: InitRecord,
        target: Path,
        last_updated: Any,
    ) -> None:
        if last_updated is not None:
            record.profile_last_updated = last_updated.isoformat()
        try:
            data = target.read_bytes()
        except OSError:
            return
        record.profile_sha256 = hashlib.sha256(data).hexdigest()
        record.profile_bytes = len(data)

    def _save(self, record: InitRecord) -> None:
        self._store.save(record)

    def _save_best_effort(self, record: InitRecord) -> None:
        try:
            self._store.save(record)
        except Exception:
            logger.exception(
                "init_record_save_failed",
                extra={"context": {"execution_id": record.execution_id}},
            )

    @staticmethod
    def _safe_message(exc: Exception) -> str:
        message = str(exc).strip() or type(exc).__name__
        return message[:500]


class _Cancelled(Exception):
    """Internal cancellation signal inside the INIT operation."""


__all__ = ["InitFailure", "InitService", "PROFILE_FILENAME"]
