"""Runtime-owned Git publication: one commit, one verified push.

Only the Runtime calls this. Agents never commit or push. Publication fails
closed when a secret-bearing path or a known secret value would be staged.

Push policy (fixed by the architecture):
- five attempts total, delays 2/4/8/16 seconds before attempts 2-5;
- transient network/unavailability errors only are retried;
- authentication failures and Git conflicts are non-retryable;
- before a retry the remote task branch is inspected, so a push that actually
  landed but whose response was lost is reconciled by SHA instead of repeated.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path, PurePosixPath

from ..configuration.secrets import is_secret_file
from ..execution.models import utc_now
from ..tools.redaction import SecretRedactor
from ..workspace.git import GitCliRunner, GitError
from .models import (
    AttemptOutcome,
    GitPublicationRecord,
    GitPublicationStatus,
    PublicationAttempt,
)
from .store import PublicationStore

logger = logging.getLogger(__name__)

PUSH_ATTEMPTS = 5
PUSH_DELAYS_SECONDS: tuple[float, ...] = (2.0, 4.0, 8.0, 16.0)
_MAX_MESSAGE_CHARS = 800

_TRANSIENT_PATTERN = re.compile(
    r"(could not resolve host|unable to access|operation timed out|timed out|"
    r"connection (reset|refused|closed|aborted)|rpc failed|early eof|"
    r"remote end hung up|http[- ]5\d\d|returned error: 5\d\d|"
    r"temporary failure|network is unreachable|proxy error)",
    re.IGNORECASE,
)
_AUTH_PATTERN = re.compile(
    r"(authentication failed|could not read username|could not read password|"
    r"permission denied|invalid username or password|returned error: 40[13]|"
    r"http[- ]40[13]|repository not found|access denied|bad credentials)",
    re.IGNORECASE,
)
_CONFLICT_PATTERN = re.compile(
    r"(non-fast-forward|\[rejected\]|fetch first|stale info|"
    r"failed to update ref|updates were rejected)",
    re.IGNORECASE,
)


class GitPublicationError(Exception):
    """A Git publication operation returned a failed record."""

    def __init__(self, message: str, *, code: str) -> None:
        self.message = message
        self.code = code
        super().__init__(message)


def _basename(path: str) -> str:
    return PurePosixPath(path.replace("\\", "/")).name


def normalize_relative(path: str) -> str:
    value = path.replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value.lstrip("/")


def parse_status_paths(output: str) -> list[str]:
    """Parse ``git status --porcelain=v1 -z`` paths.

    Rename/copy entries carry a second NUL-terminated source path that must be
    skipped so it cannot be mistaken for another changed file.
    """
    tokens = output.split("\x00")
    paths: list[str] = []
    index = 0
    while index < len(tokens):
        entry = tokens[index]
        index += 1
        if len(entry) < 3:
            continue
        status = entry[:2]
        paths.append(entry[3:])
        if "R" in status or "C" in status:
            index += 1
    return paths


def classify_push_error(error: GitError) -> tuple[bool, str]:
    """Return ``(retryable, code)`` for a failed push."""
    text = f"{error.message}\n{error.stderr}"
    if error.cancelled:
        return False, "git_push_cancelled"
    if _CONFLICT_PATTERN.search(text):
        return False, "git_push_conflict"
    if _AUTH_PATTERN.search(text):
        return False, "git_push_auth_failed"
    if error.message == "Git command timed out." or _TRANSIENT_PATTERN.search(text):
        return True, "git_push_transient"
    return False, "git_push_failed"


class GitPublisher:
    """Create the single Runtime commit and push it with reconciliation."""

    def __init__(
        self,
        git: GitCliRunner,
        store: PublicationStore,
        *,
        redactor: SecretRedactor | None = None,
        author_name: str = "Code Factory",
        author_email: str = "code-factory@localhost",
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._git = git
        self._store = store
        self._redactor = redactor
        self._author_name = author_name
        self._author_email = author_email
        self._sleep = sleep
        self._now = now

    def publish(
        self,
        *,
        execution_id: str,
        owner_key: str,
        workspace_path: Path | str,
        clone_url: str,
        branch: str,
        base_commit_sha: str | None,
        commit_message: str,
        token: str | None,
        secret_paths: Iterable[str] = (),
    ) -> GitPublicationRecord:
        """Commit all task changes and push them to ``branch``.

        Idempotent: an already-published record is returned unchanged, and a
        local commit created by an earlier failed attempt is reused.
        """
        existing = self._store.get_git(execution_id)
        if existing is not None and existing.status is GitPublicationStatus.PUBLISHED:
            return existing

        now = self._now()
        record = existing or GitPublicationRecord(
            execution_id=execution_id,
            owner_key=owner_key,
            status=GitPublicationStatus.PENDING,
            branch=branch,
            base_commit_sha=base_commit_sha,
            created_at=now,
            updated_at=now,
        )
        record.status = GitPublicationStatus.PENDING
        record.error = None
        record.updated_at = now
        record.branch = branch
        record.base_commit_sha = base_commit_sha
        record.commit_message = commit_message
        self._store.save_git(record)

        workspace = Path(workspace_path)
        if not (workspace / ".git").exists():
            return self._fail(record, "git_publication_workspace_missing", "The Workspace is gone.")

        if not (record.commit_sha and record.commit_sha == self._head(workspace)):
            failure = self._prepare_and_commit(
                record,
                workspace=workspace,
                commit_message=commit_message,
                secret_paths={normalize_relative(path) for path in secret_paths},
            )
            if failure is not None:
                return failure

        environment = self._git.auth_env(token) if token else None
        self._push(record, workspace=workspace, clone_url=clone_url, environment=environment)
        return record

    # ---- commit preparation --------------------------------------------

    def _prepare_and_commit(
        self,
        record: GitPublicationRecord,
        *,
        workspace: Path,
        commit_message: str,
        secret_paths: set[str],
    ) -> GitPublicationRecord | None:
        status_output = self._git.workspace_status(workspace)
        changed_paths = parse_status_paths(status_output)
        record.excluded_paths = sorted(
            {
                path
                for path in changed_paths
                if is_secret_file(_basename(path)) or path in secret_paths
            }
        )
        if not changed_paths:
            return self._fail(
                record,
                "git_publication_no_changes",
                "The Workspace has no task changes to publish.",
            )

        self._git.stage_all(workspace)
        staged = self._git.staged_paths(workspace)
        secret_staged = sorted(
            {path for path in staged if is_secret_file(_basename(path)) or path in secret_paths}
        )
        if secret_staged:
            # Exclude secret-bearing files even when the repository has no
            # ignore rule for them, then verify nothing secret remains staged.
            self._git.unstage_paths(workspace, secret_staged)
            record.excluded_paths = sorted(set(record.excluded_paths) | set(secret_staged))
            staged = self._git.staged_paths(workspace)
            still_staged = [
                path for path in staged if is_secret_file(_basename(path)) or path in secret_paths
            ]
            if still_staged:
                return self._fail(
                    record,
                    "git_publication_secret_path",
                    "Secret-bearing files could not be excluded: " + ", ".join(still_staged[:10]),
                )

        if not staged:
            return self._fail(
                record,
                "git_publication_no_changes",
                "No tracked task changes were staged.",
            )

        diff = self._git.staged_diff(workspace)
        if self._redactor is not None and self._redactor.contains_any(diff):
            return self._fail(
                record,
                "git_publication_secret_detected",
                "The staged changes contain a known secret value; publication was refused.",
            )

        try:
            record.commit_sha = self._git.commit(
                workspace,
                message=commit_message,
                author_name=self._author_name,
                author_email=self._author_email,
            )
        except GitError as exc:
            return self._fail(
                record,
                "git_commit_failed",
                self._safe(exc.message),
            )
        record.updated_at = self._now()
        self._store.save_git(record)
        return None

    # ---- push -----------------------------------------------------------

    def _push(
        self,
        record: GitPublicationRecord,
        *,
        workspace: Path,
        clone_url: str,
        environment: dict[str, str] | None,
    ) -> None:
        commit_sha = record.commit_sha or ""
        for attempt in range(1, PUSH_ATTEMPTS + 1):
            if attempt > 1:
                self._sleep(PUSH_DELAYS_SECONDS[attempt - 2])
                if self._reconcile(
                    record,
                    workspace=workspace,
                    clone_url=clone_url,
                    environment=environment,
                    attempt=attempt,
                ):
                    return
            started = self._now()
            try:
                self._git.push_branch(
                    destination=workspace,
                    branch=record.branch,
                    env_overrides=environment,
                )
            except GitError as exc:
                retryable, code = classify_push_error(exc)
                remote_sha = self._remote_sha(workspace, clone_url, record.branch, environment)
                if remote_sha == commit_sha:
                    self._append_attempt(
                        record,
                        attempt=attempt,
                        outcome=AttemptOutcome.RECONCILED,
                        started=started,
                        remote_sha=remote_sha,
                    )
                    self._mark_published(record, remote_sha)
                    return
                self._append_attempt(
                    record,
                    attempt=attempt,
                    outcome=(
                        AttemptOutcome.TRANSIENT_ERROR
                        if retryable
                        else AttemptOutcome.PERMANENT_ERROR
                    ),
                    started=started,
                    error_code=code,
                    message=self._safe(exc.message),
                    remote_sha=remote_sha,
                )
                if not retryable:
                    self._fail(record, code, self._safe(exc.message))
                    return
                continue

            # Never claim publication until the remote branch is verified.
            remote_sha = self._remote_sha(workspace, clone_url, record.branch, environment)
            if remote_sha == commit_sha:
                self._append_attempt(
                    record,
                    attempt=attempt,
                    outcome=AttemptOutcome.SUCCEEDED,
                    started=started,
                    remote_sha=remote_sha,
                )
                self._mark_published(record, commit_sha)
                return
            self._append_attempt(
                record,
                attempt=attempt,
                outcome=AttemptOutcome.TRANSIENT_ERROR,
                started=started,
                error_code="git_push_unverified",
                message="The push exited successfully but the remote SHA was not verified.",
                remote_sha=remote_sha,
            )
            continue

        self._fail(
            record,
            "git_push_exhausted",
            "Git push failed after all five attempts; the local commit is preserved.",
        )

    def _reconcile(
        self,
        record: GitPublicationRecord,
        *,
        workspace: Path,
        clone_url: str,
        environment: dict[str, str] | None,
        attempt: int,
    ) -> bool:
        """Detect an uncertain successful push before retrying."""
        commit_sha = record.commit_sha or ""
        remote_sha = self._remote_sha(workspace, clone_url, record.branch, environment)
        if remote_sha and remote_sha == commit_sha:
            self._append_attempt(
                record,
                attempt=attempt,
                outcome=AttemptOutcome.RECONCILED,
                started=self._now(),
                remote_sha=remote_sha,
            )
            self._mark_published(record, remote_sha)
            return True
        if remote_sha:
            try:
                self._git.fetch_branch(
                    destination=workspace,
                    branch=record.branch,
                    env_overrides=environment,
                )
                if self._git.is_ancestor(workspace, commit_sha, remote_sha):
                    self._append_attempt(
                        record,
                        attempt=attempt,
                        outcome=AttemptOutcome.RECONCILED,
                        started=self._now(),
                        remote_sha=remote_sha,
                    )
                    self._mark_published(record, remote_sha)
                    return True
            except GitError:
                logger.warning(
                    "git_publication_reconcile_failed",
                    extra={"context": {"execution_id": record.execution_id}},
                )
        return False

    def _remote_sha(
        self,
        workspace: Path,
        clone_url: str,
        branch: str,
        environment: dict[str, str] | None,
    ) -> str | None:
        try:
            return self._git.remote_branch_sha(
                clone_url,
                branch,
                env_overrides=environment,
            )
        except GitError:
            return None

    # ---- record helpers -------------------------------------------------

    def _head(self, workspace: Path) -> str | None:
        try:
            return self._git.head_sha(workspace)
        except GitError:
            return None

    def _append_attempt(
        self,
        record: GitPublicationRecord,
        *,
        attempt: int,
        outcome: AttemptOutcome,
        started: datetime,
        error_code: str | None = None,
        message: str | None = None,
        remote_sha: str | None = None,
    ) -> None:
        finished = self._now()
        record.attempts.append(
            PublicationAttempt(
                attempt=attempt,
                outcome=outcome.value,
                started_at=started,
                finished_at=finished,
                error_code=error_code,
                message=message,
                remote_sha=remote_sha,
            )
        )
        record.updated_at = finished
        self._store.save_git(record)

    def _mark_published(self, record: GitPublicationRecord, remote_sha: str) -> None:
        now = self._now()
        record.status = GitPublicationStatus.PUBLISHED
        record.remote_sha = remote_sha
        record.published_at = now
        record.updated_at = now
        record.error = None
        self._store.save_git(record)

    def _fail(
        self,
        record: GitPublicationRecord,
        code: str,
        message: str,
    ) -> GitPublicationRecord:
        now = self._now()
        record.status = GitPublicationStatus.FAILED
        record.error = {"code": code, "message": self._safe(message)}
        record.updated_at = now
        self._store.save_git(record)
        return record

    @staticmethod
    def _safe(message: str) -> str:
        return (message or "").strip()[:_MAX_MESSAGE_CHARS]


def build_commit_message(issue_key: str, summary: str | None) -> str:
    """Build a concise, single-line-safe commit subject."""
    clean = " ".join((summary or "").split())
    if clean:
        clean = clean[:120]
        return f"{issue_key}: {clean}"
    return f"{issue_key}: Code Factory task changes"


__all__ = [
    "GitPublicationError",
    "GitPublisher",
    "PUSH_ATTEMPTS",
    "PUSH_DELAYS_SECONDS",
    "build_commit_message",
    "classify_push_error",
    "parse_status_paths",
]
