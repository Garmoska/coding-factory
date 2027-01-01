"""Application service behind the MCP ``create_from_ticket`` tool.

The tool accepts only a Jira ticket key and a GitHub ``owner/name`` repository.
Identity and credentials are resolved internally from the verified principal
and the existing per-user credential store. The service reuses
``ExecutionLaunchService`` so MCP and the Web UI share one launch path.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from ..core.config import Settings
from ..core.logging import request_context
from ..execution.launch_service import ExecutionLaunchService
from ..execution.models import ExecutionRecord, ExecutionStatus
from ..execution.service import ExecutionManager, ExecutionServiceError
from ..identity.base import UserIdentity
from .browser_connect import BrowserConnectError, IntegrationConnector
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

_PROVIDER_LABELS = {"atlassian": "Atlassian", "github": "GitHub"}
_CONNECT_REASON_CODES = frozenset(
    {"integration_not_connected", "integration_reauthentication_required"}
)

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
        connector: IntegrationConnector | None = None,
    ) -> McpExecutionResult:
        """Validate input and launch (or replay) one Ticket Execution."""
        with request_context():
            return await self._create_from_ticket(
                principal=principal,
                ticket=ticket,
                repository=repository,
                progress=progress,
                timeout_seconds=timeout_seconds,
                connector=connector,
            )

    async def _create_from_ticket(
        self,
        *,
        principal: UserIdentity,
        ticket: Any,
        repository: Any,
        progress: ProgressCallback | None = None,
        timeout_seconds: float | None = None,
        connector: IntegrationConnector | None = None,
    ) -> McpExecutionResult:
        started = time.monotonic()
        repo_text = repository if isinstance(repository, str) else str(repository)
        ticket_text = ticket if isinstance(ticket, str) else str(ticket)
        try:
            ticket_key = parse_ticket(ticket)
        except ValueError as exc:
            logger.info(
                "mcp_tool_validation_rejected",
                extra={
                    "context": {
                        "code": "invalid_ticket",
                        "duration_ms": int((time.monotonic() - started) * 1000),
                    }
                },
            )
            return self._rejected(ticket_text, repo_text, "invalid_ticket", str(exc))
        try:
            parsed_repo = parse_repository(repository)
        except ValueError as exc:
            logger.info(
                "mcp_tool_validation_rejected",
                extra={
                    "context": {
                        "code": "invalid_repository",
                        "ticket": ticket_key,
                        "duration_ms": int((time.monotonic() - started) * 1000),
                    }
                },
            )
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
                            "duration_ms": int((time.monotonic() - started) * 1000),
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
            state: dict[str, Any] = {
                "last_phase": None,
                "progress_key": None,
                "messages": [],
            }
            launch_task = asyncio.create_task(
                self._launch_with_connect(
                    principal=principal,
                    parsed_repo=parsed_repo,
                    ticket_key=ticket_key,
                    connector=connector,
                    progress=progress,
                    state=state,
                )
            )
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
                current = (
                    self._lookup_record(principal.user_key, active.execution_id)
                    if active is not None
                    else None
                )
                logger.warning(
                    "mcp_tool_timeout",
                    extra={
                        "context": {
                            "user_key": principal.user_key,
                            "ticket": ticket_key,
                            "execution_id": (
                                current.execution_id
                                if current is not None
                                else (active.execution_id if active else None)
                            ),
                            "status": current.status.value if current is not None else "TimedOut",
                            "duration_ms": int((time.monotonic() - started) * 1000),
                        }
                    },
                )
                return self._timeout_result(
                    ticket_key,
                    full_repo,
                    current or active,
                    messages=list(state["messages"]),
                )
            except asyncio.CancelledError:
                active = self._active_record(principal.user_key, ticket_key, full_repo)
                # Run the cancellation cleanup as its own task so a cancelled
                # request scope cannot interrupt it midway.
                cleanup = asyncio.create_task(
                    self._cancel_launch(launch_task, principal, ticket_key, full_repo)
                )
                cleanup.add_done_callback(self._consume_task_exception)
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    pass
                except Exception:  # noqa: BLE001 - cancellation is best effort
                    pass
                logger.info(
                    "mcp_tool_cancelled",
                    extra={
                        "context": {
                            "user_key": principal.user_key,
                            "ticket": ticket_key,
                            "execution_id": active.execution_id if active else None,
                            "duration_ms": int((time.monotonic() - started) * 1000),
                        }
                    },
                )
                raise
            except ExecutionServiceError as exc:
                record = self._record_for_error(exc, principal.user_key, ticket_key, full_repo)
                logger.info(
                    "mcp_tool_invocation_failed" if record is not None else "mcp_tool_rejected",
                    extra={
                        "context": {
                            "user_key": principal.user_key,
                            "ticket": ticket_key,
                            "code": exc.code,
                            "execution_id": record.execution_id if record is not None else None,
                            "status": record.status.value if record is not None else "Rejected",
                            "duration_ms": int((time.monotonic() - started) * 1000),
                        }
                    },
                )
                if record is not None:
                    result = self._result_from_record(
                        record,
                        ticket=ticket_key,
                        repository=full_repo,
                        messages=list(state["messages"]),
                    )
                    if result.error is None:
                        result.error = McpErrorDetail(
                            code=exc.code,
                            message=exc.message,
                            details=exc.details,
                        )
                    return result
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
                            "duration_ms": int((time.monotonic() - started) * 1000),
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
                        "phase": record.phase,
                        "duration_ms": int((time.monotonic() - started) * 1000),
                    }
                },
            )
            return self._result_from_record(
                record,
                ticket=ticket_key,
                repository=full_repo,
                messages=state["messages"],
            )

    @staticmethod
    def _connect_provider_for(exc: ExecutionServiceError) -> str | None:
        """Return the provider a rejected launch needs connected, if any."""
        if exc.code in {"github_not_connected", "github_reauth_required"}:
            return "github"
        if exc.code == "jira_not_connected":
            return "atlassian"
        if exc.code in {"jira_status_unavailable", "jira_issue_text_unavailable"}:
            details = exc.details if isinstance(exc.details, dict) else {}
            if details.get("reason") in _CONNECT_REASON_CODES:
                return "atlassian"
        return None

    async def _launch_with_connect(
        self,
        *,
        principal: UserIdentity,
        parsed_repo: ParsedRepository,
        ticket_key: str,
        connector: IntegrationConnector | None,
        progress: ProgressCallback | None,
        state: dict[str, Any],
    ) -> ExecutionRecord:
        """Launch once; if a connection is missing, connect in the browser and retry."""
        attempted: set[str] = set()
        while True:
            try:
                return await self._launch_service.launch(
                    owner=principal,
                    jira_issue_key=ticket_key,
                    repository_owner=parsed_repo.owner,
                    repository_name=parsed_repo.name,
                )
            except ExecutionServiceError as exc:
                provider = self._connect_provider_for(exc)
                if (
                    connector is None
                    or provider is None
                    or provider in attempted
                    or not connector.supports(provider)
                ):
                    raise
                attempted.add(provider)
                await self._connect_in_browser(
                    connector,
                    provider=provider,
                    user_key=principal.user_key,
                    progress=progress,
                    state=state,
                )

    async def _connect_in_browser(
        self,
        connector: IntegrationConnector,
        *,
        provider: str,
        user_key: str,
        progress: ProgressCallback | None,
        state: dict[str, Any],
    ) -> None:
        label = _PROVIDER_LABELS.get(provider, provider)
        logger.info(
            "mcp_auto_connect_started",
            extra={"context": {"user_key": user_key, "provider": provider}},
        )

        async def report(percent: float, message: str) -> None:
            await self._report(progress, percent, message, state)

        try:
            outcome = await connector.connect(provider, user_key=user_key, progress=report)
        except BrowserConnectError as exc:
            raise ExecutionServiceError(
                exc.message,
                code=exc.code,
                status_code=409,
                details=exc.details,
            ) from exc
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - keep unexpected text off the wire
            logger.warning(
                "mcp_auto_connect_failed",
                extra={
                    "context": {
                        "user_key": user_key,
                        "provider": provider,
                        "exception_type": type(exc).__name__,
                    }
                },
            )
            raise ExecutionServiceError(
                f"{label} could not be connected in the browser.",
                code="oauth_connect_failed",
                status_code=409,
            ) from exc
        if not outcome.connected:
            raise ExecutionServiceError(
                f"{label} could not be connected in the browser.",
                code="oauth_connect_failed",
                status_code=409,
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
        active: ExecutionRecord | None = None
        cached_id = state.get("execution_id")
        if isinstance(cached_id, str) and cached_id:
            # Once the Execution is known, read only that record instead of
            # listing every Execution on each poll.
            cached = self._lookup_record(principal.user_key, cached_id)
            if cached is not None and cached.status is ExecutionStatus.RUNNING:
                active = cached
        if active is None:
            active = self._active_record(principal.user_key, ticket, repository)
            if active is not None:
                state["execution_id"] = active.execution_id
        phase = active.phase if active is not None else None
        if phase is None:
            return
        percent, message = _PHASE_PROGRESS.get(phase, (50, f"Execution phase: {phase}"))
        stage_info: dict[str, Any] | None = None
        if phase == "agent_workflow" and active is not None:
            stage_info, completed = self._workflow_progress(principal.user_key, active.execution_id)
            if stage_info is not None:
                percent = 65 + min(14, completed * 2)
                message = f"Engineering workflow: {stage_info['agent_id']} is running"
                if stage_info.get("review_round"):
                    message += f" (review round {stage_info['review_round']})"
            elif state["last_phase"] == "agent_workflow":
                # Between stages the active pseudo-stage briefly disappears;
                # keep the last stage message instead of toggling.
                return
        progress_key = (
            phase,
            None
            if stage_info is None
            else (
                stage_info.get("agent_id"),
                stage_info.get("order"),
                stage_info.get("review_round"),
            ),
        )
        if progress_key == state["progress_key"]:
            return
        state["progress_key"] = progress_key
        state["last_phase"] = phase
        context: dict[str, Any] = {
            "execution_id": active.execution_id if active is not None else None,
            "phase": phase,
            "percent": percent,
            "message": message,
        }
        if stage_info is not None:
            context["agent_id"] = stage_info.get("agent_id")
            context["order"] = stage_info.get("order")
            context["review_round"] = stage_info.get("review_round")
        logger.info("mcp_tool_phase_changed", extra={"context": context})
        await self._report(progress, percent, message, state)

    def _workflow_progress(
        self, user_key: str, execution_id: str
    ) -> tuple[dict[str, Any] | None, int]:
        """Return the running workflow stage and completed-stage count, if known."""
        reader = getattr(self._executions, "workflow_for_user", None)
        if not callable(reader):
            return None, 0
        try:
            workflow = reader(user_key, execution_id)
        except Exception:  # noqa: BLE001 - progress is advisory
            return None, 0
        active_stage: dict[str, Any] | None = None
        completed = 0
        for stage in getattr(workflow, "stages", ()) or ():
            if getattr(stage, "status", None) == "running":
                active_stage = {
                    "agent_id": str(getattr(stage, "agent_id", "")),
                    "order": getattr(stage, "order", None),
                    "review_round": getattr(stage, "review_round", None),
                }
            else:
                completed += 1
        return active_stage, completed

    def _record_for_error(
        self,
        error: ExecutionServiceError,
        user_key: str,
        ticket: str,
        repository: str,
    ) -> ExecutionRecord | None:
        """Find the durable Execution record behind a launch-path failure."""
        execution_id: str | None = None
        details = error.details
        if isinstance(details, dict):
            candidate = details.get("execution_id")
            if isinstance(candidate, str) and candidate:
                execution_id = candidate
        if execution_id is not None:
            record = self._lookup_record(user_key, execution_id)
            if record is not None:
                return record
        return self._active_record(user_key, ticket, repository)

    def _lookup_record(self, user_key: str, execution_id: str) -> ExecutionRecord | None:
        getter = getattr(self._executions, "get_for_user", None)
        if callable(getter):
            try:
                return getter(user_key, execution_id)
            except ExecutionServiceError:
                # The real ExecutionManager reports a missing/foreign record
                # this way; no need to scan every Execution.
                return None
            except Exception:  # noqa: BLE001 - fall through to the list view
                pass
        try:
            for record in self._executions.list_for_user(user_key):
                if record.execution_id == execution_id:
                    return record
        except Exception:  # noqa: BLE001 - best effort lookup
            return None
        return None

    def _request_execution_cancel(self, user_key: str, execution_id: str) -> str:
        """Request cancellation; return ``cancelled``, ``refused`` or ``failed``."""
        try:
            self._executions.cancel(user_key, execution_id)
        except ExecutionServiceError as exc:
            if exc.code in {"cancellation_unavailable", "invalid_transition"}:
                # Git publication in progress, or the record already reached a
                # terminal state. Hard-cancelling the launch task here would
                # abandon an in-flight publication and lose its status.
                return "refused"
            logger.warning(
                "mcp_tool_cancellation_failed",
                extra={"context": {"execution_id": execution_id, "code": exc.code}},
            )
            return "failed"
        except Exception:  # noqa: BLE001 - cancellation is best effort
            logger.warning(
                "mcp_tool_cancellation_failed",
                extra={"context": {"execution_id": execution_id}},
            )
            return "failed"
        return "cancelled"

    @staticmethod
    def _consume_task_exception(task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            return
        try:
            task.exception()
        except Exception:  # noqa: BLE001 - best-effort observation
            pass

    async def _cancel_launch(
        self,
        launch_task: asyncio.Task[ExecutionRecord],
        principal: UserIdentity,
        ticket: str,
        repository: str,
        *,
        grace_seconds: float = 2.0,
    ) -> None:
        cancelled_ids: set[str] = set()
        refused = False
        active = self._active_record(principal.user_key, ticket, repository)
        if active is not None:
            outcome = self._request_execution_cancel(principal.user_key, active.execution_id)
            if outcome == "cancelled":
                cancelled_ids.add(active.execution_id)
            elif outcome == "refused":
                refused = True
        if refused:
            # The Execution is in publishing_git or already terminal. Let the
            # launch task finish its publication/unwind normally; cancelling it
            # hard here could abandon a push and leave the record Running.
            if launch_task.done():
                self._consume_task_exception(launch_task)
            return
        if not launch_task.done():
            done: set[asyncio.Task[ExecutionRecord]] = set()
            if cancelled_ids:
                # Give the workflow a brief chance to observe the cancellation
                # flag and finalize its durable records before hard-cancelling.
                done, _ = await asyncio.wait({launch_task}, timeout=grace_seconds)
            if not done:
                launch_task.cancel()
        if launch_task.done():
            try:
                launch_task.result()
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
                if (
                    self._request_execution_cancel(principal.user_key, active.execution_id)
                    == "cancelled"
                ):
                    cancelled_ids.add(active.execution_id)
                return
            if cancelled_ids:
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
        ticket: str,
        repository: str,
        active: ExecutionRecord | None,
        *,
        messages: list[str] | None = None,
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
            progress_messages=list(messages or []),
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
