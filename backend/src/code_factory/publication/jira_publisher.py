"""Runtime-owned Jira publication: comment, discovery, and transition.

Jira publication is independent of Git publication. A failure here never rolls
back a published commit. The comment is idempotent: a retry skips it when it was
already posted. Transitions are discovered from the MCP-advertised tools and
selected semantically; no transition ID or status is hardcoded.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any, Protocol

from ..execution.models import utc_now
from ..integrations.atlassian.transitions import (
    match_on_hold_transition,
    match_review_transition,
)
from ..integrations.errors import (
    IntegrationError,
    IntegrationNotConfigured,
    IntegrationNotConnected,
    IntegrationPermissionDenied,
    IntegrationRateLimited,
    IntegrationReauthenticationRequired,
    IntegrationResourceNotFound,
    IntegrationUnavailable,
    UnsupportedIntegrationOperation,
    UpstreamError,
)
from ..integrations.mcp.tools import (
    McpInvalidInputError,
    McpToolSelectionError,
    TransitionOption,
)
from .models import (
    AttemptOutcome,
    JiraPublicationRecord,
    JiraPublicationStatus,
    JiraTransitionStatus,
    PublicationAttempt,
)
from .store import PublicationStore

logger = logging.getLogger(__name__)

JIRA_ATTEMPTS = 3
JIRA_DELAYS_SECONDS: tuple[float, ...] = (2.0, 4.0)
MODE_REVIEW = "review"
MODE_ON_HOLD = "on_hold"
MODE_COMMENT_ONLY = "comment_only"
RETRY_ACTION = "retry_jira_publication"
_MAX_MESSAGE_CHARS = 800
MAX_COMMENT_LENGTH = 32767


class JiraAdapter(Protocol):
    """The Jira operations publication needs, per authenticated user."""

    async def add_comment(self, user_key: str, raw_key: str, raw_comment: str) -> Any:
        """Post a comment and return a result with ``tool_name``."""

    async def list_transitions(self, user_key: str, raw_key: str) -> list[TransitionOption]:
        """Return the transitions currently available for the issue."""

    async def transition_issue(
        self,
        user_key: str,
        raw_key: str,
        *,
        transition_id: str | None = None,
        transition_name: str | None = None,
    ) -> Any:
        """Apply one discovered transition."""


class JiraPublicationError(Exception):
    """A Jira publication attempt could not be completed."""

    def __init__(self, message: str, *, code: str) -> None:
        self.message = message
        self.code = code
        super().__init__(message)


def classify_jira_error(exc: BaseException) -> tuple[bool, str]:
    """Return ``(retryable, code)`` for a failed Jira operation."""
    if isinstance(exc, asyncio.TimeoutError | TimeoutError):
        return True, "jira_timeout"
    if isinstance(exc, IntegrationRateLimited):
        return True, "jira_rate_limited"
    if isinstance(exc, IntegrationUnavailable):
        return True, "jira_unavailable"
    if isinstance(exc, UpstreamError):
        return True, "jira_upstream_error"
    if isinstance(exc, IntegrationNotConfigured):
        return False, "jira_not_configured"
    if isinstance(exc, IntegrationNotConnected):
        return False, "jira_not_connected"
    if isinstance(exc, IntegrationReauthenticationRequired):
        return False, "jira_reauthentication_required"
    if isinstance(exc, IntegrationPermissionDenied):
        return False, "jira_permission_denied"
    if isinstance(exc, IntegrationResourceNotFound):
        return False, "jira_issue_not_found"
    if isinstance(exc, McpInvalidInputError):
        return False, "jira_invalid_input"
    if isinstance(exc, IntegrationError):
        return False, str(exc.code or "jira_publication_failed")
    return False, "jira_publication_failed"


class JiraPublisher:
    """Publish one Jira comment and, when available, one transition."""

    def __init__(
        self,
        adapter: JiraAdapter,
        store: PublicationStore,
        *,
        max_attempts: int = JIRA_ATTEMPTS,
        retry_delays: tuple[float, ...] = JIRA_DELAYS_SECONDS,
        sleep: Callable[[float], Any] = time.sleep,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive.")
        self._adapter = adapter
        self._store = store
        self._max_attempts = max_attempts
        self._retry_delays = retry_delays
        self._sleep = sleep
        self._now = now

    async def publish(
        self,
        *,
        execution_id: str,
        owner_key: str,
        issue_key: str,
        mode: str,
        comment_body: str,
    ) -> JiraPublicationRecord:
        """Post the comment and attempt the mode's transition, idempotently."""
        if mode not in {MODE_REVIEW, MODE_ON_HOLD, MODE_COMMENT_ONLY}:
            raise ValueError(f"Unsupported Jira publication mode: {mode!r}.")
        if not comment_body.strip():
            raise ValueError("A Jira comment body is required.")
        if len(comment_body) > MAX_COMMENT_LENGTH:
            comment_body = comment_body[: MAX_COMMENT_LENGTH - 20] + "\n\n[truncated]"

        existing = self._store.get_jira(execution_id)
        if existing is not None and existing.status is JiraPublicationStatus.SUCCEEDED:
            if existing.mode == mode:
                return existing

        now = self._now()
        record = existing or JiraPublicationRecord(
            execution_id=execution_id,
            owner_key=owner_key,
            issue_key=issue_key,
            mode=mode,
            status=JiraPublicationStatus.PENDING,
            created_at=now,
            updated_at=now,
        )
        record.mode = mode
        record.issue_key = issue_key
        record.comment_body = comment_body
        record.status = JiraPublicationStatus.PENDING
        record.next_action = None
        record.error = None
        record.updated_at = now
        self._store.save_jira(record)

        for attempt in range(1, self._max_attempts + 1):
            if attempt > 1:
                await asyncio.to_thread(
                    self._sleep,
                    self._retry_delays[min(attempt - 2, len(self._retry_delays) - 1)],
                )
            started = self._now()

            if not record.comment_posted:
                error, retryable = await self._post_comment(record)
                if error is not None:
                    self._append_attempt(
                        record,
                        attempt=attempt,
                        outcome=(
                            AttemptOutcome.TRANSIENT_ERROR
                            if retryable
                            else AttemptOutcome.PERMANENT_ERROR
                        ),
                        started=started,
                        error=error,
                    )
                    if retryable and attempt < self._max_attempts:
                        continue
                    return self._fail(record, error)
                self._append_attempt(
                    record,
                    attempt=attempt,
                    outcome=AttemptOutcome.SUCCEEDED,
                    started=started,
                )

            if record.mode == MODE_COMMENT_ONLY:
                return self._finish_succeeded(record)

            transition_error, transition_retryable = await self._apply_transition(
                record, owner_key=owner_key, attempt=attempt, started=started
            )
            if transition_error is not None:
                if transition_retryable and attempt < self._max_attempts:
                    continue
                return self._finish_partial(record, transition_error)
            return self._finish_succeeded(record)

        return self._fail(
            record,
            {"code": "jira_retry_exhausted", "message": "Jira publication retries exhausted."},
        )

    async def retry(self, *, user_key: str, execution_id: str) -> JiraPublicationRecord:
        """Safe retry using the persisted comment and mode; no rerun of work."""
        record = self._store.get_jira(execution_id)
        if record is None:
            raise JiraPublicationError(
                "No Jira publication has been attempted for this Execution.",
                code="jira_publication_not_found",
            )
        if record.owner_key != user_key:
            raise JiraPublicationError(
                "Execution not found.",
                code="execution_not_found",
            )
        if record.status is JiraPublicationStatus.SUCCEEDED:
            # A posted comment can still have an unavailable transition. Allow
            # an explicit retry to re-evaluate the transition under the current
            # policy without reposting the comment.
            if (
                record.comment_posted
                and record.transition_status == JiraTransitionStatus.UNAVAILABLE.value
            ):
                record.transition_status = JiraTransitionStatus.NOT_REQUESTED.value
                record.transition_reason = None
                record.transition_id = None
                record.transition_name = None
                record.transition_tool = None
                record.status = JiraPublicationStatus.PENDING
                record.next_action = None
                record.error = None
                record.updated_at = self._now()
                self._store.save_jira(record)
            else:
                return record
        if not record.comment_body:
            raise JiraPublicationError(
                "The persisted Jira publication has no comment to retry.",
                code="jira_publication_incomplete",
            )
        return await self.publish(
            execution_id=record.execution_id,
            owner_key=record.owner_key,
            issue_key=record.issue_key,
            mode=record.mode,
            comment_body=record.comment_body,
        )

    # ---- operations -----------------------------------------------------

    async def _post_comment(
        self, record: JiraPublicationRecord
    ) -> tuple[dict[str, Any] | None, bool]:
        assert record.comment_body is not None
        try:
            result = await self._adapter.add_comment(
                record.owner_key, record.issue_key, record.comment_body
            )
        except Exception as exc:  # noqa: BLE001 - classified and bounded
            retryable, code = classify_jira_error(exc)
            return self._error(code, exc), retryable
        record.comment_posted = True
        record.comment_tool = str(getattr(result, "tool_name", "") or "") or None
        record.updated_at = self._now()
        self._store.save_jira(record)
        return None, False

    async def _apply_transition(
        self,
        record: JiraPublicationRecord,
        *,
        owner_key: str,
        attempt: int,
        started: datetime,
    ) -> tuple[dict[str, Any] | None, bool]:
        if record.transition_status == JiraTransitionStatus.APPLIED.value:
            return None, False
        if record.transition_status == JiraTransitionStatus.UNAVAILABLE.value:
            return None, False

        matcher = (
            match_review_transition if record.mode == MODE_REVIEW else match_on_hold_transition
        )
        try:
            options = await self._adapter.list_transitions(owner_key, record.issue_key)
        except (McpToolSelectionError, UnsupportedIntegrationOperation) as exc:
            self._mark_transition_unavailable(record, "transition_tool_unavailable", str(exc))
            return None, False
        except Exception as exc:  # noqa: BLE001
            retryable, code = classify_jira_error(exc)
            self._append_attempt(
                record,
                attempt=attempt,
                outcome=(
                    AttemptOutcome.TRANSIENT_ERROR if retryable else AttemptOutcome.PERMANENT_ERROR
                ),
                started=started,
                error=self._error(code, exc),
            )
            return {
                "code": code,
                "message": self._message(exc),
            }, retryable

        option = matcher(options)
        if option is None:
            self._mark_transition_unavailable(
                record,
                "no_suitable_transition",
                "No Review/On Hold transition was advertised for this issue.",
            )
            return None, False

        try:
            result = await self._adapter.transition_issue(
                owner_key,
                record.issue_key,
                transition_id=option.id,
                transition_name=option.name,
            )
        except (McpToolSelectionError, UnsupportedIntegrationOperation) as exc:
            self._mark_transition_unavailable(record, "transition_tool_unavailable", str(exc))
            return None, False
        except Exception as exc:  # noqa: BLE001
            retryable, code = classify_jira_error(exc)
            self._append_attempt(
                record,
                attempt=attempt,
                outcome=(
                    AttemptOutcome.TRANSIENT_ERROR if retryable else AttemptOutcome.PERMANENT_ERROR
                ),
                started=started,
                error=self._error(code, exc),
            )
            return {"code": code, "message": self._message(exc)}, retryable

        record.transition_status = JiraTransitionStatus.APPLIED.value
        record.transition_id = option.id
        record.transition_name = option.display_name
        record.transition_tool = str(getattr(result, "tool_name", "") or "") or None
        record.transition_reason = None
        record.updated_at = self._now()
        self._store.save_jira(record)
        return None, False

    # ---- record helpers -------------------------------------------------

    def _mark_transition_unavailable(
        self,
        record: JiraPublicationRecord,
        reason: str,
        detail: str,
    ) -> None:
        record.transition_status = JiraTransitionStatus.UNAVAILABLE.value
        record.transition_reason = reason
        record.updated_at = self._now()
        self._store.save_jira(record)
        logger.info(
            "jira_transition_unavailable",
            extra={
                "context": {
                    "execution_id": record.execution_id,
                    "reason": reason,
                    "detail": self._safe(detail),
                }
            },
        )

    def _append_attempt(
        self,
        record: JiraPublicationRecord,
        *,
        attempt: int,
        outcome: AttemptOutcome,
        started: datetime,
        error: dict[str, Any] | None = None,
    ) -> None:
        finished = self._now()
        record.attempts.append(
            PublicationAttempt(
                attempt=attempt,
                outcome=outcome.value,
                started_at=started,
                finished_at=finished,
                error_code=(error or {}).get("code"),
                message=(error or {}).get("message"),
            )
        )
        record.updated_at = finished
        self._store.save_jira(record)

    def _finish_succeeded(self, record: JiraPublicationRecord) -> JiraPublicationRecord:
        now = self._now()
        record.status = JiraPublicationStatus.SUCCEEDED
        record.error = None
        record.next_action = None
        record.finished_at = now
        record.updated_at = now
        self._store.save_jira(record)
        return record

    def _finish_partial(
        self,
        record: JiraPublicationRecord,
        error: dict[str, Any],
    ) -> JiraPublicationRecord:
        now = self._now()
        record.status = JiraPublicationStatus.PARTIAL
        record.transition_status = JiraTransitionStatus.FAILED.value
        record.error = {
            "code": str(error.get("code", "jira_transition_failed")),
            "message": self._safe(str(error.get("message", ""))),
        }
        record.next_action = RETRY_ACTION
        record.finished_at = now
        record.updated_at = now
        self._store.save_jira(record)
        return record

    def _fail(
        self,
        record: JiraPublicationRecord,
        error: dict[str, Any],
    ) -> JiraPublicationRecord:
        now = self._now()
        record.status = JiraPublicationStatus.FAILED
        record.error = {
            "code": str(error.get("code", "jira_publication_failed")),
            "message": self._safe(str(error.get("message", ""))),
        }
        record.next_action = RETRY_ACTION
        record.finished_at = now
        record.updated_at = now
        self._store.save_jira(record)
        return record

    @staticmethod
    def _message(exc: BaseException) -> str:
        return str(getattr(exc, "message", "") or exc)[:_MAX_MESSAGE_CHARS]

    @classmethod
    def _error(cls, code: str, exc: BaseException) -> dict[str, Any]:
        return {"code": code, "message": cls._safe(cls._message(exc))}

    @staticmethod
    def _safe(message: str) -> str:
        return (message or "").strip()[:_MAX_MESSAGE_CHARS]


__all__ = [
    "JIRA_ATTEMPTS",
    "JIRA_DELAYS_SECONDS",
    "JiraPublicationError",
    "JiraPublisher",
    "MODE_COMMENT_ONLY",
    "MODE_ON_HOLD",
    "MODE_REVIEW",
    "RETRY_ACTION",
    "classify_jira_error",
]
