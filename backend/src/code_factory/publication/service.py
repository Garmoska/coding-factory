"""Publication coordination: Git first, then an independent Jira publication.

Only the Runtime uses this service. Git publication and Jira publication keep
separate durable states. Jira failures after a successful push never roll back
the commit, and Jira publication can be retried without rerunning development.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ..execution.models import utc_now
from ..tools.redaction import SecretRedactor
from .git_publisher import GitPublisher, build_commit_message
from .jira_publisher import MODE_COMMENT_ONLY, MODE_ON_HOLD, MODE_REVIEW, JiraPublisher
from .messages import build_blocked_comment, build_failure_comment, build_success_comment
from .models import GitPublicationRecord, JiraPublicationRecord, JiraPublicationStatus
from .store import PublicationStore

logger = logging.getLogger(__name__)


class ConfigurationExclusions(Protocol):
    """Supply applied secret-bearing paths for the current Execution."""

    def requests_for_execution(self, *, owner_key: str, execution_id: str) -> list[Any]: ...


@dataclass(frozen=True)
class WorkflowPublicationSummary:
    """Aggregate, non-sensitive workflow facts used in the Jira comment."""

    stages: int = 0
    tests_passed: bool | None = None
    review_verdict: str | None = None
    review_rounds: int = 0


@dataclass(frozen=True)
class ExecutionPublicationContext:
    """Metadata the Runtime supplies for one Execution's publication."""

    execution_id: str
    owner_key: str
    jira_issue_key: str
    jira_issue_summary: str | None
    branch: str
    clone_url: str
    workspace_path: Path | str
    base_commit_sha: str | None
    token: str | None = None


class PublicationService:
    """Own Git and Jira publication plus the safe Jira retry path."""

    def __init__(
        self,
        git_publisher: GitPublisher,
        jira_publisher: JiraPublisher,
        store: PublicationStore,
        *,
        configuration: ConfigurationExclusions | None = None,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self._git_publisher = git_publisher
        self._jira_publisher = jira_publisher
        self._store = store
        self._configuration = configuration
        self._redactor = redactor

    # ---- Git -------------------------------------------------------------

    def publish_git(self, context: ExecutionPublicationContext) -> GitPublicationRecord:
        """Create and push the single Runtime commit (blocking)."""
        return self._git_publisher.publish(
            execution_id=context.execution_id,
            owner_key=context.owner_key,
            workspace_path=context.workspace_path,
            clone_url=context.clone_url,
            branch=context.branch,
            base_commit_sha=context.base_commit_sha,
            commit_message=build_commit_message(context.jira_issue_key, context.jira_issue_summary),
            token=context.token,
            secret_paths=self._secret_paths(context),
        )

    def _secret_paths(self, context: ExecutionPublicationContext) -> list[str]:
        if self._configuration is None:
            return []
        try:
            requests = self._configuration.requests_for_execution(
                owner_key=context.owner_key,
                execution_id=context.execution_id,
            )
        except Exception:
            logger.exception(
                "publication_configuration_lookup_failed",
                extra={"context": {"execution_id": context.execution_id}},
            )
            return []
        return [
            str(request.target_file)
            for request in requests
            if getattr(request, "excluded_from_git", False)
            or getattr(request, "secret_bearing", False)
        ]

    # ---- Jira ------------------------------------------------------------

    async def publish_jira_success(
        self,
        *,
        context: ExecutionPublicationContext,
        git_record: GitPublicationRecord,
        summary: WorkflowPublicationSummary,
    ) -> JiraPublicationRecord:
        comment = build_success_comment(
            issue_key=context.jira_issue_key,
            issue_summary=context.jira_issue_summary,
            branch=git_record.branch,
            commit_sha=git_record.commit_sha or "",
            base_commit_sha=git_record.base_commit_sha,
            tests_passed=summary.tests_passed,
            review_verdict=summary.review_verdict,
            review_rounds=summary.review_rounds,
            stages=summary.stages,
        )
        return await self._jira_publisher.publish(
            execution_id=context.execution_id,
            owner_key=context.owner_key,
            issue_key=context.jira_issue_key,
            mode=MODE_REVIEW,
            comment_body=self._redact(comment),
        )

    async def publish_jira_blocked(
        self,
        *,
        context: ExecutionPublicationContext,
        error_code: str,
        error_message: str,
        diagnostics: list[str] | tuple[str, ...] = (),
    ) -> JiraPublicationRecord:
        comment = build_blocked_comment(
            issue_key=context.jira_issue_key,
            issue_summary=context.jira_issue_summary,
            branch=context.branch,
            base_commit_sha=context.base_commit_sha,
            error_code=error_code,
            error_message=error_message,
            diagnostics=diagnostics,
        )
        return await self._jira_publisher.publish(
            execution_id=context.execution_id,
            owner_key=context.owner_key,
            issue_key=context.jira_issue_key,
            mode=MODE_ON_HOLD,
            comment_body=self._redact(comment),
        )

    async def publish_jira_failure(
        self,
        *,
        context: ExecutionPublicationContext,
        error_code: str,
        error_message: str,
        diagnostics: list[str] | tuple[str, ...] = (),
    ) -> JiraPublicationRecord:
        """Post a failure comment without attempting any Jira transition."""
        comment = build_failure_comment(
            issue_key=context.jira_issue_key,
            issue_summary=context.jira_issue_summary,
            execution_id=context.execution_id,
            branch=context.branch,
            base_commit_sha=context.base_commit_sha,
            error_code=error_code,
            error_message=error_message,
            diagnostics=diagnostics,
        )
        return await self._jira_publisher.publish(
            execution_id=context.execution_id,
            owner_key=context.owner_key,
            issue_key=context.jira_issue_key,
            mode=MODE_COMMENT_ONLY,
            comment_body=self._redact(comment),
        )

    def record_failure(
        self,
        *,
        context: ExecutionPublicationContext,
        error_code: str,
        error_message: str,
    ) -> JiraPublicationRecord:
        """Persist a failed comment-only publication attempt for safe retry."""
        return self._record_publication_failure(
            context=context,
            error_code=error_code,
            error_message=error_message,
            mode=MODE_COMMENT_ONLY,
        )

    def record_blocked_failure(
        self,
        *,
        context: ExecutionPublicationContext,
        error_code: str,
        error_message: str,
    ) -> JiraPublicationRecord:
        """Persist a failed blocked-publication attempt instead of losing it.

        Used when the Jira publisher raises unexpectedly, so the operator can
        see that the failure comment was not posted and retry publication.
        """
        return self._record_publication_failure(
            context=context,
            error_code=error_code,
            error_message=error_message,
            mode=MODE_ON_HOLD,
        )

    def _record_publication_failure(
        self,
        *,
        context: ExecutionPublicationContext,
        error_code: str,
        error_message: str,
        mode: str,
    ) -> JiraPublicationRecord:
        now = utc_now()
        existing = self._store.get_jira(context.execution_id)
        record = existing or JiraPublicationRecord(
            execution_id=context.execution_id,
            owner_key=context.owner_key,
            issue_key=context.jira_issue_key,
            mode=mode,
            status=JiraPublicationStatus.FAILED,
            created_at=now,
            updated_at=now,
        )
        record.mode = mode
        record.issue_key = context.jira_issue_key
        record.status = JiraPublicationStatus.FAILED
        record.error = {
            "code": "jira_publication_error",
            "message": self._redact(error_message)[:500]
            or "The Jira publication raised an unexpected error.",
            "blocked_error_code": error_code,
        }
        record.next_action = "retry_jira_publication"
        record.updated_at = now
        record.finished_at = now
        self._store.save_jira(record)
        return record

    async def retry_jira(self, *, user_key: str, execution_id: str) -> JiraPublicationRecord:
        return await self._jira_publisher.retry(
            user_key=user_key,
            execution_id=execution_id,
        )

    # ---- reads -----------------------------------------------------------

    def git_record(self, execution_id: str) -> GitPublicationRecord | None:
        return self._store.get_git(execution_id)

    def jira_record(self, execution_id: str) -> JiraPublicationRecord | None:
        return self._store.get_jira(execution_id)

    def _redact(self, text: str) -> str:
        if self._redactor is None:
            return text
        return str(self._redactor.redact_text(text))


__all__ = [
    "ExecutionPublicationContext",
    "PublicationService",
    "WorkflowPublicationSummary",
]
