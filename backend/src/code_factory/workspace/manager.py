"""Workspace metadata, isolated directories, and 14-day cleanup eligibility."""

from __future__ import annotations

import logging
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..execution.cancellation import CancellationController
from ..execution.models import SCHEMA_VERSION, as_iso, parse_iso, utc_now
from ..execution.naming import canonical_execution_id, workspace_path
from ..storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError
from .branches import BranchPlan, RemoteRefs, parse_remote_refs
from .git import GitCliRunner, GitError

logger = logging.getLogger(__name__)

WORKSPACE_STATE_PROVISIONING = "provisioning"
WORKSPACE_STATE_READY = "ready"
WORKSPACE_STATE_FAILED = "failed"
WORKSPACE_STATE_DELETED = "deleted"


class WorkspaceStoreError(Exception):
    """Workspace metadata is missing, corrupt, or unsafe to use."""


class WorkspaceProvisionError(Exception):
    """A fresh clone failed; diagnostics are preserved outside the Workspace."""

    def __init__(self, message: str, *, metadata: WorkspaceMetadata) -> None:
        self.message = message
        self.metadata = metadata
        super().__init__(message)


@dataclass
class WorkspaceMetadata:
    """Durable metadata for one Execution Workspace."""

    execution_id: str
    owner_key: str
    path: str
    state: str
    created_at: datetime
    last_used_at: datetime
    pending: bool = False
    base_commit_sha: str | None = None
    default_branch: str | None = None
    task_branch: str | None = None
    base_branch: str | None = None
    branch_created: bool = False
    deleted_at: datetime | None = None
    error: dict[str, Any] | None = None
    diagnostics: list[str] = field(default_factory=list)
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "execution_id": self.execution_id,
            "owner_key": self.owner_key,
            "path": self.path,
            "state": self.state,
            "created_at": as_iso(self.created_at),
            "last_used_at": as_iso(self.last_used_at),
            "pending": self.pending,
            "base_commit_sha": self.base_commit_sha,
            "default_branch": self.default_branch,
            "task_branch": self.task_branch,
            "base_branch": self.base_branch,
            "branch_created": self.branch_created,
            "deleted_at": as_iso(self.deleted_at) if self.deleted_at else None,
            "error": self.error,
            "diagnostics": list(self.diagnostics),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> WorkspaceMetadata:
        if int(raw.get("schema_version", 0)) != SCHEMA_VERSION:
            raise WorkspaceStoreError("Unsupported Workspace metadata schema version.")
        try:
            deleted_at = raw.get("deleted_at")
            return cls(
                execution_id=str(raw["execution_id"]),
                owner_key=str(raw["owner_key"]),
                path=str(raw["path"]),
                state=str(raw["state"]),
                created_at=parse_iso(raw["created_at"]),
                last_used_at=parse_iso(raw["last_used_at"]),
                pending=bool(raw.get("pending", False)),
                base_commit_sha=raw.get("base_commit_sha"),
                default_branch=raw.get("default_branch"),
                task_branch=raw.get("task_branch"),
                base_branch=raw.get("base_branch"),
                branch_created=bool(raw.get("branch_created", False)),
                deleted_at=parse_iso(deleted_at) if deleted_at else None,
                error=raw.get("error"),
                diagnostics=[str(item) for item in (raw.get("diagnostics") or [])],
                schema_version=int(raw["schema_version"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise WorkspaceStoreError(f"Workspace metadata is invalid: {exc}") from exc


class WorkspaceManager:
    """Create fresh Workspaces and manage their lifecycle metadata."""

    def __init__(
        self,
        storage: StorageBackend,
        root: Path | str,
        git: GitCliRunner,
        *,
        retention_days: int = 14,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        if retention_days <= 0:
            raise ValueError("Workspace retention must be positive.")
        self._storage = storage
        self._root = Path(root).expanduser().resolve()
        self._root.mkdir(parents=True, exist_ok=True)
        self._git = git
        self._retention = timedelta(days=retention_days)
        self._now = now

    @property
    def root(self) -> Path:
        return self._root

    @staticmethod
    def _meta_key(execution_id: str) -> str:
        return f"workspaces/{canonical_execution_id(execution_id)}"

    def workspace_path(self, owner_key: str, execution_id: str) -> Path:
        """Return the isolated clone destination for this user/Execution."""
        candidate = workspace_path(self._root, owner_key, execution_id).resolve()
        try:
            candidate.relative_to(self._root)
        except ValueError as exc:
            raise WorkspaceStoreError("Workspace path escapes its root.") from exc
        return candidate

    def auth_env(self, token: str) -> dict[str, str]:
        return self._git.auth_env(token)

    def provision(
        self,
        *,
        owner_key: str,
        execution_id: str,
        clone_url: str,
        branch_plan: BranchPlan,
        token: str | None = None,
        cancellation: CancellationController | None = None,
    ) -> WorkspaceMetadata:
        """Create a fresh ordinary clone and select the task branch.

        When the task branch exists it is cloned directly. When it is absent,
        the discovered default branch is cloned and the task branch is created
        with a create-only push. A branch-creation race is resolved by
        re-querying the remote and using the branch that already exists.
        """
        now = self._now()
        destination = self.workspace_path(owner_key, execution_id)
        metadata = WorkspaceMetadata(
            execution_id=canonical_execution_id(execution_id),
            owner_key=owner_key,
            path=str(destination),
            state=WORKSPACE_STATE_PROVISIONING,
            created_at=now,
            last_used_at=now,
            default_branch=branch_plan.default_branch,
            task_branch=branch_plan.task_branch,
            base_branch=branch_plan.clone_branch,
            branch_created=False,
        )
        self._save(metadata)

        if destination.exists():
            # A new Execution ID must never reuse an existing directory.
            self._remove_execution_dir(owner_key, execution_id)
        destination.parent.mkdir(parents=True, exist_ok=True)

        environment = self._git.auth_env(token) if token else None
        stage = "clone"
        try:
            self._git.clone(
                clone_url=clone_url,
                branch=branch_plan.clone_branch,
                destination=destination,
                env_overrides=environment,
                cancellation=cancellation,
            )
            if branch_plan.task_exists:
                self._require_current_branch(destination, branch_plan.task_branch)
                metadata.base_branch = branch_plan.task_branch
                metadata.branch_created = False
            else:
                self._require_current_branch(destination, branch_plan.default_branch)
                stage = "creation"
                created = self._create_task_branch(
                    destination=destination,
                    branch_plan=branch_plan,
                    clone_url=clone_url,
                    environment=environment,
                    cancellation=cancellation,
                )
                stage = "checkout"
                self._require_current_branch(destination, branch_plan.task_branch)
                metadata.base_branch = (
                    branch_plan.default_branch if created else branch_plan.task_branch
                )
                metadata.branch_created = created
            base_commit_sha = self._git.head_sha(destination)
        except GitError as exc:
            self._remove_execution_dir(owner_key, execution_id)
            metadata.state = WORKSPACE_STATE_FAILED
            metadata.last_used_at = self._now()
            metadata.error = {
                "code": {
                    "clone": "clone_failed",
                    "creation": "branch_creation_failed",
                    "checkout": "branch_checkout_failed",
                }.get(stage, "workspace_provision_failed"),
                "message": exc.message,
            }
            if exc.stderr:
                metadata.diagnostics = [exc.stderr]
            self._save(metadata)
            raise WorkspaceProvisionError(
                "Workspace provisioning failed.", metadata=metadata
            ) from exc

        metadata.state = WORKSPACE_STATE_READY
        metadata.base_commit_sha = base_commit_sha
        metadata.last_used_at = self._now()
        self._save(metadata)
        return metadata

    def _require_current_branch(self, destination: Path, expected: str) -> None:
        actual = self._git.current_branch(destination)
        if actual != expected:
            raise GitError(f"The Workspace is on branch {actual!r}, expected {expected!r}.")

    def _create_task_branch(
        self,
        *,
        destination: Path,
        branch_plan: BranchPlan,
        clone_url: str,
        environment: dict[str, str] | None,
        cancellation: CancellationController | None,
    ) -> bool:
        """Create the remote task branch or reuse one created concurrently.

        Returns ``True`` when this execution created the remote ref, and
        ``False`` when a racing execution created it first and it was reused.
        """
        created = True
        try:
            self._git.push_create_branch(
                destination=destination,
                branch=branch_plan.task_branch,
                env_overrides=environment,
                cancellation=cancellation,
            )
        except GitError:
            # The create-only push failed. Re-query the remote: if the branch
            # now exists, another execution won the race and we must use it.
            refs = self._remote_refs(clone_url, environment, cancellation)
            if branch_plan.task_branch not in refs.heads:
                raise
            created = False

        self._git.fetch_branch(
            destination=destination,
            branch=branch_plan.task_branch,
            env_overrides=environment,
            cancellation=cancellation,
        )
        self._git.checkout_tracking_branch(
            destination=destination,
            branch=branch_plan.task_branch,
            env_overrides=environment,
            cancellation=cancellation,
        )
        return created

    def _remote_refs(
        self,
        clone_url: str,
        environment: dict[str, str] | None,
        cancellation: CancellationController | None,
    ) -> RemoteRefs:
        output = self._git.ls_remote(
            clone_url,
            env_overrides=environment,
            cancellation=cancellation,
        )
        return parse_remote_refs(output)

    def touch(self, execution_id: str) -> WorkspaceMetadata | None:
        metadata = self.get_metadata(execution_id)
        if metadata is None:
            return None
        metadata.last_used_at = self._now()
        self._save(metadata)
        return metadata

    def set_pending(self, execution_id: str, pending: bool) -> WorkspaceMetadata | None:
        metadata = self.get_metadata(execution_id)
        if metadata is None:
            return None
        metadata.pending = pending
        self._save(metadata)
        return metadata

    def get_metadata(self, execution_id: str) -> WorkspaceMetadata | None:
        try:
            key = self._meta_key(execution_id)
        except ValueError:
            return None
        try:
            raw = self._storage.read_json(key)
        except StorageNotFoundError:
            return None
        except StorageCorruptionError as exc:
            raise WorkspaceStoreError("Workspace metadata is corrupt.") from exc
        try:
            return WorkspaceMetadata.from_dict(raw)
        except WorkspaceStoreError as exc:
            raise WorkspaceStoreError("Workspace metadata is invalid.") from exc

    def list_metadata(self) -> list[WorkspaceMetadata]:
        items: list[WorkspaceMetadata] = []
        for key in self._storage.list_keys():
            if not key.startswith("workspaces/"):
                continue
            try:
                items.append(WorkspaceMetadata.from_dict(self._storage.read_json(key)))
            except (StorageNotFoundError, StorageCorruptionError, WorkspaceStoreError) as exc:
                logger.warning(
                    "workspace_metadata_corrupt",
                    extra={"context": {"key": key, "reason": type(exc).__name__}},
                )
        return items

    def cleanup(
        self,
        *,
        active_execution_ids: set[str] | None = None,
        now: datetime | None = None,
    ) -> list[str]:
        """Delete eligible Workspace trees; History is never touched.

        A Workspace is eligible only when it is older than the retention
        period, is not pending, and does not belong to an active Execution.
        """
        current = now or self._now()
        active = {canonical_execution_id(item) for item in (active_execution_ids or set())}
        deleted: list[str] = []
        for metadata in self.list_metadata():
            if metadata.pending or metadata.state == WORKSPACE_STATE_DELETED:
                continue
            if metadata.execution_id in active:
                continue
            if current - metadata.last_used_at < self._retention:
                continue
            self._remove_execution_dir(metadata.owner_key, metadata.execution_id)
            metadata.state = WORKSPACE_STATE_DELETED
            metadata.deleted_at = current
            metadata.last_used_at = current
            self._save(metadata)
            deleted.append(metadata.execution_id)
        return deleted

    def _save(self, metadata: WorkspaceMetadata) -> None:
        self._storage.write_json(self._meta_key(metadata.execution_id), metadata.to_dict())

    def _remove_execution_dir(self, owner_key: str, execution_id: str) -> None:
        destination = self.workspace_path(owner_key, execution_id)
        execution_dir = destination.parent.resolve()
        try:
            execution_dir.relative_to(self._root)
        except ValueError as exc:
            raise WorkspaceStoreError("Refusing to remove a path outside the root.") from exc
        if execution_dir == self._root:
            raise WorkspaceStoreError("Refusing to remove the Workspace root.")
        shutil.rmtree(execution_dir, ignore_errors=True)
