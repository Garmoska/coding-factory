"""Durable Execution records and the five permitted Ticket Execution states.

There is deliberately no ``Queued`` state: a record exists only after the
global Worker lock has been claimed and the execution actually starts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

SCHEMA_VERSION = 1


class ExecutionStatus(StrEnum):
    """The only five Ticket Execution states allowed by the architecture."""

    RUNNING = "Running"
    COMPLETED = "Completed"
    FAILED = "Failed"
    CANCELLED = "Cancelled"
    INTERRUPTED = "Interrupted"


TERMINAL_STATUSES = frozenset(
    {
        ExecutionStatus.COMPLETED,
        ExecutionStatus.FAILED,
        ExecutionStatus.CANCELLED,
        ExecutionStatus.INTERRUPTED,
    }
)


class ExecutionPhase(StrEnum):
    """Internal phases. They are separate from the top-level status.

    Phase 3 only provisions a Workspace; later phases extend this vocabulary.
    """

    PROVISIONING = "provisioning"
    BRANCH_SELECTED = "branch_selected"
    WORKSPACE_READY = "workspace_ready"
    INIT = "init"
    TICKET_EXECUTION_READY = "ticket_execution_ready"
    PLANNING = "planning"
    PLAN_READY = "plan_ready"
    AGENT_WORKFLOW = "agent_workflow"
    AWAITING_CONFIGURATION = "awaiting_configuration"
    PUBLISHING_GIT = "publishing_git"
    GIT_PUBLISHED = "git_published"
    PUBLISHING_JIRA = "publishing_jira"
    COMPLETED = "completed"


ISSUE_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{0,63}-\d{1,9}$")
REPOSITORY_COMPONENT_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9._/-]{1,255}$")

_ALLOWED_TRANSITIONS: dict[ExecutionStatus, frozenset[ExecutionStatus]] = {
    ExecutionStatus.RUNNING: frozenset(
        {
            ExecutionStatus.COMPLETED,
            ExecutionStatus.FAILED,
            ExecutionStatus.CANCELLED,
            ExecutionStatus.INTERRUPTED,
        }
    ),
}


class ExecutionRecordError(Exception):
    """A persisted Execution record cannot be decoded or is inconsistent."""


class InvalidExecutionTransition(ExecutionRecordError):
    """A status transition is not permitted by the state machine."""


class InvalidLaunchRequest(ValueError):
    """Launch input failed validation before any record was created."""


def utc_now() -> datetime:
    return datetime.now(UTC)


def as_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


@dataclass(frozen=True)
class ExecutionOwner:
    """Stable ownership identity for the Execution."""

    user_key: str
    provider: str = "local"

    def to_dict(self) -> dict[str, str]:
        return {"user_key": self.user_key, "provider": self.provider}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ExecutionOwner:
        return cls(user_key=str(raw["user_key"]), provider=str(raw.get("provider", "local")))


@dataclass(frozen=True)
class RepositoryRef:
    """Repository selected for the Execution."""

    owner: str
    name: str
    clone_url: str

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    def to_dict(self) -> dict[str, str]:
        return {
            "owner": self.owner,
            "name": self.name,
            "clone_url": self.clone_url,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> RepositoryRef:
        return cls(
            owner=str(raw["owner"]),
            name=str(raw["name"]),
            clone_url=str(raw["clone_url"]),
        )


@dataclass
class ExecutionRecord:
    """One durable Ticket Execution attempt.

    Every retry is a new record with a new ID and a fresh Workspace.
    """

    execution_id: str
    owner: ExecutionOwner
    jira_issue_key: str
    repository: RepositoryRef
    source_branch: str
    status: ExecutionStatus
    phase: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    last_used_at: datetime
    base_commit_sha: str | None = None
    workspace_path: str | None = None
    default_branch: str | None = None
    task_branch: str | None = None
    base_branch: str | None = None
    branch_created: bool = False
    init_id: str | None = None
    init_status: str | None = None
    # The Runtime-owned task text (Jira summary + attributes + description).
    jira_issue_summary: str | None = None
    # The clean Jira issue title, used for display, branch slugs, commits, and
    # Jira comments.
    jira_issue_title: str | None = None
    plan_id: str | None = None
    plan_revision: int | None = None
    plan_status: str | None = None
    git_publication: dict[str, Any] | None = None
    jira_publication: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    diagnostics: list[str] = field(default_factory=list)
    schema_version: int = SCHEMA_VERSION

    def transition(
        self,
        new_status: ExecutionStatus,
        *,
        at: datetime,
        error: dict[str, Any] | None = None,
    ) -> bool:
        """Apply a validated transition.

        Returns ``False`` for an idempotent cancel of an already-cancelled
        Execution; raises for every other invalid transition.
        """
        if new_status == self.status:
            if new_status is ExecutionStatus.CANCELLED:
                return False
            raise InvalidExecutionTransition(
                f"Execution {self.execution_id} is already {self.status.value}."
            )
        allowed = _ALLOWED_TRANSITIONS.get(self.status, frozenset())
        if new_status not in allowed:
            raise InvalidExecutionTransition(
                f"Cannot transition Execution {self.execution_id} "
                f"from {self.status.value} to {new_status.value}."
            )
        self.status = new_status
        if new_status is ExecutionStatus.RUNNING and self.started_at is None:
            self.started_at = at
        if new_status in TERMINAL_STATUSES:
            self.finished_at = at
        if error is not None:
            self.error = dict(error)
        self.last_used_at = at
        return True

    def update_phase(self, phase: str, *, at: datetime) -> None:
        self.phase = phase
        self.last_used_at = at

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "execution_id": self.execution_id,
            "owner": self.owner.to_dict(),
            "jira_issue_key": self.jira_issue_key,
            "repository": self.repository.to_dict(),
            "source_branch": self.source_branch,
            "base_commit_sha": self.base_commit_sha,
            "status": self.status.value,
            "phase": self.phase,
            "created_at": as_iso(self.created_at),
            "started_at": as_iso(self.started_at) if self.started_at else None,
            "finished_at": as_iso(self.finished_at) if self.finished_at else None,
            "last_used_at": as_iso(self.last_used_at),
            "workspace_path": self.workspace_path,
            "default_branch": self.default_branch,
            "task_branch": self.task_branch,
            "base_branch": self.base_branch,
            "branch_created": self.branch_created,
            "init_id": self.init_id,
            "init_status": self.init_status,
            "jira_issue_summary": self.jira_issue_summary,
            "jira_issue_title": self.jira_issue_title,
            "plan_id": self.plan_id,
            "plan_revision": self.plan_revision,
            "plan_status": self.plan_status,
            "git_publication": self.git_publication,
            "jira_publication": self.jira_publication,
            "error": self.error,
            "diagnostics": list(self.diagnostics),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ExecutionRecord:
        try:
            schema_version = int(raw["schema_version"])
            if schema_version != SCHEMA_VERSION:
                raise ExecutionRecordError(
                    f"Unsupported Execution schema version: {schema_version}."
                )
            status = ExecutionStatus(str(raw["status"]))
            started_at = raw.get("started_at")
            finished_at = raw.get("finished_at")
            return cls(
                execution_id=str(raw["execution_id"]),
                owner=ExecutionOwner.from_dict(raw["owner"]),
                jira_issue_key=str(raw["jira_issue_key"]),
                repository=RepositoryRef.from_dict(raw["repository"]),
                source_branch=str(raw["source_branch"]),
                status=status,
                phase=raw.get("phase"),
                created_at=parse_iso(raw["created_at"]),
                started_at=parse_iso(started_at) if started_at else None,
                finished_at=parse_iso(finished_at) if finished_at else None,
                last_used_at=parse_iso(raw["last_used_at"]),
                base_commit_sha=raw.get("base_commit_sha"),
                workspace_path=raw.get("workspace_path"),
                default_branch=raw.get("default_branch"),
                task_branch=raw.get("task_branch"),
                base_branch=raw.get("base_branch"),
                branch_created=bool(raw.get("branch_created", False)),
                init_id=raw.get("init_id"),
                init_status=raw.get("init_status"),
                jira_issue_summary=raw.get("jira_issue_summary"),
                jira_issue_title=raw.get("jira_issue_title"),
                plan_id=raw.get("plan_id"),
                plan_revision=raw.get("plan_revision"),
                plan_status=raw.get("plan_status"),
                git_publication=raw.get("git_publication"),
                jira_publication=raw.get("jira_publication"),
                error=raw.get("error"),
                diagnostics=[str(item) for item in (raw.get("diagnostics") or [])],
                schema_version=schema_version,
            )
        except ExecutionRecordError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise ExecutionRecordError(f"Execution record is invalid: {exc}") from exc

    def to_public_dict(self) -> dict[str, Any]:
        """API representation. Contains no credentials or secret material."""
        return {
            "execution_id": self.execution_id,
            "owner": self.owner.to_dict(),
            "jira_issue_key": self.jira_issue_key,
            "repository": self.repository.to_dict(),
            "source_branch": self.source_branch,
            "base_commit_sha": self.base_commit_sha,
            "status": self.status.value,
            "phase": self.phase,
            "created_at": as_iso(self.created_at),
            "started_at": as_iso(self.started_at) if self.started_at else None,
            "finished_at": as_iso(self.finished_at) if self.finished_at else None,
            "last_used_at": as_iso(self.last_used_at),
            "workspace_path": self.workspace_path,
            "default_branch": self.default_branch,
            "task_branch": self.task_branch,
            "base_branch": self.base_branch,
            "branch_created": self.branch_created,
            "init_id": self.init_id,
            "init_status": self.init_status,
            "jira_issue_summary": self.jira_issue_summary,
            "jira_issue_title": self.jira_issue_title,
            "plan_id": self.plan_id,
            "plan_revision": self.plan_revision,
            "plan_status": self.plan_status,
            "git_publication": self.git_publication,
            "jira_publication": self.jira_publication,
            "error": self.error,
            "diagnostics": list(self.diagnostics),
        }


def validate_issue_key(value: str) -> str:
    if not ISSUE_KEY_PATTERN.fullmatch(value):
        raise InvalidLaunchRequest(
            "jira_issue_key must look like an uppercase Jira key such as 'ABC-123'."
        )
    return value


def validate_repository_component(value: str, *, label: str) -> str:
    if value in {".", ".."} or not REPOSITORY_COMPONENT_PATTERN.fullmatch(value):
        raise InvalidLaunchRequest(
            f"repository.{label} must contain only letters, digits, '.', '_' or '-'."
        )
    return value


def validate_source_branch(value: str) -> str:
    if value != value.strip():
        raise InvalidLaunchRequest("source_branch must not have surrounding whitespace.")
    if (
        not BRANCH_PATTERN.fullmatch(value)
        or value.startswith("-")
        or value.startswith("/")
        or value.endswith("/")
        or value.endswith(".")
        or ".." in value
        or "//" in value
    ):
        raise InvalidLaunchRequest("source_branch is not a valid Git branch name.")
    return value


def validate_launch_input(
    *,
    jira_issue_key: str,
    repository_owner: str,
    repository_name: str,
    source_branch: str | None = None,
) -> None:
    """Validate launch input before any Execution record is created.

    ``source_branch`` is optional: Phase 5 derives the task branch from the
    Jira issue and repository conventions, but an explicit operator override is
    still validated when supplied.
    """
    validate_issue_key(jira_issue_key)
    validate_repository_component(repository_owner, label="owner")
    validate_repository_component(repository_name, label="name")
    if source_branch is not None:
        validate_source_branch(source_branch)
