"""Application service behind the MCP ``create_from_ticket`` tool.

The tool accepts only a Jira ticket key and a GitHub ``owner/name`` repository.
Identity and credentials are resolved internally from the verified principal
and the existing per-user credential store. The service reuses
``ExecutionLaunchService`` so MCP and the Web UI share one launch path.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from ..core.config import Settings
from ..execution.launch_service import ExecutionLaunchService
from ..execution.models import ExecutionRecord, ExecutionStatus
from ..execution.service import ExecutionManager, ExecutionServiceError
from ..identity.base import UserIdentity
from .models import (
    McpBranchInfo,
    McpCommitInfo,
    McpErrorDetail,
    McpExecutionResult,
    McpPullRequestInfo,
)

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[float, str], Awaitable[None]]

IDENTIFIER_CHARS = r"[A-Za-z0-9._-]"
ISSUE_KEY_PATTERN = r"^[A-Z][A-Z0-9_]{0,63}-\d{1,9}$"

_PHASE_PROGRESS: dict[str, tuple[float, str]] = {
    "provisioning": (15, "Provisioning a fresh Workspace"),
    "branch_selected": (20, "Task branch selected"),
    "workspace_ready": (25, "Workspace ready"),
    "init": (30, "Running INIT"),
    "ticket_execution_ready": (35, "Preparing ticket analysis and planning"),
    "planning": (45, "Generating and validating the Execution Plan"),
    "plan_ready": (55, "Execution Plan validated"),
    "agent_workflow": (65, "Engineering workflow running"),
    "awaiting_configuration": (70, "Waiting for user-supplied configuration"),
    "publishing_git": (85, "Publishing the Runtime commit"),
    "git_published": (90, "Git commit pushed"),
    "publishing_jira": (95, "Updating Jira"),
    "completed": (100, "Execution completed"),
}


@dataclass(frozen=True)
class ParsedRepository:
    owner: str
    name: str

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"


def parse_ticket(value: Any) -> str:
    """Validate the untrusted Jira ticket identifier strictly."""
    import re

    if not isinstance(value, str) or not value:
        raise ValueError("ticket must be a non-empty Jira issue key such as 'PROJECT-123'.")
    if value != value.strip():
        raise ValueError("ticket must not contain leading or trailing whitespace.")
    if not re.fullmatch(ISSUE_KEY_PATTERN, value):
        raise ValueError("ticket must look like an uppercase Jira key such as 'PROJECT-123'.")
    return value


def parse_repository(value: Any) -> ParsedRepository:
    """Validate an ``owner/name`` repository and reject paths/URLs/injection."""
    import re

    if not isinstance(value, str) or not value:
        raise ValueError("repository must look like 'owner/name'.")
    if value != value.strip():
        raise ValueError("repository must not contain leading or trailing whitespace.")
    if (
        value.count("/") != 1
        or "\\" in value
        or ":" in value
        or "@" in value
        or "?" in value
        or "#" in value
        or ".." in value
    ):
        raise ValueError("repository must look like 'owner/name' with no path or URL components.")
    owner, name = value.split("/", 1)
    component = re.compile(rf"^{IDENTIFIER_CHARS}{{1,100}}$")
    if owner in {".", ".."} or not component.fullmatch(owner):
        raise ValueError("repository owner contains unsupported characters.")
    if name in {".", ".."} or not component.fullmatch(name):
        raise ValueError("repository name contains unsupported characters.")
    return ParsedRepository(owner=owner, name=name)


class McpTicketService:
    """Thin application service used by the MCP tool adapter."""

    def __init__(
        self,
        *,
        launch_service: ExecutionLaunchService,
        executions: ExecutionManager,
        settings: Settings,
        poll_interval_seconds: float = 0.25,
    ) -> None:
        self._launch_service = launch_service
        self._executions = executions
        self._settings = settings
        self._poll_interval = poll_interval_seconds
        self._locks: dict[tuple[str, str, str], asyncio.Lock] = {}

    def _lock_for(self, key: tuple[str, str, str]) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def _active_record(self, user_key: str, ticket: str, repository: str) -> ExecutionRecord | None:
        try:
            records = self._executions.list_for_user(user_key)
        except Exception:  # noqa: BLE001 - progress/idempotency is best effort
            return None
        matching = [
            record
            for record in records
            if record.jira_issue_key == ticket and record.repository.full_name == repository
        ]
        running = [r for r in matching if r.status is ExecutionStatus.RUNNING]
        if running:
            return running[-1]
        return None

    async def create_from_ticket(
        self,
        *,
        principal: UserIdentity,
        ticket: Any,
        repository: Any,
        progress: ProgressCallback | None = None,
        timeout_seconds: float | None = None,
    ) -> McpExecutionResult:
        """Validate input and launch (or replay) one Ticket Execution."""
        repo_text = repository if isinstance(repository, str) else str(repository)
        ticket_text = ticket if isinstance(ticket, str) else str(ticket)
        try:
            ticket_key = parse_ticket(ticket)
        except ValueError as exc:
            return self._rejected(ticket_text, repo_text, "invalid_ticket", str(exc))
        try:
            parsed_repo = parse_repository(repository)
        except ValueError as exc:
            return self._rejected(ticket_key, repo_text, "invalid_repository", str(exc))

        full_repo = parsed_repo.full_name
        key = (principal.user_key, ticket_key, full_repo)
        lock = self._lock_for(key)
        async with lock:
            existing = self._active_record(principal.user_key, ticket_key, full_repo)
            if existing is not None:
                await self._report(progress, 100, "Existing active Execution reused")
                logger.info(
                    "mcp_tool_idempotent_replay",
                    extra={
                        "context": {
                            "user_key": principal.user_key,
                            "ticket": ticket_key,
                            "execution_id": existing.execution_id,
                        }
                    },
                )
                return self._result_from_record(
                    existing,
                    ticket=ticket_key,
                    repository=full_repo,
                    idempotent_replay=True,
                )

            await self._report(progress, 5, "Validating ticket and repository")
            timeout = (
                timeout_seconds
                if timeout_seconds is not None
                else self._settings.mcp_tool_timeout_seconds
            )
            logger.info(
                "mcp_tool_invocation_started",
                extra={
                    "context": {
                        "user_key": principal.user_key,
                        "ticket": ticket_key,
                        "repository": full_repo,
                    }
                },
            )
            launch_task = asyncio.create_task(
                self._launch_service.launch(
                    owner=principal,
                    jira_issue_key=ticket_key,
                    repository_owner=parsed_repo.owner,
                    repository_name=parsed_repo.name,
                )
            )
            state: dict[str, Any] = {"last_phase": None, "messages": []}
            try:
                record = await self._await_launch(
                    launch_task,
                    principal=principal,
                    ticket=ticket_key,
                    repository=full_repo,
                    progress=progress,
                    timeout=timeout,
                    state=state,
                )
            except TimeoutError:
                active = self._active_record(principal.user_key, ticket_key, full_repo)
                await self._cancel_launch(launch_task, principal, ticket_key, full_repo)
                logger.warning(
                    "mcp_tool_timeout",
                    extra={
                        "context": {
                            "user_key": principal.user_key,
                            "ticket": ticket_key,
                            "execution_id": active.execution_id if active else None,
                        }
                    },
                )
                return self._timeout_result(ticket_key, full_repo, active)
            except asyncio.CancelledError:
                await self._cancel_launch(launch_task, principal, ticket_key, full_repo)
                raise
            except ExecutionServiceError as exc:
                logger.info(
                    "mcp_tool_rejected",
                    extra={
                        "context": {
                            "user_key": principal.user_key,
                            "ticket": ticket_key,
                            "code": exc.code,
                        }
                    },
                )
                return self._rejected(
                    ticket_key,
                    full_repo,
                    exc.code,
                    exc.message,
                    details=exc.details,
                    messages=list(state["messages"]),
                )
            except Exception as exc:  # noqa: BLE001 - keep unexpected text off the wire
                logger.exception(
                    "mcp_tool_unexpected_error",
                    extra={
                        "context": {
                            "user_key": principal.user_key,
                            "ticket": ticket_key,
                            "exception_type": type(exc).__name__,
                        }
                    },
                )
                return self._rejected(
                    ticket_key,
                    full_repo,
                    "internal_error",
                    "The Execution could not be started due to an internal error.",
                    messages=list(state["messages"]),
                )
            await self._report(progress, 100, "Execution request finished")
            logger.info(
                "mcp_tool_invocation_completed",
                extra={
                    "context": {
                        "user_key": principal.user_key,
                        "ticket": ticket_key,
                        "execution_id": record.execution_id,
                        "status": record.status.value,
                    }
                },
            )
            return self._result_from_record(
                record,
                ticket=ticket_key,
                repository=full_repo,
                messages=state["messages"],
            )

    async def _await_launch(
        self,
        launch_task: asyncio.Task[ExecutionRecord],
        *,
        principal: UserIdentity,
        ticket: str,
        repository: str,
        progress: ProgressCallback | None,
        timeout: float,
        state: dict[str, Any],
    ) -> ExecutionRecord:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError
            done, _ = await asyncio.wait({launch_task}, timeout=min(self._poll_interval, remaining))
            await self._report_active_phase(
                principal,
                ticket,
                repository,
                progress,
                state,
            )
            if done:
                return launch_task.result()

    async def _report_active_phase(
        self,
        principal: UserIdentity,
        ticket: str,
        repository: str,
        progress: ProgressCallback | None,
        state: dict[str, Any],
    ) -> None:
        active = self._active_record(principal.user_key, ticket, repository)
        phase = active.phase if active is not None else None
        if phase is None or phase == state["last_phase"]:
            return
        state["last_phase"] = phase
        percent, message = _PHASE_PROGRESS.get(phase, (50, f"Execution phase: {phase}"))
        await self._report(progress, percent, message, state)

    async def _cancel_launch(
        self,
        launch_task: asyncio.Task[ExecutionRecord],
        principal: UserIdentity,
        ticket: str,
        repository: str,
    ) -> None:
        if not launch_task.done():
            launch_task.cancel()
            try:
                await launch_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        # A cancelled launch task may have a worker thread still completing the
        # blocking claim/record creation step. Poll briefly for the resulting
        # record so a timeout never leaves an orphaned Running Execution holding
        # the global Worker.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 2.0
        while True:
            active = self._active_record(principal.user_key, ticket, repository)
            if active is not None:
                try:
                    self._executions.cancel(principal.user_key, active.execution_id)
                except Exception:  # noqa: BLE001 - cancellation is best effort
                    logger.warning(
                        "mcp_tool_cancellation_failed",
                        extra={"context": {"execution_id": active.execution_id}},
                    )
                return
            if loop.time() >= deadline:
                return
            await asyncio.sleep(0.05)

    async def _report(
        self,
        progress: ProgressCallback | None,
        percent: float,
        message: str,
        state: dict[str, Any] | None = None,
    ) -> None:
        if state is not None and len(state["messages"]) < 50:
            state["messages"].append(message)
        if progress is None:
            return
        try:
            await progress(percent, message)
        except Exception:  # noqa: BLE001 - progress is advisory
            pass

    @staticmethod
    def _rejected(
        ticket: str,
        repository: str,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        messages: list[str] | None = None,
    ) -> McpExecutionResult:
        return McpExecutionResult(
            ok=False,
            ticket=ticket,
            repository=repository,
            status="Rejected",
            summary=f"Launch rejected: {message}",
            error=McpErrorDetail(code=code, message=message, details=details),
            progress_messages=list(messages or []),
        )

    @staticmethod
    def _timeout_result(
        ticket: str, repository: str, active: ExecutionRecord | None
    ) -> McpExecutionResult:
        message = "The MCP tool timed out waiting for the Execution; cancellation was requested."
        return McpExecutionResult(
            ok=False,
            execution_id=active.execution_id if active else None,
            ticket=ticket,
            repository=repository,
            status=active.status.value if active else "TimedOut",
            phase=active.phase if active else None,
            summary=message,
            error=McpErrorDetail(code="mcp_tool_timeout", message=message),
        )

    @staticmethod
    def _result_from_record(
        record: ExecutionRecord,
        *,
        ticket: str,
        repository: str,
        idempotent_replay: bool = False,
        messages: list[str] | None = None,
    ) -> McpExecutionResult:
        git = record.git_publication if isinstance(record.git_publication, dict) else {}
        branch_name = record.task_branch or record.source_branch or None
        commit_sha = git.get("commit_sha") if isinstance(git.get("commit_sha"), str) else None
        remote_sha = git.get("remote_sha") if isinstance(git.get("remote_sha"), str) else None
        published = git.get("status") == "published"
        branch = McpBranchInfo(
            name=branch_name,
            base_branch=record.base_branch,
            default_branch=record.default_branch,
            created=record.branch_created,
        )
        commit = McpCommitInfo(
            sha=commit_sha,
            remote_sha=remote_sha,
            branch=git.get("branch") if isinstance(git.get("branch"), str) else branch_name,
            published=published,
        )
        error: McpErrorDetail | None = None
        if isinstance(record.error, dict):
            error = McpErrorDetail(
                code=str(record.error.get("code", "execution_failed")),
                message=str(record.error.get("message", "The Execution failed.")),
                details={
                    key: value
                    for key, value in record.error.items()
                    if key not in {"code", "message"}
                }
                or None,
            )
        ok = record.status in {ExecutionStatus.RUNNING, ExecutionStatus.COMPLETED} and (
            error is None
        )
        summary_parts = [f"Execution {record.execution_id} is {record.status.value}"]
        if record.phase:
            summary_parts.append(f"phase {record.phase}")
        if record.jira_issue_title:
            summary_parts.append(f"ticket title: {record.jira_issue_title}")
        if published and commit_sha:
            summary_parts.append(f"commit {commit_sha} pushed to {commit.branch}")
        if record.jira_publication:
            jira_status = record.jira_publication.get("status")
            if jira_status:
                summary_parts.append(f"Jira publication {jira_status}")
        if idempotent_replay:
            summary_parts.append("existing active Execution returned (idempotent replay)")
        return McpExecutionResult(
            ok=ok,
            execution_id=record.execution_id,
            ticket=ticket,
            repository=repository,
            status=record.status.value,
            phase=record.phase,
            summary="; ".join(summary_parts) + ".",
            branch=branch if branch_name else None,
            commit=commit if (commit_sha or remote_sha or published) else None,
            pull_request=McpPullRequestInfo(),
            jira=dict(record.jira_publication) if record.jira_publication else None,
            error=error,
            idempotent_replay=idempotent_replay,
            progress_messages=list(messages or []),
        )
