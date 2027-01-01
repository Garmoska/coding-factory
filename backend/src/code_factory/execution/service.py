"""Execution lifecycle: atomic launch, cancellation, recovery, and History."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, NoReturn

from ..configuration.models import ConfigurationRequest, RequestStatus
from ..configuration.service import ConfigurationService
from ..identity.base import UserIdentity
from ..integrations.errors import IntegrationError, IntegrationNotConnected
from ..planner.service import PlannerContext, PlannerService, PlanningError
from ..planner.store import PlanRecord
from ..project_profile.service import InitFailure, InitService
from ..project_profile.store import InitRecord
from ..publication.models import GitPublicationStatus, JiraPublicationStatus
from ..publication.service import (
    ExecutionPublicationContext,
    PublicationService,
    WorkflowPublicationSummary,
)
from ..workflow.service import AgentWorkflowService, WorkflowContext, WorkflowResult
from ..workflow.store import WorkflowRecord
from ..workspace.branches import BranchPlan, BranchSelectionError, BranchSelector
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

# The composed task text is bounded so one long ticket cannot dominate the
# Planner and agent contexts (their own limits are much larger), while still
# leaving room for implementation grounding, draw facts, and acceptance
# criteria that Jira tickets commonly carry at the end of the description.
MAX_JIRA_TASK_TEXT_CHARS = 16000
# Appended when a ticket exceeds the bound so the Planner and agents can tell
# that the text they received is incomplete.
TASK_TEXT_TRUNCATION_MARKER = (
    "\n\n[Task text truncated by Code Factory: the ticket exceeds the "
    f"{MAX_JIRA_TASK_TEXT_CHARS}-character task text budget.]"
)
# Minimum interval between lazy Worker-lock recovery retries.
WORKER_RECOVERY_RETRY_SECONDS = 5.0


def _truncate_task_text(text: str) -> str:
    """Bound the composed task text at a paragraph boundary, never mid-sentence.

    A plain character slice used to cut a Jira grounding section mid-sentence.
    Prefer a section/paragraph break, then a line break, then a word boundary;
    a single unbroken run of text still falls back to the hard character bound.
    """
    if len(text) <= MAX_JIRA_TASK_TEXT_CHARS:
        return text
    budget = MAX_JIRA_TASK_TEXT_CHARS - len(TASK_TEXT_TRUNCATION_MARKER)
    head = text[:budget]
    for separator in ("\n\n", "\n", " "):
        cut = head.rfind(separator)
        if cut >= budget // 2:
            head = head[:cut]
            break
    return head.rstrip() + TASK_TEXT_TRUNCATION_MARKER


@dataclass(frozen=True)
class JiraIssueDetails:
    """Non-sensitive Jira ticket fields used to build the task text."""

    summary: str | None = None
    description: str | None = None
    issue_type: str | None = None
    priority: str | None = None
    status: str | None = None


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
        branch_selector: BranchSelector,
        init_service: InitService,
        planner_service: PlannerService,
        clone_base_url: str,
        agent_workflow: AgentWorkflowService | None = None,
        configuration: ConfigurationService | None = None,
        configuration_failure_notifier: (
            Callable[[ExecutionRecord, dict[str, Any]], None] | None
        ) = None,
        publication: PublicationService | None = None,
        jira_issue_status: Callable[[str, str], Awaitable[str | None]] | None = None,
        jira_issue_details: Callable[[str, str], Awaitable[JiraIssueDetails]] | None = None,
        blocked_jira_statuses: Collection[str] = (),
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._store = store
        self._history = history
        self._workspace = workspace
        self._worker = worker
        self._branch_selector = branch_selector
        self._init_service = init_service
        self._planner_service = planner_service
        self._clone_base_url = clone_base_url
        self._agent_workflow = agent_workflow
        self._configuration = configuration
        self._configuration_failure_notifier = configuration_failure_notifier
        self._publication = publication
        self._jira_issue_status = jira_issue_status
        self._jira_issue_details = jira_issue_details
        self._blocked_jira_statuses = tuple(sorted(blocked_jira_statuses))
        self._blocked_jira_statuses_folded = frozenset(
            status.casefold() for status in self._blocked_jira_statuses
        )
        self._now = now
        self._controllers: dict[str, CancellationController] = {}
        self._locks: dict[str, threading.RLock] = {}
        self._state_lock = threading.Lock()
        self._launch_tasks: dict[str, asyncio.Task[Any]] = {}
        self._deferred_releases: set[str] = set()
        self._worker_available = True
        self._recovery_retry_lock = threading.Lock()
        self._worker_retry_after = 0.0

    # ---- launch ---------------------------------------------------------

    def launch(
        self,
        *,
        owner: UserIdentity,
        jira_issue_key: str,
        repository_owner: str,
        repository_name: str,
        source_branch: str | None = None,
        jira_issue_summary: str | None = None,
        jira_issue_title: str | None = None,
        branch_summary: str | None = None,
        github_token: str,
        _launch_task: asyncio.Task[Any] | None = None,
    ) -> ExecutionRecord:
        """Claim the Worker, select the task branch, provision, and run INIT.

        Any rejection before the claim succeeds creates no Execution record.
        Once the record exists, failures are persisted as terminal states and
        the Worker is released.
        """
        if not self.ensure_worker_available():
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
            source_branch=source_branch or "",
            status=ExecutionStatus.RUNNING,
            phase=ExecutionPhase.PROVISIONING.value,
            jira_issue_summary=jira_issue_summary,
            jira_issue_title=jira_issue_title or branch_summary or jira_issue_summary,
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
        logger.info(
            "execution_launch_accepted",
            extra={
                "context": {
                    "execution_id": execution_id,
                    "user_key": owner.user_key,
                    "ticket": jira_issue_key,
                    "repository": full_name,
                }
            },
        )

        controller = CancellationController()
        with self._state_lock:
            self._controllers[execution_id] = controller
            self._locks[execution_id] = threading.RLock()
            if _launch_task is not None:
                self._launch_tasks[execution_id] = _launch_task
        # A cancellation request can arrive between record creation and
        # controller registration; honour it now instead of continuing work.
        try:
            stored = self._store.get(execution_id)
        except Exception:  # noqa: BLE001 - cancellation check is best effort
            stored = None
        if stored is not None and stored.status is ExecutionStatus.CANCELLED:
            controller.request_cancel()

        try:
            try:
                branch_plan = self._branch_selector.resolve(
                    clone_url=clone_url,
                    token=github_token,
                    issue_key=jira_issue_key,
                    summary=branch_summary or jira_issue_summary,
                    explicit_branch=source_branch,
                    cancellation=controller,
                )
            except BranchSelectionError as exc:
                self._branch_failed(execution_id, controller, exc)

            self._record_branch_selection(execution_id, record, branch_plan)

            try:
                metadata = self._workspace.provision(
                    owner_key=owner.user_key,
                    execution_id=execution_id,
                    clone_url=clone_url,
                    branch_plan=branch_plan,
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

            self._record_workspace_ready(execution_id, record, metadata)

            self._start_init(execution_id)
            try:
                init_record = self._init_service.run_if_needed(
                    workspace_path=metadata.path,
                    owner_key=owner.user_key,
                    execution_id=execution_id,
                    repository_full_name=full_name,
                    issue_key=jira_issue_key,
                    default_branch=branch_plan.default_branch,
                    task_branch=branch_plan.task_branch,
                    branch_created=metadata.branch_created,
                    convention_description=branch_plan.convention.describe(),
                    convention_source=branch_plan.convention.source,
                    cancellation=controller,
                )
            except InitFailure as exc:
                self._init_failed(execution_id, controller, exc)
            except Exception:
                logger.exception(
                    "init_error",
                    extra={"context": {"execution_id": execution_id}},
                )
                self._unexpected_after_start(
                    execution_id,
                    controller,
                    "init_error",
                    "The INIT operation failed unexpectedly.",
                )

            return self._record_ticket_ready(
                execution_id,
                record,
                init_record,
                controller,
            )
        except ExecutionServiceError:
            raise
        except Exception:
            logger.exception(
                "execution_launch_error",
                extra={"context": {"execution_id": execution_id}},
            )
            self._unexpected_after_start(
                execution_id,
                controller,
                "execution_launch_error",
                "The Execution failed during launch.",
            )

    async def launch_with_planning(
        self,
        *,
        owner: UserIdentity,
        jira_issue_key: str,
        repository_owner: str,
        repository_name: str,
        source_branch: str | None = None,
        jira_issue_summary: str | None = None,
        github_token: str,
    ) -> ExecutionRecord:
        """Run the synchronous Workspace/INIT launch, then plan before handoff.

        The Git/INIT phase is blocking, so it runs in a thread. Planning stays on
        the application event loop because the LLM provider's async HTTP client
        belongs to that loop.

        Before claiming the Worker or creating a record, the Jira issue status is
        read for the signed-in user. A ticket that is already In Review or Done
        (configurable) must not receive a new Execution.

        The Jira ticket is the authoritative task source: its summary,
        type/priority/status, and description are always read from Jira and
        composed into the task text. The request's optional summary is accepted
        for compatibility but is not used.
        """
        validate_launch_input(
            jira_issue_key=jira_issue_key,
            repository_owner=repository_owner,
            repository_name=repository_name,
            source_branch=source_branch,
        )
        await self._require_launchable_issue(owner.user_key, jira_issue_key)
        if self._jira_issue_details is None:
            # Directly constructed managers in tests without the Jira reader.
            task_text = (jira_issue_summary or "").strip() or None
            branch_summary: str | None = task_text
            issue_title = task_text
        else:
            details = await self._read_jira_issue_details(owner.user_key, jira_issue_key)
            task_text = self._compose_jira_task_text(details)
            if task_text is None:
                raise ExecutionServiceError(
                    "The Jira issue has no summary or description to work from.",
                    code="jira_issue_text_unavailable",
                    status_code=422,
                )
            issue_title = (details.summary or "").strip() or None
            branch_summary = issue_title or task_text
        launch_task = asyncio.current_task()
        try:
            record = await asyncio.to_thread(
                self.launch,
                owner=owner,
                jira_issue_key=jira_issue_key,
                repository_owner=repository_owner,
                repository_name=repository_name,
                source_branch=source_branch,
                jira_issue_summary=task_text,
                jira_issue_title=issue_title,
                branch_summary=branch_summary,
                github_token=github_token,
                _launch_task=launch_task,
            )
            return await self._continue_launch_with_planning(record, github_token)
        finally:
            if launch_task is not None:
                self._finish_launch_task(launch_task)

    async def _continue_launch_with_planning(
        self,
        record: ExecutionRecord,
        github_token: str,
    ) -> ExecutionRecord:
        execution_id = record.execution_id
        self._start_planning(execution_id)
        controller = self._controller_for(execution_id)
        context = PlannerContext(
            execution_id=execution_id,
            owner_key=record.owner.user_key,
            jira_issue_key=record.jira_issue_key,
            jira_issue_summary=record.jira_issue_summary,
            repository_full_name=record.repository.full_name,
            task_branch=record.task_branch or "",
            workspace_path=Path(record.workspace_path or ""),
            cancellation=controller,
        )
        try:
            plan = await self._planner_service.create_plan(context)
        except PlanningError as exc:
            self._planning_failed(execution_id, controller, exc)
        except Exception:
            logger.exception(
                "planning_error",
                extra={"context": {"execution_id": execution_id}},
            )
            self._unexpected_after_start(
                execution_id,
                controller,
                "planner_error",
                "The Planner failed unexpectedly.",
            )
        plan_ready = self._record_plan_ready(execution_id, record, plan)
        if self._agent_workflow is None:
            return plan_ready
        return await self._run_agent_workflow(plan_ready, plan, github_token)

    async def _require_launchable_issue(self, user_key: str, jira_issue_key: str) -> None:
        """Reject a launch when the Jira status is unreadable or terminal."""
        if self._jira_issue_status is None:
            return
        try:
            status = await self._jira_issue_status(user_key, jira_issue_key)
        except IntegrationNotConnected as exc:
            raise ExecutionServiceError(
                "Atlassian is not connected for this user; the Jira issue status "
                "cannot be checked.",
                code="jira_not_connected",
                status_code=409,
            ) from exc
        except IntegrationError as exc:
            raise ExecutionServiceError(
                "The Jira issue status could not be read; launches are blocked "
                "until the status can be verified.",
                code="jira_status_unavailable",
                status_code=503,
                details={"reason": exc.code},
            ) from exc
        except Exception as exc:  # noqa: BLE001 - launch gate must fail closed
            logger.exception(
                "jira_issue_status_failed",
                extra={"context": {"jira_issue_key": jira_issue_key}},
            )
            raise ExecutionServiceError(
                "The Jira issue status could not be read; launches are blocked "
                "until the status can be verified.",
                code="jira_status_unavailable",
                status_code=503,
            ) from exc

        normalized = (status or "").strip()
        if not normalized:
            raise ExecutionServiceError(
                "The Jira issue status could not be read; launches are blocked "
                "until the status can be verified.",
                code="jira_status_unavailable",
                status_code=503,
            )
        if normalized.casefold() in self._blocked_jira_statuses_folded:
            raise ExecutionServiceError(
                f"Jira issue {jira_issue_key} is in status '{normalized}', which is "
                "not launchable.",
                code="jira_status_not_launchable",
                status_code=409,
                details={
                    "status": normalized,
                    "blocked_statuses": list(self._blocked_jira_statuses),
                },
            )

    async def _read_jira_issue_details(
        self, user_key: str, jira_issue_key: str
    ) -> JiraIssueDetails:
        assert self._jira_issue_details is not None
        try:
            return await self._jira_issue_details(user_key, jira_issue_key)
        except IntegrationError as exc:
            raise ExecutionServiceError(
                "The Jira issue text could not be read; launches are blocked "
                "until it can be verified.",
                code="jira_issue_text_unavailable",
                status_code=503,
                details={"reason": exc.code},
            ) from exc
        except Exception as exc:  # noqa: BLE001 - launch gate must fail closed
            logger.exception(
                "jira_issue_details_failed",
                extra={"context": {"jira_issue_key": jira_issue_key}},
            )
            raise ExecutionServiceError(
                "The Jira issue text could not be read; launches are blocked "
                "until it can be verified.",
                code="jira_issue_text_unavailable",
                status_code=503,
            ) from exc

    @staticmethod
    def _compose_jira_task_text(details: JiraIssueDetails) -> str | None:
        summary = (details.summary or "").strip()
        description = (details.description or "").strip()
        attributes = " · ".join(
            part
            for part in (
                f"Issue type: {details.issue_type}" if details.issue_type else "",
                f"Priority: {details.priority}" if details.priority else "",
                f"Status: {details.status}" if details.status else "",
            )
            if part
        )
        sections = [summary, attributes, description]
        text = "\n\n".join(section for section in sections if section).strip()
        if not text:
            return None
        return _truncate_task_text(text).strip() or None

    async def _run_agent_workflow(
        self,
        record: ExecutionRecord,
        plan: PlanRecord,
        github_token: str,
    ) -> ExecutionRecord:
        """Run the engineering roles after a valid plan is durable."""
        execution_id = record.execution_id
        self._start_agent_workflow(execution_id)
        controller = self._controller_for(execution_id)
        context = WorkflowContext(
            execution_id=execution_id,
            owner_key=record.owner.user_key,
            jira_issue_key=record.jira_issue_key,
            jira_issue_summary=record.jira_issue_summary,
            repository_full_name=record.repository.full_name,
            task_branch=record.task_branch or "",
            default_branch=record.default_branch,
            base_commit_sha=record.base_commit_sha,
            workspace_path=Path(record.workspace_path or ""),
            cancellation=controller,
        )

        async def request_revision(requester_agent_id: str, reason: str) -> PlanRecord:
            return await self.request_plan_revision(
                user_key=record.owner.user_key,
                execution_id=execution_id,
                requester_agent_id=requester_agent_id,
                reason=reason,
            )

        try:
            result = await self._agent_workflow.run(
                context,
                plan=plan,
                request_revision=request_revision,
            )
        except Exception:
            logger.exception(
                "agent_workflow_error",
                extra={"context": {"execution_id": execution_id}},
            )
            self._unexpected_after_start(
                execution_id,
                controller,
                "agent_workflow_error",
                "The agent workflow failed unexpectedly.",
            )
        if result.status != "completed":
            await self._publish_blocked_to_jira(record, result)
            return self._record_workflow_result(execution_id, record, result)
        if self._publication is None:
            return self._record_workflow_result(execution_id, record, result)
        return await self._complete_with_publication(record, result, github_token=github_token)

    def _start_agent_workflow(self, execution_id: str) -> None:
        with self._lock_for(execution_id):
            current = self._store.get(execution_id)
            if current is None or current.status is not ExecutionStatus.RUNNING:
                self._release_for(execution_id)
                raise ExecutionServiceError(
                    "The Execution was cancelled before the agent workflow started.",
                    code="execution_cancelled",
                    status_code=409,
                    details={"execution_id": execution_id},
                )
            self._update_phase(current, ExecutionPhase.AGENT_WORKFLOW.value, at=self._now())
            self._store.save(current)
            self._append_history(
                current,
                "agent_workflow_started",
                at=current.last_used_at,
                details={},
            )
        self._update_worker_phase(execution_id, ExecutionPhase.AGENT_WORKFLOW.value)

    def _record_workflow_result(
        self,
        execution_id: str,
        fallback: ExecutionRecord,
        result: WorkflowResult,
    ) -> ExecutionRecord:
        current = fallback
        try:
            with self._lock_for(execution_id):
                current = self._load_or_record(execution_id, fallback)
                self._append_stage_events(current, result)

                if current.status is not ExecutionStatus.RUNNING:
                    if current.status is ExecutionStatus.CANCELLED:
                        raise ExecutionServiceError(
                            "The Execution was cancelled.",
                            code="execution_cancelled",
                            status_code=409,
                            details={"execution_id": execution_id},
                        )
                    return current

                if result.status == "completed":
                    current.plan_revision = result.plan_revision
                    self._update_phase(current, ExecutionPhase.COMPLETED.value, at=self._now())
                    self._transition(current, ExecutionStatus.COMPLETED, at=self._now())
                    self._store.save(current)
                    self._append_history(
                        current,
                        "agent_workflow_completed",
                        at=current.last_used_at,
                        details={
                            "stages": len(result.stages),
                            "review_rounds": result.review_rounds,
                        },
                    )
                elif result.status == "cancelled":
                    self._transition(
                        current,
                        ExecutionStatus.CANCELLED,
                        at=self._now(),
                        error={
                            "code": "cancelled",
                            "message": "Cancelled by the user.",
                        },
                    )
                    self._store.save(current)
                    self._append_history(
                        current,
                        "status_changed",
                        at=current.last_used_at,
                        details={"error_code": "cancelled"},
                    )
                else:
                    error = result.error or {
                        "code": "agent_workflow_failed",
                        "message": "The agent workflow failed.",
                    }
                    self._transition(
                        current,
                        ExecutionStatus.FAILED,
                        at=self._now(),
                        error={
                            "code": str(error.get("code", "agent_workflow_failed")),
                            "message": str(error.get("message", "The agent workflow failed.")),
                        },
                    )
                    current.diagnostics = self._workflow_diagnostics(result)
                    self._store.save(current)
                    self._append_history(
                        current,
                        "status_changed",
                        at=current.last_used_at,
                        details={"error_code": current.error["code"]},
                    )
        finally:
            self._release_for(execution_id)

        if result.status == "completed":
            return current
        if result.status == "cancelled":
            raise ExecutionServiceError(
                "The Execution was cancelled.",
                code="execution_cancelled",
                status_code=409,
                details={"execution_id": execution_id},
            )
        error = result.error or {
            "code": "agent_workflow_failed",
            "message": "The agent workflow failed.",
        }
        raise ExecutionServiceError(
            str(error.get("message", "The agent workflow failed.")),
            code=str(error.get("code", "agent_workflow_failed")),
            status_code=500,
            details={
                "execution_id": execution_id,
                "blocking_findings": [dict(finding) for finding in result.blocking_findings[:10]],
            },
        )

    async def _complete_with_publication(
        self,
        record: ExecutionRecord,
        result: WorkflowResult,
        *,
        github_token: str,
    ) -> ExecutionRecord:
        """Publish Git first, then Jira, keeping the two states independent."""
        assert self._publication is not None
        execution_id = record.execution_id
        controller = self._controller_for(execution_id)
        try:
            with self._lock_for(execution_id):
                current = self._load_or_record(execution_id, record)
                self._append_stage_events(current, result)
                if current.status is not ExecutionStatus.RUNNING:
                    self._raise_not_running(current)
                current.git_publication = {
                    "status": "pending",
                    "branch": current.task_branch or current.source_branch,
                }
                self._update_phase(current, ExecutionPhase.PUBLISHING_GIT.value, at=self._now())
                self._store.save(current)
                self._append_history(
                    current,
                    "git_publication_started",
                    at=current.last_used_at,
                    details={"branch": current.git_publication["branch"]},
                )
            self._update_worker_phase(execution_id, ExecutionPhase.PUBLISHING_GIT.value)

            if controller is not None and controller.is_cancelled:
                self._raise_cancelled(execution_id)

            context = self._publication_context(current, github_token)
            try:
                git_record = await asyncio.to_thread(self._publication.publish_git, context)
            except Exception:
                logger.exception(
                    "git_publication_error",
                    extra={"context": {"execution_id": execution_id}},
                )
                git_record = None

            if git_record is None:
                return self._fail_git_publication(
                    execution_id,
                    code="git_publication_error",
                    message="Git publication failed unexpectedly.",
                )

            git_published = git_record.status is GitPublicationStatus.PUBLISHED
            logger.info(
                "git_publication_finished",
                extra={
                    "context": {
                        "execution_id": execution_id,
                        "status": git_record.status.value,
                        "branch": git_record.branch,
                        "commit_sha": git_record.commit_sha,
                        "remote_sha": git_record.remote_sha,
                        "attempts": len(git_record.attempts),
                        "error_code": (git_record.error or {}).get("code"),
                    }
                },
            )
            with self._lock_for(execution_id):
                current = self._store.get(execution_id) or current
                current.git_publication = git_record.to_summary()
                self._store.save(current)
                self._append_history(
                    current,
                    "git_published" if git_published else "git_publication_failed",
                    at=current.last_used_at,
                    details={
                        "branch": git_record.branch,
                        "commit_sha": git_record.commit_sha,
                        "remote_sha": git_record.remote_sha,
                        "attempts": len(git_record.attempts),
                        "error_code": (git_record.error or {}).get("code"),
                    },
                )
                if not git_published and current.status is ExecutionStatus.RUNNING:
                    error = git_record.error or {
                        "code": "git_publication_failed",
                        "message": "Git publication failed.",
                    }
                    self._transition(
                        current,
                        ExecutionStatus.FAILED,
                        at=self._now(),
                        error={
                            "code": str(error.get("code", "git_publication_failed")),
                            "message": str(error.get("message", "Git publication failed.")),
                        },
                    )
                    current.diagnostics = [current.error["message"]]
                    self._store.save(current)
                    self._append_history(
                        current,
                        "status_changed",
                        at=current.last_used_at,
                        details={"error_code": current.error["code"]},
                    )

            if not git_published:
                if current.status is ExecutionStatus.CANCELLED:
                    self._raise_cancelled(execution_id)
                error = git_record.error or {
                    "code": "git_publication_failed",
                    "message": "Git publication failed.",
                }
                raise ExecutionServiceError(
                    str(error.get("message", "Git publication failed.")),
                    code=str(error.get("code", "git_publication_failed")),
                    status_code=500,
                    details={
                        "execution_id": execution_id,
                        "commit_sha": git_record.commit_sha,
                        "branch": git_record.branch,
                        "workspace_preserved": True,
                    },
                )

            with self._lock_for(execution_id):
                current = self._store.get(execution_id) or current
                if current.status is not ExecutionStatus.RUNNING:
                    return current
                self._update_phase(current, ExecutionPhase.GIT_PUBLISHED.value, at=self._now())
                self._store.save(current)
            self._update_worker_phase(execution_id, ExecutionPhase.GIT_PUBLISHED.value)

            with self._lock_for(execution_id):
                current = self._store.get(execution_id) or current
                if current.status is not ExecutionStatus.RUNNING:
                    return current
                self._update_phase(current, ExecutionPhase.PUBLISHING_JIRA.value, at=self._now())
                self._store.save(current)
                self._append_history(
                    current,
                    "jira_publication_started",
                    at=current.last_used_at,
                    details={"issue_key": current.jira_issue_key},
                )
            self._update_worker_phase(execution_id, ExecutionPhase.PUBLISHING_JIRA.value)

            try:
                jira_record = await self._publication.publish_jira_success(
                    context=context,
                    git_record=git_record,
                    summary=self._workflow_summary(result),
                )
            except Exception:
                logger.exception(
                    "jira_publication_error",
                    extra={"context": {"execution_id": execution_id}},
                )
                jira_record = None

            if jira_record is None and self._publication is not None:
                stored_jira = getattr(self._publication, "jira_record", None)
                if callable(stored_jira):
                    try:
                        jira_record = stored_jira(execution_id)
                    except Exception:  # noqa: BLE001 - status lookup is best effort
                        logger.exception(
                            "jira_publication_record_lookup_failed",
                            extra={"context": {"execution_id": execution_id}},
                        )
                        jira_record = None

            logger.info(
                "jira_publication_finished",
                extra={
                    "context": {
                        "execution_id": execution_id,
                        "mode": "success",
                        "status": (
                            jira_record.status.value if jira_record is not None else "error"
                        ),
                        "comment_posted": (
                            jira_record.comment_posted if jira_record is not None else None
                        ),
                        "transition_status": (
                            jira_record.transition_status if jira_record is not None else None
                        ),
                        "transition_name": (
                            jira_record.transition_name if jira_record is not None else None
                        ),
                        "attempts": (
                            len(jira_record.attempts) if jira_record is not None else None
                        ),
                        "next_action": (
                            jira_record.next_action if jira_record is not None else None
                        ),
                    }
                },
            )
            with self._lock_for(execution_id):
                current = self._store.get(execution_id) or current
                if jira_record is not None:
                    current.jira_publication = jira_record.to_summary()
                if current.status is ExecutionStatus.RUNNING:
                    current.plan_revision = result.plan_revision
                    self._update_phase(current, ExecutionPhase.COMPLETED.value, at=self._now())
                    self._transition(current, ExecutionStatus.COMPLETED, at=self._now())
                    if jira_record is not None and (
                        jira_record.status is not JiraPublicationStatus.SUCCEEDED
                    ):
                        current.diagnostics = [
                            "Git publication succeeded, but Jira publication "
                            f"is {jira_record.status.value}; use the safe retry operation."
                        ]
                    self._store.save(current)
                    self._append_history(
                        current,
                        "agent_workflow_completed",
                        at=current.last_used_at,
                        details={
                            "stages": len(result.stages),
                            "review_rounds": result.review_rounds,
                            "git_commit_sha": git_record.commit_sha,
                        },
                    )
                    if jira_record is not None:
                        self._append_history(
                            current,
                            self._jira_event(jira_record),
                            at=current.last_used_at,
                            details={
                                "status": jira_record.status.value,
                                "comment_posted": jira_record.comment_posted,
                                "transition_status": jira_record.transition_status,
                                "transition_name": jira_record.transition_name,
                                "attempts": len(jira_record.attempts),
                                "next_action": jira_record.next_action,
                            },
                        )
                else:
                    self._store.save(current)
                return current
        finally:
            self._release_for(execution_id)

    def _fail_git_publication(
        self,
        execution_id: str,
        *,
        code: str,
        message: str,
    ) -> ExecutionRecord:
        with self._lock_for(execution_id):
            current = self._store.get(execution_id)
            if current is None:
                raise ExecutionServiceError(
                    "The Execution record disappeared during publication.",
                    code="execution_state_lost",
                    status_code=500,
                    details={"execution_id": execution_id},
                )
            current.git_publication = {
                "status": "failed",
                "branch": current.task_branch or current.source_branch,
                "error": {"code": code, "message": message},
            }
            if current.status is ExecutionStatus.RUNNING:
                self._transition(
                    current,
                    ExecutionStatus.FAILED,
                    at=self._now(),
                    error={"code": code, "message": message},
                )
                current.diagnostics = [message]
                self._store.save(current)
                self._append_history(
                    current,
                    "status_changed",
                    at=current.last_used_at,
                    details={"error_code": code},
                )
            else:
                self._store.save(current)
        if current.status is ExecutionStatus.CANCELLED:
            self._raise_cancelled(execution_id)
        raise ExecutionServiceError(
            message,
            code=code,
            status_code=500,
            details={"execution_id": execution_id, "workspace_preserved": True},
        )

    async def _publish_blocked_to_jira(
        self,
        record: ExecutionRecord,
        result: WorkflowResult,
    ) -> None:
        """Publish the Jira outcome for a non-completed workflow.

        Requirement/configuration blockers comment and attempt On Hold.
        Other failed attempts post a comment-only failure report (with the
        Execution id and diagnostics) so the ticket explains what went wrong.
        Cancellations do not comment.
        """
        error = result.error or {}
        code = str(error.get("code", ""))
        self._notify_configuration_failure(record, error)
        if self._publication is None:
            return
        if self._blocked_publication_applies(code):
            blocked = True
        elif result.status == "failed":
            blocked = False
        else:
            return
        current = self._store.get(record.execution_id) or record
        context = self._publication_context(current, None)
        diagnostics = self._workflow_diagnostics(result)
        error_code = code or "agent_workflow_failed"
        error_message = str(error.get("message", ""))
        try:
            if blocked:
                jira_record = await self._publication.publish_jira_blocked(
                    context=context,
                    error_code=error_code,
                    error_message=error_message,
                    diagnostics=diagnostics,
                )
            else:
                jira_record = await self._publication.publish_jira_failure(
                    context=context,
                    error_code=error_code,
                    error_message=error_message,
                    diagnostics=diagnostics,
                )
        except Exception:
            logger.exception(
                "jira_failure_publication_error",
                extra={
                    "context": {
                        "execution_id": record.execution_id,
                        "mode": "on_hold" if blocked else "comment_only",
                    }
                },
            )
            try:
                if blocked:
                    fallback = self._publication.record_blocked_failure(
                        context=context,
                        error_code=error_code,
                        error_message=error_message,
                    )
                else:
                    fallback = self._publication.record_failure(
                        context=context,
                        error_code=error_code,
                        error_message=error_message,
                    )
            except Exception:
                logger.exception(
                    "jira_failure_publication_record_error",
                    extra={"context": {"execution_id": record.execution_id}},
                )
                return
            self._record_jira_publication_summary(record.execution_id, fallback)
            return
        self._record_jira_publication_summary(record.execution_id, jira_record)

    @classmethod
    def _blocked_publication_applies(cls, code: str) -> bool:
        if code.startswith("configuration_"):
            return True
        return code in cls._CONFIGURATION_FAILURE_CODES or code in {
            "insufficient_requirements",
            "requirements_contradictory",
            "requirements_unclear",
            "missing_information",
            "plan_revision_limit",
        }

    def _record_jira_publication_summary(self, execution_id: str, jira_record: Any) -> None:
        try:
            with self._lock_for(execution_id):
                current = self._store.get(execution_id)
                if current is None:
                    return
                current.jira_publication = jira_record.to_summary()
                current.last_used_at = self._now()
                self._store.save(current)
                logger.info(
                    "jira_publication_finished",
                    extra={
                        "context": {
                            "execution_id": execution_id,
                            "mode": getattr(jira_record, "mode", None),
                            "status": jira_record.status.value,
                            "comment_posted": jira_record.comment_posted,
                            "transition_status": jira_record.transition_status,
                            "attempts": len(jira_record.attempts),
                            "next_action": jira_record.next_action,
                        }
                    },
                )
                self._append_history(
                    current,
                    self._jira_event(jira_record),
                    at=current.last_used_at,
                    details={
                        "status": jira_record.status.value,
                        "mode": jira_record.mode,
                        "comment_posted": jira_record.comment_posted,
                        "transition_status": jira_record.transition_status,
                        "attempts": len(jira_record.attempts),
                        "next_action": jira_record.next_action,
                    },
                )
        except Exception:
            logger.exception(
                "jira_publication_summary_failed",
                extra={"context": {"execution_id": execution_id}},
            )

    @staticmethod
    def _jira_event(jira_record: Any) -> str:
        status = jira_record.status.value
        if status == JiraPublicationStatus.SUCCEEDED.value:
            return "jira_publication_succeeded"
        if status == JiraPublicationStatus.PARTIAL.value:
            return "jira_publication_partial"
        return "jira_publication_failed"

    def _append_stage_events(self, current: ExecutionRecord, result: WorkflowResult) -> None:
        for stage in result.stages:
            self._append_history(
                current,
                "agent_stage_completed",
                at=self._now(),
                details={
                    "agent_id": stage.agent_id,
                    "order": stage.order,
                    "run_id": stage.run_id,
                    "status": stage.status,
                    "summary": stage.summary[:500],
                    "review_verdict": stage.review_verdict,
                    "tests_passed": stage.tests_passed,
                    "review_round": stage.review_round,
                    "plan_revision": stage.plan_revision,
                    "requested_plan_revision": stage.requested_plan_revision,
                },
            )

    def _publication_context(
        self,
        record: ExecutionRecord,
        token: str | None,
    ) -> ExecutionPublicationContext:
        return ExecutionPublicationContext(
            execution_id=record.execution_id,
            owner_key=record.owner.user_key,
            jira_issue_key=record.jira_issue_key,
            jira_issue_summary=record.jira_issue_title or record.jira_issue_summary,
            branch=record.task_branch or record.source_branch,
            clone_url=record.repository.clone_url,
            workspace_path=record.workspace_path or "",
            base_commit_sha=record.base_commit_sha,
            token=token,
        )

    @staticmethod
    def _workflow_summary(result: WorkflowResult) -> WorkflowPublicationSummary:
        tests_passed: bool | None = None
        review_verdict: str | None = None
        for stage in result.stages:
            if stage.agent_id.endswith("TESTER_AGENT") and stage.tests_passed is not None:
                tests_passed = stage.tests_passed
            if stage.agent_id.endswith("REVIEWER_AGENT") and stage.review_verdict:
                review_verdict = stage.review_verdict
        return WorkflowPublicationSummary(
            stages=len(result.stages),
            tests_passed=tests_passed,
            review_verdict=review_verdict,
            review_rounds=result.review_rounds,
        )

    def _raise_not_running(self, current: ExecutionRecord) -> NoReturn:
        if current.status is ExecutionStatus.CANCELLED:
            self._raise_cancelled(current.execution_id)
        raise ExecutionServiceError(
            f"A {current.status.value} Execution cannot publish.",
            code="invalid_transition",
            status_code=409,
            details={"execution_id": current.execution_id, "status": current.status.value},
        )

    @staticmethod
    def _raise_cancelled(execution_id: str) -> NoReturn:
        raise ExecutionServiceError(
            "The Execution was cancelled.",
            code="execution_cancelled",
            status_code=409,
            details={"execution_id": execution_id},
        )

    # ---- publication reads / retry -------------------------------------

    def publication_for_user(self, user_key: str, execution_id: str) -> dict[str, Any]:
        """Return the separate Git and Jira publication states."""
        record = self.get_for_user(user_key, execution_id)
        if self._publication is None:
            return {
                "execution_id": record.execution_id,
                "git": record.git_publication,
                "jira": record.jira_publication,
            }
        git_record = self._publication.git_record(record.execution_id)
        jira_record = self._publication.jira_record(record.execution_id)
        return {
            "execution_id": record.execution_id,
            "git": git_record.to_public_dict() if git_record else record.git_publication,
            "jira": jira_record.to_public_dict() if jira_record else record.jira_publication,
        }

    async def retry_jira_publication(self, user_key: str, execution_id: str) -> dict[str, Any]:
        """Retry only Jira publication; development is never rerun."""
        record = self.get_for_user(user_key, execution_id)
        if self._publication is None:
            raise ExecutionServiceError(
                "Jira publication is not configured for this instance.",
                code="publication_not_configured",
                status_code=409,
                details={"execution_id": execution_id},
            )
        git_record = self._publication.git_record(record.execution_id)
        if git_record is None or git_record.status is not GitPublicationStatus.PUBLISHED:
            raise ExecutionServiceError(
                "Git publication has not succeeded; Jira publication cannot be retried.",
                code="git_not_published",
                status_code=409,
                details={"execution_id": execution_id},
            )
        if record.status is ExecutionStatus.RUNNING:
            raise ExecutionServiceError(
                "The Execution is still running.",
                code="execution_running",
                status_code=409,
                details={"execution_id": execution_id},
            )
        try:
            jira_record = await self._publication.retry_jira(
                user_key=user_key,
                execution_id=record.execution_id,
            )
        except Exception as exc:
            code = getattr(exc, "code", "jira_publication_failed")
            status_code = (
                404 if code in {"jira_publication_not_found", "execution_not_found"} else 409
            )
            raise ExecutionServiceError(
                str(exc),
                code=str(code),
                status_code=status_code,
                details={"execution_id": execution_id},
            ) from exc
        self._record_jira_publication_summary(record.execution_id, jira_record)
        return {
            "execution_id": record.execution_id,
            "git": git_record.to_public_dict(),
            "jira": jira_record.to_public_dict(),
        }

    _CONFIGURATION_FAILURE_CODES = frozenset(
        {
            "configuration_unavailable",
            "configuration_timeout",
            "configuration_secret_target_tracked",
            "configuration_store_error",
            "configuration_write_failed",
            "configuration_expired",
            "configuration_superseded",
            "git_exclusion_unavailable",
            "git_check_failed",
            "secret_template",
            "template_format_mismatch",
            "template_missing",
            "template_unreadable",
            "template_not_text",
            "unsupported_config_format",
            "invalid_config_file",
            "invalid_configuration_path",
            "invalid_config_value",
            "field_type_mismatch",
            "non_scalar_config_key",
            "unsupported_field_type",
            "duplicate_config_key",
            "nested_config_key",
            "config_file_unreadable",
            "config_file_too_large",
            "config_file_not_text",
            "workspace_missing",
            "path_escape",
            "git_path_denied",
        }
    )

    def _notify_configuration_failure(
        self,
        record: ExecutionRecord,
        error: Mapping[str, Any],
    ) -> None:
        """Give Phase 9 a safe hook for Jira comment/On Hold publication.

        No Jira call is made in Phase 8. The default notifier is ``None``.
        """
        notifier = self._configuration_failure_notifier
        if notifier is None:
            return
        code = str(error.get("code", ""))
        if code not in self._CONFIGURATION_FAILURE_CODES and not code.startswith("configuration_"):
            return
        try:
            notifier(
                record,
                {
                    "code": code,
                    "message": str(error.get("message", ""))[:2000],
                },
            )
        except Exception:
            logger.exception(
                "configuration_failure_notification_failed",
                extra={"context": {"execution_id": record.execution_id}},
            )

    @staticmethod
    def _workflow_diagnostics(result: WorkflowResult) -> list[str]:
        diagnostics: list[str] = []
        for finding in result.blocking_findings[:10]:
            issue = str(finding.get("issue") or finding.get("summary") or "blocking finding")[:300]
            location = finding.get("location")
            diagnostics.append(f"{str(location)[:200]}: {issue}" if location else issue)
        if not diagnostics and result.error:
            diagnostics.append(f"{result.error.get('code')}: {result.error.get('message')}"[:1200])
        return diagnostics

    def _start_planning(self, execution_id: str) -> None:
        with self._lock_for(execution_id):
            current = self._store.get(execution_id)
            if current is None or current.status is not ExecutionStatus.RUNNING:
                self._release_for(execution_id)
                raise ExecutionServiceError(
                    "The Execution was cancelled before planning started.",
                    code="execution_cancelled",
                    status_code=409,
                    details={"execution_id": execution_id},
                )
            self._update_phase(current, ExecutionPhase.PLANNING.value, at=self._now())
            self._store.save(current)
            self._append_history(
                current,
                "planning_started",
                at=current.last_used_at,
                details={},
            )
        self._update_worker_phase(execution_id, ExecutionPhase.PLANNING.value)

    def _planning_failed(
        self,
        execution_id: str,
        controller: CancellationController | None,
        failure: PlanningError,
    ) -> NoReturn:
        cancelled = failure.cancelled or bool(controller is not None and controller.is_cancelled)
        try:
            with self._lock_for(execution_id):
                current = self._store.get(execution_id)
                if current is not None and current.status is ExecutionStatus.RUNNING:
                    error = {
                        "code": "cancelled" if cancelled else failure.code,
                        "message": ("Cancelled by the user." if cancelled else failure.message),
                    }
                    self._transition(
                        current,
                        ExecutionStatus.CANCELLED if cancelled else ExecutionStatus.FAILED,
                        at=self._now(),
                        error=error,
                    )
                    current.plan_status = "cancelled" if cancelled else "failed"
                    if failure.issues:
                        current.diagnostics = [
                            f"{issue.code}: {issue.message}" for issue in failure.issues[:10]
                        ]
                    self._store.save(current)
                    self._append_history(
                        current,
                        "status_changed",
                        at=current.last_used_at,
                        details={
                            "error_code": error["code"],
                            "attempts": failure.attempts,
                            "issue_codes": [issue.code for issue in failure.issues[:10]],
                        },
                    )
        finally:
            self._release_for(execution_id)
        if cancelled:
            raise ExecutionServiceError(
                "The Execution was cancelled.",
                code="execution_cancelled",
                status_code=409,
                details={"execution_id": execution_id},
            )
        raise ExecutionServiceError(
            failure.message,
            code=failure.code,
            status_code=500,
            details={
                "execution_id": execution_id,
                "attempts": failure.attempts,
                "issues": failure.issue_dicts(),
            },
        )

    def _record_plan_ready(
        self,
        execution_id: str,
        fallback: ExecutionRecord,
        plan: PlanRecord,
    ) -> ExecutionRecord:
        with self._lock_for(execution_id):
            current = self._load_or_record(execution_id, fallback)
            if current.status is not ExecutionStatus.RUNNING:
                self._release_for(execution_id)
                raise ExecutionServiceError(
                    "The Execution was cancelled before the plan handoff.",
                    code="execution_cancelled",
                    status_code=409,
                    details={"execution_id": execution_id},
                )
            current.plan_id = plan.plan_id
            current.plan_revision = plan.revision
            current.plan_status = plan.status
            self._update_phase(current, ExecutionPhase.PLAN_READY.value, at=self._now())
            self._store.save(current)
            self._append_history(
                current,
                "plan_ready",
                at=current.last_used_at,
                details={
                    "plan_id": plan.plan_id,
                    "revision": plan.revision,
                },
            )
        self._update_worker_phase(execution_id, ExecutionPhase.PLAN_READY.value)
        return current

    async def request_plan_revision(
        self,
        *,
        user_key: str,
        execution_id: str,
        requester_agent_id: str,
        reason: str,
    ) -> PlanRecord:
        """Runtime entry point for an agent-requested plan revision."""
        record = self.get_for_user(user_key, execution_id)
        if record.status is not ExecutionStatus.RUNNING:
            raise ExecutionServiceError(
                f"A {record.status.value} Execution cannot revise its plan.",
                code="invalid_transition",
                status_code=409,
                details={"status": record.status.value},
            )
        current = self._planner_service.get(
            user_key=record.owner.user_key,
            execution_id=record.execution_id,
        )
        if current is None:
            raise ExecutionServiceError(
                "No Execution Plan has been generated for this Execution.",
                code="plan_not_found",
                status_code=404,
                details={"execution_id": execution_id},
            )
        controller = self._controller_for(execution_id)
        context = PlannerContext(
            execution_id=execution_id,
            owner_key=record.owner.user_key,
            jira_issue_key=record.jira_issue_key,
            jira_issue_summary=record.jira_issue_summary,
            repository_full_name=record.repository.full_name,
            task_branch=record.task_branch or "",
            workspace_path=Path(record.workspace_path or ""),
            cancellation=controller,
        )
        try:
            revised = await self._planner_service.request_revision(
                context,
                current=current,
                requester_agent_id=requester_agent_id,
                reason=reason,
            )
        except PlanningError as exc:
            raise ExecutionServiceError(
                "The plan revision was rejected; the current plan remains in force.",
                code=("execution_cancelled" if exc.cancelled else "plan_revision_rejected"),
                status_code=409 if exc.cancelled else 422,
                details={
                    "execution_id": execution_id,
                    "reason": exc.code,
                    "issues": exc.issue_dicts(),
                },
            ) from exc
        with self._lock_for(execution_id):
            current_record = self._store.get(execution_id) or record
            current_record.plan_id = revised.plan_id
            current_record.plan_revision = revised.revision
            current_record.plan_status = revised.status
            current_record.last_used_at = self._now()
            self._store.save(current_record)
            self._append_history(
                current_record,
                "plan_revised",
                at=current_record.last_used_at,
                details={
                    "plan_id": revised.plan_id,
                    "revision": revised.revision,
                    "change_note": revised.change_note,
                },
            )
        return revised

    def _record_branch_selection(
        self,
        execution_id: str,
        fallback: ExecutionRecord,
        branch_plan: BranchPlan,
    ) -> None:
        with self._lock_for(execution_id):
            current = self._load_or_record(execution_id, fallback)
            if current.status is not ExecutionStatus.RUNNING:
                self._release_for(execution_id)
                raise ExecutionServiceError(
                    "The Execution was cancelled before the task branch was selected.",
                    code="execution_cancelled",
                    status_code=409,
                    details={"execution_id": execution_id},
                )
            current.default_branch = branch_plan.default_branch
            current.task_branch = branch_plan.task_branch
            current.source_branch = branch_plan.task_branch
            current.base_branch = branch_plan.clone_branch
            self._update_phase(current, ExecutionPhase.BRANCH_SELECTED.value, at=self._now())
            self._store.save(current)
            self._append_history(
                current,
                "branch_selected",
                at=current.last_used_at,
                details=branch_plan.to_dict(),
            )
        self._update_worker_phase(execution_id, ExecutionPhase.BRANCH_SELECTED.value)

    def _record_workspace_ready(
        self,
        execution_id: str,
        fallback: ExecutionRecord,
        metadata: Any,
    ) -> None:
        with self._lock_for(execution_id):
            current = self._load_or_record(execution_id, fallback)
            if current.status is not ExecutionStatus.RUNNING:
                self._release_for(execution_id)
                raise ExecutionServiceError(
                    "The Execution was cancelled during provisioning.",
                    code="execution_cancelled",
                    status_code=409,
                    details={"execution_id": execution_id},
                )
            finished_at = self._now()
            self._update_phase(current, ExecutionPhase.WORKSPACE_READY.value, at=finished_at)
            current.base_commit_sha = metadata.base_commit_sha
            current.workspace_path = metadata.path
            current.default_branch = metadata.default_branch or current.default_branch
            current.task_branch = metadata.task_branch or current.task_branch
            current.base_branch = metadata.base_branch or current.base_branch
            current.branch_created = metadata.branch_created
            current.source_branch = current.task_branch or current.source_branch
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
                details={
                    "base_commit_sha": metadata.base_commit_sha,
                    "task_branch": metadata.task_branch,
                    "branch_created": metadata.branch_created,
                },
            )
        self._update_worker_phase(execution_id, ExecutionPhase.WORKSPACE_READY.value)

    def _start_init(self, execution_id: str) -> None:
        with self._lock_for(execution_id):
            current = self._store.get(execution_id)
            if current is None or current.status is not ExecutionStatus.RUNNING:
                self._release_for(execution_id)
                raise ExecutionServiceError(
                    "The Execution was cancelled before INIT started.",
                    code="execution_cancelled",
                    status_code=409,
                    details={"execution_id": execution_id},
                )
            self._update_phase(current, ExecutionPhase.INIT.value, at=self._now())
            self._store.save(current)
            self._append_history(
                current,
                "init_started",
                at=current.last_used_at,
                details={},
            )
        self._update_worker_phase(execution_id, ExecutionPhase.INIT.value)

    def _record_ticket_ready(
        self,
        execution_id: str,
        fallback: ExecutionRecord,
        init_record: InitRecord,
        controller: CancellationController,
    ) -> ExecutionRecord:
        if controller.is_cancelled:
            self._unexpected_after_start(
                execution_id,
                controller,
                "cancelled",
                "The Execution was cancelled during INIT.",
            )
        with self._lock_for(execution_id):
            current = self._load_or_record(execution_id, fallback)
            if current.status is not ExecutionStatus.RUNNING:
                self._release_for(execution_id)
                raise ExecutionServiceError(
                    "The Execution was cancelled before the Ticket Execution handoff.",
                    code="execution_cancelled",
                    status_code=409,
                    details={"execution_id": execution_id},
                )
            current.init_id = init_record.init_id
            current.init_status = init_record.status.value
            self._update_phase(
                current,
                ExecutionPhase.TICKET_EXECUTION_READY.value,
                at=self._now(),
            )
            self._store.save(current)
            self._append_history(
                current,
                "init_completed",
                at=current.last_used_at,
                details={
                    "init_id": init_record.init_id,
                    "status": init_record.status.value,
                    "profile_last_updated": init_record.profile_last_updated,
                },
            )
        self._update_worker_phase(
            execution_id,
            ExecutionPhase.TICKET_EXECUTION_READY.value,
        )
        return current

    def _update_worker_phase(self, execution_id: str, phase: str) -> None:
        try:
            self._worker.update_phase(execution_id, phase)
        except Exception:
            logger.warning(
                "worker_claim_phase_update_failed",
                extra={"context": {"execution_id": execution_id}},
            )

    def _branch_failed(
        self,
        execution_id: str,
        controller: CancellationController,
        exc: BranchSelectionError,
    ) -> NoReturn:
        cancelled = controller.is_cancelled
        try:
            with self._lock_for(execution_id):
                current = self._store.get(execution_id)
                if current is not None and current.status is ExecutionStatus.RUNNING:
                    error = (
                        {"code": "cancelled", "message": "Cancelled by the user."}
                        if cancelled
                        else {"code": exc.code, "message": exc.message}
                    )
                    self._transition(
                        current,
                        ExecutionStatus.CANCELLED if cancelled else ExecutionStatus.FAILED,
                        at=self._now(),
                        error=error,
                    )
                    current.diagnostics = list(exc.diagnostics)
                    self._store.save(current)
                    self._append_history(
                        current,
                        "status_changed",
                        at=current.last_used_at,
                        details={"error_code": error["code"]},
                    )
        finally:
            self._release_for(execution_id)
        if cancelled:
            raise ExecutionServiceError(
                "The Execution was cancelled.",
                code="execution_cancelled",
                status_code=409,
                details={"execution_id": execution_id},
            )
        details: dict[str, Any] = {"execution_id": execution_id}
        details.update(exc.details)
        raise ExecutionServiceError(
            "Could not determine the task branch; the Ticket Execution was not started.",
            code=exc.code,
            status_code=500,
            details=details,
        )

    def _init_failed(
        self,
        execution_id: str,
        controller: CancellationController,
        failure: InitFailure,
    ) -> NoReturn:
        cancelled = controller.is_cancelled or failure.cancelled
        try:
            with self._lock_for(execution_id):
                current = self._store.get(execution_id)
                if current is not None and current.status is ExecutionStatus.RUNNING:
                    error = {
                        "code": "cancelled" if cancelled else "init_failed",
                        "message": (
                            "Cancelled by the user." if cancelled else "The INIT operation failed."
                        ),
                    }
                    self._transition(
                        current,
                        ExecutionStatus.CANCELLED if cancelled else ExecutionStatus.FAILED,
                        at=self._now(),
                        error=error,
                    )
                    current.init_id = failure.record.init_id
                    current.init_status = failure.record.status.value
                    current.diagnostics = list(failure.record.diagnostics)
                    self._store.save(current)
                    self._append_history(
                        current,
                        "status_changed",
                        at=current.last_used_at,
                        details={
                            "error_code": error["code"],
                            "init_id": failure.record.init_id,
                        },
                    )
        finally:
            self._release_for(execution_id)
        if cancelled:
            raise ExecutionServiceError(
                "The Execution was cancelled.",
                code="execution_cancelled",
                status_code=409,
                details={"execution_id": execution_id},
            )
        raise ExecutionServiceError(
            "The INIT operation failed; the Ticket Execution was not started. "
            "Retry with a new Execution.",
            code="init_failed",
            status_code=500,
            details={
                "execution_id": execution_id,
                "init_id": failure.record.init_id,
            },
        )

    def _unexpected_after_start(
        self,
        execution_id: str,
        controller: CancellationController,
        code: str,
        message: str,
    ) -> NoReturn:
        cancelled = controller.is_cancelled
        try:
            with self._lock_for(execution_id):
                current = self._store.get(execution_id)
                if current is not None and current.status is ExecutionStatus.RUNNING:
                    error = {
                        "code": "cancelled" if cancelled else code,
                        "message": "Cancelled by the user." if cancelled else message,
                    }
                    self._transition(
                        current,
                        ExecutionStatus.CANCELLED if cancelled else ExecutionStatus.FAILED,
                        at=self._now(),
                        error=error,
                    )
                    self._store.save(current)
                    self._append_history(
                        current,
                        "status_changed",
                        at=current.last_used_at,
                        details={"error_code": error["code"]},
                    )
        finally:
            self._release_for(execution_id)
        if cancelled:
            raise ExecutionServiceError(
                "The Execution was cancelled.",
                code="execution_cancelled",
                status_code=409,
                details={"execution_id": execution_id},
            )
        raise ExecutionServiceError(
            message,
            code=code,
            status_code=500,
            details={"execution_id": execution_id},
        )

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
                            "code": str(metadata.error.get("code", "clone_failed"))
                            if metadata.error
                            else "clone_failed",
                            "message": str(metadata.error.get("message"))
                            if metadata.error
                            else "Workspace provisioning failed.",
                        }
                    )
                    self._transition(current, target, at=self._now(), error=error)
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
                    self._transition(
                        current,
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

    def init_for_user(self, user_key: str, execution_id: str) -> InitRecord:
        """Return the separate INIT operation result for an owned Execution."""
        record = self.get_for_user(user_key, execution_id)
        init_record = self._init_service.get(
            user_key=record.owner.user_key,
            execution_id=record.execution_id,
        )
        if init_record is None:
            raise ExecutionServiceError(
                "No INIT operation has run for this Execution.",
                code="init_not_found",
                status_code=404,
                details={"execution_id": record.execution_id},
            )
        return init_record

    def plan_for_user(self, user_key: str, execution_id: str) -> PlanRecord:
        """Return the current validated plan for an owned Execution."""
        record = self.get_for_user(user_key, execution_id)
        plan = self._planner_service.get(
            user_key=record.owner.user_key,
            execution_id=record.execution_id,
        )
        if plan is None:
            raise ExecutionServiceError(
                "No Execution Plan has been generated for this Execution.",
                code="plan_not_found",
                status_code=404,
                details={"execution_id": record.execution_id},
            )
        return plan

    def workflow_for_user(self, user_key: str, execution_id: str) -> WorkflowRecord:
        """Return the current engineering workflow result for an owned Execution."""
        record = self.get_for_user(user_key, execution_id)
        if self._agent_workflow is None:
            raise ExecutionServiceError(
                "No agent workflow has run for this Execution.",
                code="workflow_not_found",
                status_code=404,
                details={"execution_id": record.execution_id},
            )
        workflow = self._agent_workflow.get(
            user_key=record.owner.user_key,
            execution_id=record.execution_id,
        )
        if workflow is None:
            raise ExecutionServiceError(
                "No agent workflow has run for this Execution.",
                code="workflow_not_found",
                status_code=404,
                details={"execution_id": record.execution_id},
            )
        return workflow

    # ---- configuration progress ----------------------------------------

    def configuration_requested(self, request: ConfigurationRequest) -> None:
        """Runtime observer: expose that the workflow is waiting for the user."""
        running = False
        with self._lock_for(request.execution_id):
            current = self._store.get(request.execution_id)
            if current is None or current.status is not ExecutionStatus.RUNNING:
                return
            running = True
            self._update_phase(current, ExecutionPhase.AWAITING_CONFIGURATION.value, at=self._now())
            self._store.save(current)
            self._append_history(
                current,
                "configuration_requested",
                at=current.last_used_at,
                details=self._configuration_details(request),
            )
        if running:
            self._update_worker_phase(
                request.execution_id,
                ExecutionPhase.AWAITING_CONFIGURATION.value,
            )

    def configuration_resolved(self, request: ConfigurationRequest) -> None:
        """Runtime observer: record the terminal outcome of a request."""
        event = {
            RequestStatus.APPLIED: "configuration_applied",
            RequestStatus.FAILED: "configuration_failed",
            RequestStatus.CANCELLED: "configuration_cancelled",
            RequestStatus.EXPIRED: "configuration_expired",
        }.get(request.status, "configuration_resolved")
        running = False
        with self._lock_for(request.execution_id):
            current = self._store.get(request.execution_id)
            if current is None:
                return
            if current.status is ExecutionStatus.RUNNING:
                running = True
                self._update_phase(current, ExecutionPhase.AGENT_WORKFLOW.value, at=self._now())
                self._store.save(current)
            self._append_history(
                current,
                event,
                at=current.last_used_at,
                details=self._configuration_details(request),
            )
        if running:
            self._update_worker_phase(
                request.execution_id,
                ExecutionPhase.AGENT_WORKFLOW.value,
            )

    @staticmethod
    def _configuration_details(request: ConfigurationRequest) -> dict[str, Any]:
        return {
            "request_id": request.request_id,
            "target_file": request.target_file,
            "template_file": request.template_file,
            "status": request.status.value,
            "secret_bearing": request.secret_bearing,
            "excluded_from_git": request.excluded_from_git,
            "parameters": [field.name for field in request.fields],
            "applied_parameters": list(request.applied_parameters),
            "error_code": (request.error.get("code") if isinstance(request.error, dict) else None),
        }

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
            # Always propagate the cancellation to a live controller so a
            # Racing launch cannot keep working after the record was cancelled.
            controller = self._controller_for(execution_id)
            if controller is not None:
                controller.request_cancel()
            return record
        if record.status is not ExecutionStatus.RUNNING:
            raise ExecutionServiceError(
                f"A {record.status.value} Execution cannot be cancelled.",
                code="invalid_transition",
                status_code=409,
                details={"status": record.status.value},
            )

        with self._lock_for(execution_id):
            current = self._store.get(execution_id) or record
            if current.status is ExecutionStatus.RUNNING:
                if current.phase in {
                    ExecutionPhase.PUBLISHING_GIT.value,
                    ExecutionPhase.GIT_PUBLISHED.value,
                    ExecutionPhase.PUBLISHING_JIRA.value,
                }:
                    raise ExecutionServiceError(
                        "The Execution cannot be cancelled while publication is in progress.",
                        code="cancellation_unavailable",
                        status_code=409,
                        details={"phase": current.phase},
                    )
                self._transition(
                    current,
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
        if self._configuration is not None:
            self._configuration.cancel_pending(execution_id)
        controller = self._controller_for(execution_id)
        if controller is not None:
            controller.request_cancel()
        self._release_for(execution_id)
        return current

    # ---- worker view / recovery ----------------------------------------

    def worker_view(self, user_key: str) -> dict[str, Any]:
        if not self._worker_available and not self.ensure_worker_available():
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

    def ensure_worker_available(self) -> bool:
        """Retry startup recovery once the Worker lock is free again.

        Another process (for example an MCP STDIO server sharing the storage
        root) may hold the Worker lock while the HTTP server starts. Recovery
        must be able to succeed after that process releases the lock instead
        of leaving the Worker unavailable until a restart.
        """
        if self._worker_available:
            return True
        with self._recovery_retry_lock:
            if self._worker_available:
                return True
            now = time.monotonic()
            if now < self._worker_retry_after:
                return False
            self.recover()
            if not self._worker_available:
                self._worker_retry_after = now + WORKER_RECOVERY_RETRY_SECONDS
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
                    self._transition(
                        record,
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
            for record in records:
                self._finalize_stale_workflow(record)
            if self._configuration is not None:
                try:
                    self._configuration.expire_all_pending()
                except Exception:
                    logger.exception("configuration_expiry_failed", extra={"context": {}})
            try:
                self._cleanup_locked()
            except Exception:
                logger.exception("workspace_cleanup_failed", extra={"context": {}})
        finally:
            self._worker.release_recovery()
        self._worker_available = True
        logger.info("execution_recovery_complete", extra={"context": {}})

    def _finalize_stale_workflow(self, record: ExecutionRecord) -> None:
        """Close a workflow record left ``running`` for a terminal Execution."""
        finalizer = getattr(self._agent_workflow, "finalize_incomplete", None)
        if not callable(finalizer) or record.status is ExecutionStatus.RUNNING:
            return
        if record.status is ExecutionStatus.CANCELLED:
            status, code, message = (
                "cancelled",
                "cancelled",
                "The Execution was cancelled.",
            )
        elif record.status is ExecutionStatus.INTERRUPTED:
            status, code, message = (
                "failed",
                "execution_interrupted",
                "The Execution was interrupted before the workflow finished.",
            )
        elif record.status is ExecutionStatus.FAILED:
            error = record.error if isinstance(record.error, dict) else {}
            status, code, message = (
                "failed",
                str(error.get("code") or "workflow_incomplete"),
                str(error.get("message") or "The workflow did not finish."),
            )
        else:
            status, code, message = (
                "failed",
                "workflow_incomplete",
                "The workflow record was left running after the Execution finished.",
            )
        try:
            finalizer(
                user_key=record.owner.user_key,
                execution_id=record.execution_id,
                status=status,
                code=code,
                message=message,
            )
        except Exception:  # noqa: BLE001 - recovery must continue
            logger.exception(
                "workflow_recovery_failed",
                extra={"context": {"execution_id": record.execution_id}},
            )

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

    @staticmethod
    def _update_phase(
        current: ExecutionRecord,
        phase: str,
        *,
        at: datetime | None = None,
    ) -> None:
        previous = current.phase
        current.update_phase(phase, at=at or current.last_used_at)
        if previous != phase:
            logger.info(
                "execution_phase_changed",
                extra={
                    "context": {
                        "execution_id": current.execution_id,
                        "from_phase": previous,
                        "to_phase": phase,
                    }
                },
            )

    @staticmethod
    def _transition(
        current: ExecutionRecord,
        status: ExecutionStatus,
        *,
        at: datetime | None = None,
        error: dict[str, Any] | None = None,
    ) -> bool:
        changed = current.transition(status, at=at or current.last_used_at, error=error)
        if changed and status in TERMINAL_STATUSES:
            duration_ms: int | None = None
            if current.started_at is not None and current.finished_at is not None:
                duration_ms = int((current.finished_at - current.started_at).total_seconds() * 1000)
            logger.info(
                "execution_finished",
                extra={
                    "context": {
                        "execution_id": current.execution_id,
                        "status": status.value,
                        "phase": current.phase,
                        "duration_ms": duration_ms,
                        "error_code": (current.error or {}).get("code"),
                    }
                },
            )
        return changed

    def _lock_for(self, execution_id: str) -> threading.RLock:
        with self._state_lock:
            return self._locks.setdefault(execution_id, threading.RLock())

    def _controller_for(self, execution_id: str) -> CancellationController | None:
        with self._state_lock:
            return self._controllers.get(execution_id)

    def _release_for(self, execution_id: str) -> None:
        with self._state_lock:
            launch_task = self._launch_tasks.get(execution_id)
            if launch_task is not None and not launch_task.done():
                self._deferred_releases.add(execution_id)
                return
        self._release_now(execution_id)

    def _finish_launch_task(self, task: asyncio.Task[Any]) -> None:
        with self._state_lock:
            execution_ids = [
                execution_id
                for execution_id, active_task in self._launch_tasks.items()
                if active_task is task
            ]
            for execution_id in execution_ids:
                self._launch_tasks.pop(execution_id, None)
            releases = [item for item in execution_ids if item in self._deferred_releases]
            self._deferred_releases.difference_update(releases)
        for execution_id in releases:
            self._release_now(execution_id)

    def _release_now(self, execution_id: str) -> None:
        self._worker.release(execution_id)
        with self._state_lock:
            self._controllers.pop(execution_id, None)
            self._locks.pop(execution_id, None)
            self._launch_tasks.pop(execution_id, None)
            self._deferred_releases.discard(execution_id)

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
