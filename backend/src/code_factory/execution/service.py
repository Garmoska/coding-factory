"""Execution lifecycle: atomic launch, cancellation, recovery, and History."""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from ..identity.base import UserIdentity
from ..workspace.git import build_clone_url
from ..workspace.manager import WorkspaceManager, WorkspaceProvisionError
from .cancellation import CancellationController
from .history import ExecutionHistory
from .models import (
    TERMINAL_STATUSES,
    ExecutionOwner,
    ExecutionPhase,
    ExecutionRecord,
    ExecutionStatus,
    RepositoryRef,
    as_iso,
    utc_now,
    validate_launch_input,
)
from .naming import canonical_execution_id
from .store import ExecutionStore, ExecutionStoreError
from .worker_lock import WorkerClaim, WorkerGuard

logger = logging.getLogger(__name__)


class ExecutionServiceError(Exception):
    """An expected execution-lifecycle failure, safe to render to the API."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        status_code: int = 400,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.message = message
        self.code = code
        self.status_code = status_code
        self.details = dict(details) if details is not None else None
        super().__init__(message)


class ExecutionManager:
    """Owns the global Worker claim and durable Execution state transitions."""

    def __init__(
        self,
        *,
        store: ExecutionStore,
        history: ExecutionHistory,
        workspace: WorkspaceManager,
        worker: WorkerGuard,
        clone_base_url: str,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._store = store
        self._history = history
        self._workspace = workspace
        self._worker = worker
        self._clone_base_url = clone_base_url
        self._now = now
        self._controllers: dict[str, CancellationController] = {}
        self._locks: dict[str, threading.RLock] = {}
        self._state_lock = threading.Lock()
        self._worker_available = True

    # ---- launch ---------------------------------------------------------

    def launch(
        self,
        *,
        owner: UserIdentity,
        jira_issue_key: str,
        repository_owner: str,
        repository_name: str,
        source_branch: str,
        github_token: str,
    ) -> ExecutionRecord:
        """Claim the global Worker, create the record, and provision a clone.

        Any rejection before the claim succeeds creates no Execution record.
        """
        if not self._worker_available:
            raise ExecutionServiceError(
                "The Worker is unavailable; another server instance may hold the lock.",
                code="worker_unavailable",
                status_code=503,
            )
        if not github_token:
            raise ExecutionServiceError(
                "GitHub is not connected for this user.",
                code="github_not_connected",
                status_code=409,
            )

        validate_launch_input(
            jira_issue_key=jira_issue_key,
            repository_owner=repository_owner,
            repository_name=repository_name,
            source_branch=source_branch,
        )

        clone_url = build_clone_url(self._clone_base_url, repository_owner, repository_name)
        execution_id = str(uuid.uuid4())
        now = self._now()
        full_name = f"{repository_owner}/{repository_name}"
        claim = WorkerClaim(
            execution_id=execution_id,
            owner_key=owner.user_key,
            jira_issue_key=jira_issue_key,
            repository_full_name=full_name,
            phase=ExecutionPhase.PROVISIONING.value,
            started_at=now,
        )

        if not self._worker.try_claim(claim):
            raise self._busy_error(
                owner_key=owner.user_key,
                jira_issue_key=jira_issue_key,
                repository_full_name=full_name,
            )

        record = ExecutionRecord(
            execution_id=execution_id,
            owner=ExecutionOwner(user_key=owner.user_key, provider=owner.provider),
            jira_issue_key=jira_issue_key,
            repository=RepositoryRef(
                owner=repository_owner,
                name=repository_name,
                clone_url=clone_url,
            ),
            source_branch=source_branch,
            status=ExecutionStatus.RUNNING,
            phase=ExecutionPhase.PROVISIONING.value,
            created_at=now,
            started_at=now,
            finished_at=None,
            last_used_at=now,
        )
        try:
            self._store.create(record)
        except Exception:
            self._worker.release(execution_id)
            raise
        self._append_history(record, "execution_created", at=now)

        controller = CancellationController()
        with self._state_lock:
            self._controllers[execution_id] = controller
            self._locks[execution_id] = threading.RLock()

        try:
            metadata = self._workspace.provision(
                owner_key=owner.user_key,
                execution_id=execution_id,
                clone_url=clone_url,
                source_branch=source_branch,
                token=github_token,
                cancellation=controller,
            )
        except WorkspaceProvisionError as exc:
            raise self._provisioning_failed(
                execution_id=execution_id,
                controller=controller,
                metadata=exc.metadata,
            ) from exc
        except Exception as exc:
            logger.exception(
                "workspace_provision_error",
                extra={"context": {"execution_id": execution_id}},
            )
            self._provisioning_crashed(execution_id, controller)
            raise ExecutionServiceError(
                "Workspace provisioning failed.",
                code="workspace_provision_failed",
                status_code=500,
                details={"execution_id": execution_id},
            ) from exc

        with self._lock_for(execution_id):
            current = self._load_or_record(execution_id, record)
            if current.status is not ExecutionStatus.RUNNING:
                self._release_for(execution_id)
                raise ExecutionServiceError(
                    "The Execution was cancelled during provisioning.",
                    code="execution_cancelled",
                    status_code=409,
                    details={"execution_id": execution_id},
                )
            finished_at = self._now()
            current.update_phase(ExecutionPhase.WORKSPACE_READY.value, at=finished_at)
            current.base_commit_sha = metadata.base_commit_sha
            current.workspace_path = metadata.path
            current.last_used_at = finished_at
            try:
                self._store.save(current)
            except Exception:
                # A failed durable write must not leave the Worker claimed.
                self._worker.release(execution_id)
                with self._state_lock:
                    self._controllers.pop(execution_id, None)
                raise
            self._append_history(
                current,
                "workspace_provisioned",
                at=finished_at,
                details={"base_commit_sha": metadata.base_commit_sha},
            )
        try:
            self._worker.update_phase(execution_id, ExecutionPhase.WORKSPACE_READY.value)
        except Exception:
            logger.warning(
                "worker_claim_phase_update_failed",
                extra={"context": {"execution_id": execution_id}},
            )
        return current

    def _busy_error(
        self,
        *,
        owner_key: str,
        jira_issue_key: str,
        repository_full_name: str,
    ) -> ExecutionServiceError:
        observed = self._worker.observe()
        if observed is not None and observed.owner_key == owner_key:
            if (
                observed.jira_issue_key == jira_issue_key
                and observed.repository_full_name == repository_full_name
            ):
                return ExecutionServiceError(
                    "An Execution for this Jira issue and repository is already active.",
                    code="duplicate_execution",
                    status_code=409,
                    details={
                        "execution_id": observed.execution_id,
                        "phase": observed.phase,
                        "started_at": as_iso(observed.started_at),
                    },
                )
            return ExecutionServiceError(
                "The Worker is busy with another Execution.",
                code="worker_busy",
                status_code=409,
                details={
                    "jira_issue_key": observed.jira_issue_key,
                    "phase": observed.phase,
                    "started_at": as_iso(observed.started_at),
                },
            )
        return ExecutionServiceError(
            "The Worker is busy with another user's Execution.",
            code="worker_busy",
            status_code=409,
            details=None,
        )

    def _provisioning_failed(
        self,
        *,
        execution_id: str,
        controller: CancellationController,
        metadata: Any,
    ) -> ExecutionServiceError:
        try:
            with self._lock_for(execution_id):
                current = self._store.get(execution_id)
                if current is None:
                    raise ExecutionServiceError(
                        "The Execution record disappeared during provisioning.",
                        code="execution_state_lost",
                        status_code=500,
                        details={"execution_id": execution_id},
                    )
                if current.status is ExecutionStatus.RUNNING:
                    cancelled = controller.is_cancelled
                    target = ExecutionStatus.CANCELLED if cancelled else ExecutionStatus.FAILED
                    error = (
                        {
                            "code": "cancelled",
                            "message": "Cancelled by the user during provisioning.",
                        }
                        if cancelled
                        else {
                            "code": "clone_failed",
                            "message": str(metadata.error.get("message"))
                            if metadata.error
                            else "Workspace clone failed.",
                        }
                    )
                    current.transition(target, at=self._now(), error=error)
                    current.workspace_path = metadata.path
                    current.diagnostics = list(metadata.diagnostics)
                    self._store.save(current)
                    self._append_history(
                        current,
                        "status_changed",
                        at=current.last_used_at,
                        details={"error_code": error["code"]},
                    )
                else:
                    current = self._store.get(execution_id) or current
        finally:
            self._release_for(execution_id)
        if current.status is ExecutionStatus.CANCELLED:
            raise ExecutionServiceError(
                "The Execution was cancelled during provisioning.",
                code="execution_cancelled",
                status_code=409,
                details={"execution_id": execution_id},
            )
        raise ExecutionServiceError(
            "Workspace provisioning failed.",
            code="workspace_provision_failed",
            status_code=500,
            details={"execution_id": execution_id},
        )

    def _provisioning_crashed(self, execution_id: str, controller: CancellationController) -> None:
        """Best-effort terminal transition for an unexpected provisioning error."""
        try:
            with self._lock_for(execution_id):
                current = self._store.get(execution_id)
                if current is not None and current.status is ExecutionStatus.RUNNING:
                    cancelled = controller.is_cancelled
                    target = ExecutionStatus.CANCELLED if cancelled else ExecutionStatus.FAILED
                    current.transition(
                        target,
                        at=self._now(),
                        error={
                            "code": ("cancelled" if cancelled else "workspace_provision_error"),
                            "message": (
                                "Cancelled by the user during provisioning."
                                if cancelled
                                else "Workspace provisioning failed unexpectedly."
                            ),
                        },
                    )
                    try:
                        self._store.save(current)
                        self._append_history(
                            current,
                            "status_changed",
                            at=current.last_used_at,
                            details={"error_code": current.error["code"]},
                        )
                    except Exception:
                        logger.exception(
                            "execution_state_write_failed",
                            extra={"context": {"execution_id": execution_id}},
                        )
        finally:
            self._release_for(execution_id)

    # ---- read / cancel --------------------------------------------------

    def get_for_user(self, user_key: str, execution_id: str) -> ExecutionRecord:
        try:
            record = self._store.get(execution_id)
        except ExecutionStoreError as exc:
            raise ExecutionServiceError(
                "The Execution record is unreadable.",
                code="execution_state_unreadable",
                status_code=500,
            ) from exc
        if record is None or record.owner.user_key != user_key:
            raise ExecutionServiceError(
                "Execution not found.",
                code="execution_not_found",
                status_code=404,
            )
        return record

    def list_for_user(self, user_key: str) -> list[ExecutionRecord]:
        return self._store.list_for_owner(user_key)

    def history_for_user(
        self, user_key: str, execution_id: str
    ) -> tuple[ExecutionRecord, list[dict[str, Any]]]:
        record = self.get_for_user(user_key, execution_id)
        events = self._history.list_events(
            user_key=user_key,
            jira_issue_key=record.jira_issue_key,
            execution_id=record.execution_id,
        )
        return record, events

    def cancel(self, user_key: str, execution_id: str) -> ExecutionRecord:
        record = self.get_for_user(user_key, execution_id)
        if record.status is ExecutionStatus.CANCELLED:
            return record
        if record.status is not ExecutionStatus.RUNNING:
            raise ExecutionServiceError(
                f"A {record.status.value} Execution cannot be cancelled.",
                code="invalid_transition",
                status_code=409,
                details={"status": record.status.value},
            )

        controller = self._controller_for(execution_id)
        if controller is not None:
            controller.request_cancel()

        with self._lock_for(execution_id):
            current = self._store.get(execution_id) or record
            if current.status is ExecutionStatus.RUNNING:
                current.transition(
                    ExecutionStatus.CANCELLED,
                    at=self._now(),
                    error={"code": "cancelled", "message": "Cancelled by the user."},
                )
                self._store.save(current)
                self._append_history(current, "status_changed", at=current.last_used_at)
                self._touch_workspace(execution_id)
            elif current.status is not ExecutionStatus.CANCELLED:
                raise ExecutionServiceError(
                    f"A {current.status.value} Execution cannot be cancelled.",
                    code="invalid_transition",
                    status_code=409,
                    details={"status": current.status.value},
                )
        self._release_for(execution_id)
        return current

    # ---- worker view / recovery ----------------------------------------

    def worker_view(self, user_key: str) -> dict[str, Any]:
        if not self._worker_available:
            return {"status": "unavailable"}
        claim = self._worker.observe()
        if claim is None:
            return {"status": "idle"}
        if claim.owner_key != user_key:
            return {"status": "busy"}
        return {
            "status": "busy",
            "execution": {
                "execution_id": claim.execution_id,
                "jira_issue_key": claim.jira_issue_key,
                "phase": claim.phase,
                "started_at": as_iso(claim.started_at),
            },
        }

    @property
    def worker_available(self) -> bool:
        return self._worker_available

    def recover(self) -> None:
        """Mark previously Running Executions Interrupted; never auto-resume."""
        if not self._worker.acquire_recovery():
            self._worker_available = False
            logger.warning("worker_lock_unavailable", extra={"context": {}})
            return
        try:
            try:
                records = self._store.list_all()
            except Exception:
                logger.exception("execution_recovery_failed", extra={"context": {}})
                self._worker_available = False
                return
            for record in records:
                if record.status is not ExecutionStatus.RUNNING:
                    continue
                try:
                    record.transition(
                        ExecutionStatus.INTERRUPTED,
                        at=self._now(),
                        error={
                            "code": "server_restart",
                            "message": "The server restarted while this Execution was running.",
                        },
                    )
                    self._store.save(record)
                    self._append_history(
                        record,
                        "status_changed",
                        at=record.last_used_at,
                        details={"reason": "server_restart"},
                    )
                    self._touch_workspace(record.execution_id)
                except Exception:
                    logger.exception(
                        "execution_recovery_failed",
                        extra={"context": {"execution_id": record.execution_id}},
                    )
            try:
                self._cleanup_locked()
            except Exception:
                logger.exception("workspace_cleanup_failed", extra={"context": {}})
        finally:
            self._worker.release_recovery()
        self._worker_available = True
        logger.info("execution_recovery_complete", extra={"context": {}})

    def cleanup_workspaces(self, *, now: datetime | None = None) -> list[str]:
        active = {
            record.execution_id
            for record in self._store.list_all()
            if record.status is ExecutionStatus.RUNNING
        }
        return self._workspace.cleanup(active_execution_ids=active, now=now)

    def _cleanup_locked(self) -> None:
        # A record whose recovery failed may still be Running; never delete it.
        active = {
            record.execution_id
            for record in self._store.list_all()
            if record.status is ExecutionStatus.RUNNING
        }
        self._workspace.cleanup(active_execution_ids=active, now=self._now())

    def shutdown(self) -> None:
        """Release the lock; the durable Running record is recovered next start."""
        self._worker.release_on_shutdown()

    # ---- helpers --------------------------------------------------------

    def _lock_for(self, execution_id: str) -> threading.RLock:
        with self._state_lock:
            return self._locks.setdefault(execution_id, threading.RLock())

    def _controller_for(self, execution_id: str) -> CancellationController | None:
        with self._state_lock:
            return self._controllers.get(execution_id)

    def _release_for(self, execution_id: str) -> None:
        self._worker.release(execution_id)
        with self._state_lock:
            self._controllers.pop(execution_id, None)
            self._locks.pop(execution_id, None)

    def _load_or_record(self, execution_id: str, fallback: ExecutionRecord) -> ExecutionRecord:
        return self._store.get(execution_id) or fallback

    def _touch_workspace(self, execution_id: str) -> None:
        """Retention follows actual use; a terminal transition counts as use."""
        try:
            self._workspace.touch(execution_id)
        except Exception:
            logger.warning(
                "workspace_touch_failed",
                extra={"context": {"execution_id": execution_id}},
            )

    def _append_history(
        self,
        record: ExecutionRecord,
        event_type: str,
        *,
        at: datetime,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        try:
            self._history.append(record, event_type, at=at, details=details)
        except Exception:
            # History is durable but secondary to the canonical record; a
            # history write failure must not lose the Execution itself.
            logger.exception(
                "history_append_failed",
                extra={"context": {"execution_id": record.execution_id}},
            )

    # Exposed for callers that need to validate an ID before a lookup.
    @staticmethod
    def canonical_id(execution_id: str) -> str:
        return canonical_execution_id(execution_id)


# Re-exported for tests and callers that classify terminal records.
__all__ = ["ExecutionManager", "ExecutionServiceError", "TERMINAL_STATUSES"]
