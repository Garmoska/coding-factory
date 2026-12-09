"""Durable Git and Jira publication records.

Git publication and Jira publication are independent states. A successful Git
push is never rolled back because a Jira call failed. Records contain only
metadata: branch names, commit SHAs, tool names, statuses, and safe messages.
They never contain credentials or secret values.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from ..execution.models import SCHEMA_VERSION, as_iso, parse_iso

GIT_PUBLICATION_SCHEMA_VERSION = SCHEMA_VERSION
JIRA_PUBLICATION_SCHEMA_VERSION = SCHEMA_VERSION


class GitPublicationStatus(StrEnum):
    PENDING = "pending"
    PUBLISHED = "published"
    FAILED = "failed"


class JiraPublicationStatus(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"


class JiraTransitionStatus(StrEnum):
    NOT_REQUESTED = "not_requested"
    APPLIED = "applied"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"


class AttemptOutcome(StrEnum):
    SUCCEEDED = "succeeded"
    RECONCILED = "reconciled"
    TRANSIENT_ERROR = "transient_error"
    PERMANENT_ERROR = "permanent_error"


@dataclass
class PublicationAttempt:
    """One bounded attempt at an external publication operation."""

    attempt: int
    outcome: str
    started_at: datetime
    finished_at: datetime
    error_code: str | None = None
    message: str | None = None
    remote_sha: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt": self.attempt,
            "outcome": self.outcome,
            "started_at": as_iso(self.started_at),
            "finished_at": as_iso(self.finished_at),
            "error_code": self.error_code,
            "message": self.message,
            "remote_sha": self.remote_sha,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PublicationAttempt:
        return cls(
            attempt=int(raw["attempt"]),
            outcome=str(raw["outcome"]),
            started_at=parse_iso(raw["started_at"]),
            finished_at=parse_iso(raw["finished_at"]),
            error_code=raw.get("error_code"),
            message=raw.get("message"),
            remote_sha=raw.get("remote_sha"),
        )


def _attempts(raw: Any) -> list[PublicationAttempt]:
    return [PublicationAttempt.from_dict(item) for item in (raw or []) if isinstance(item, dict)]


@dataclass
class GitPublicationRecord:
    """The single Runtime-created task commit and its push result."""

    execution_id: str
    owner_key: str
    status: GitPublicationStatus
    branch: str
    created_at: datetime
    updated_at: datetime
    base_commit_sha: str | None = None
    commit_sha: str | None = None
    remote_sha: str | None = None
    commit_message: str | None = None
    excluded_paths: list[str] = field(default_factory=list)
    attempts: list[PublicationAttempt] = field(default_factory=list)
    error: dict[str, Any] | None = None
    published_at: datetime | None = None
    schema_version: int = GIT_PUBLICATION_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "execution_id": self.execution_id,
            "owner_key": self.owner_key,
            "status": self.status.value,
            "branch": self.branch,
            "base_commit_sha": self.base_commit_sha,
            "commit_sha": self.commit_sha,
            "remote_sha": self.remote_sha,
            "commit_message": self.commit_message,
            "excluded_paths": list(self.excluded_paths),
            "attempts": [attempt.to_dict() for attempt in self.attempts],
            "error": self.error,
            "created_at": as_iso(self.created_at),
            "updated_at": as_iso(self.updated_at),
            "published_at": as_iso(self.published_at) if self.published_at else None,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> GitPublicationRecord:
        version = int(raw.get("schema_version", 0))
        if version != GIT_PUBLICATION_SCHEMA_VERSION:
            raise PublicationRecordError("Unsupported Git publication schema version.")
        try:
            published_at = raw.get("published_at")
            return cls(
                execution_id=str(raw["execution_id"]),
                owner_key=str(raw["owner_key"]),
                status=GitPublicationStatus(str(raw["status"])),
                branch=str(raw["branch"]),
                base_commit_sha=raw.get("base_commit_sha"),
                commit_sha=raw.get("commit_sha"),
                remote_sha=raw.get("remote_sha"),
                commit_message=raw.get("commit_message"),
                excluded_paths=[str(item) for item in (raw.get("excluded_paths") or [])],
                attempts=_attempts(raw.get("attempts")),
                error=raw.get("error"),
                created_at=parse_iso(raw["created_at"]),
                updated_at=parse_iso(raw["updated_at"]),
                published_at=parse_iso(published_at) if published_at else None,
                schema_version=version,
            )
        except PublicationRecordError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise PublicationRecordError(f"Git publication record is invalid: {exc}") from exc

    def to_summary(self) -> dict[str, Any]:
        """Compact state embedded in the Execution record and API view."""
        return {
            "status": self.status.value,
            "branch": self.branch,
            "base_commit_sha": self.base_commit_sha,
            "commit_sha": self.commit_sha,
            "remote_sha": self.remote_sha,
            "attempts": len(self.attempts),
            "published_at": as_iso(self.published_at) if self.published_at else None,
            "error": self.error,
        }

    def to_public_dict(self) -> dict[str, Any]:
        data = self.to_dict()
        data.pop("owner_key", None)
        return data


@dataclass
class JiraPublicationRecord:
    """The Jira comment/transition result, independent of Git publication."""

    execution_id: str
    owner_key: str
    issue_key: str
    mode: str
    status: JiraPublicationStatus
    created_at: datetime
    updated_at: datetime
    comment_posted: bool = False
    comment_tool: str | None = None
    comment_body: str | None = None
    transition_status: str = JiraTransitionStatus.NOT_REQUESTED.value
    transition_id: str | None = None
    transition_name: str | None = None
    transition_tool: str | None = None
    transition_reason: str | None = None
    attempts: list[PublicationAttempt] = field(default_factory=list)
    error: dict[str, Any] | None = None
    next_action: str | None = None
    finished_at: datetime | None = None
    schema_version: int = JIRA_PUBLICATION_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "execution_id": self.execution_id,
            "owner_key": self.owner_key,
            "issue_key": self.issue_key,
            "mode": self.mode,
            "status": self.status.value,
            "comment_posted": self.comment_posted,
            "comment_tool": self.comment_tool,
            "comment_body": self.comment_body,
            "transition_status": self.transition_status,
            "transition_id": self.transition_id,
            "transition_name": self.transition_name,
            "transition_tool": self.transition_tool,
            "transition_reason": self.transition_reason,
            "attempts": [attempt.to_dict() for attempt in self.attempts],
            "error": self.error,
            "next_action": self.next_action,
            "created_at": as_iso(self.created_at),
            "updated_at": as_iso(self.updated_at),
            "finished_at": as_iso(self.finished_at) if self.finished_at else None,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> JiraPublicationRecord:
        version = int(raw.get("schema_version", 0))
        if version != JIRA_PUBLICATION_SCHEMA_VERSION:
            raise PublicationRecordError("Unsupported Jira publication schema version.")
        try:
            finished_at = raw.get("finished_at")
            return cls(
                execution_id=str(raw["execution_id"]),
                owner_key=str(raw["owner_key"]),
                issue_key=str(raw["issue_key"]),
                mode=str(raw["mode"]),
                status=JiraPublicationStatus(str(raw["status"])),
                comment_posted=bool(raw.get("comment_posted", False)),
                comment_tool=raw.get("comment_tool"),
                comment_body=raw.get("comment_body"),
                transition_status=str(
                    raw.get("transition_status", JiraTransitionStatus.NOT_REQUESTED.value)
                ),
                transition_id=raw.get("transition_id"),
                transition_name=raw.get("transition_name"),
                transition_tool=raw.get("transition_tool"),
                transition_reason=raw.get("transition_reason"),
                attempts=_attempts(raw.get("attempts")),
                error=raw.get("error"),
                next_action=raw.get("next_action"),
                created_at=parse_iso(raw["created_at"]),
                updated_at=parse_iso(raw["updated_at"]),
                finished_at=parse_iso(finished_at) if finished_at else None,
                schema_version=version,
            )
        except PublicationRecordError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise PublicationRecordError(f"Jira publication record is invalid: {exc}") from exc

    def to_summary(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "mode": self.mode,
            "comment_posted": self.comment_posted,
            "transition_status": self.transition_status,
            "transition_name": self.transition_name,
            "attempts": len(self.attempts),
            "next_action": self.next_action,
            "finished_at": as_iso(self.finished_at) if self.finished_at else None,
            "error": self.error,
        }

    def to_public_dict(self) -> dict[str, Any]:
        data = self.to_dict()
        data.pop("owner_key", None)
        data.pop("comment_body", None)
        return data


class PublicationRecordError(Exception):
    """A persisted publication record is invalid or has an unknown version."""


__all__ = [
    "AttemptOutcome",
    "GitPublicationRecord",
    "GitPublicationStatus",
    "JiraPublicationRecord",
    "JiraPublicationStatus",
    "JiraTransitionStatus",
    "PublicationAttempt",
    "PublicationRecordError",
]
