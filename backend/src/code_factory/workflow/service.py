"""Runtime-owned engineering workflow: roles, handoffs, gates, and reports.

The workflow is the only component that invokes agents. It consumes a validated
Execution Plan, gives each agent only explicit artifacts, validates the role
result, and decides the next role. Agents never call each other, never commit or
push, and never change requirements or the plan.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..agents.definition import AgentDefinition
from ..agents.registry import AgentRegistry
from ..agents.roles import (
    ANALYST_AGENT_ID,
    CODEBASE_ANALYST_AGENT_ID,
    DEVELOPER_AGENT_ID,
    E2E_TESTER_AGENT_ID,
    REVIEWER_AGENT_ID,
    TESTER_AGENT_ID,
    RolePolicyError,
    validate_role_tools,
)
from ..configuration.secrets import is_secret_file
from ..execution.cancellation import CancellationController
from ..execution.models import utc_now
from ..planner.store import PlanRecord
from ..project_profile.profile import PROFILE_FILENAME
from ..runtime.agent_runtime import (
    AgentRunRequest,
    AgentRuntime,
    AgentRuntimeError,
)
from ..runtime.context import ContextArtifact
from ..tools.base import ToolContext
from ..tools.builtin import IGNORED_DIRECTORIES
from ..tools.redaction import SecretRedactor
from .contracts import (
    AgentContractError,
    Escalation,
    parse_e2e_outcome,
    parse_escalation,
    parse_review_outcome,
    parse_tester_outcome,
    safe_finding,
    safe_findings,
    validate_declared_outputs,
)
from .store import (
    WorkflowRecord,
    WorkflowStageRecord,
    WorkflowStore,
    WorkflowStoreError,
)

logger = logging.getLogger(__name__)

MAX_REVIEW_ATTEMPTS = 5
MAX_PLAN_REVISIONS = 2
DEFAULT_RETRY_POLICY: dict[str, Any] = {
    "max_attempts": 5,
    "delays_seconds": [2, 4, 8, 16],
}


class WorkflowError(Exception):
    """A safe, structured workflow failure."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.message = message
        self.code = code
        self.details = dict(details or {})
        super().__init__(message)


class WorkflowCancelled(Exception):
    """The Execution was cancelled during the agent workflow."""


@dataclass(frozen=True)
class WorkflowContext:
    """Explicit execution context. It contains no credentials or history."""

    execution_id: str
    owner_key: str
    jira_issue_key: str
    jira_issue_summary: str | None
    repository_full_name: str
    task_branch: str
    default_branch: str | None
    base_commit_sha: str | None
    workspace_path: Path
    cancellation: CancellationController | None = None


@dataclass(frozen=True)
class WorkflowStage:
    """One accepted agent invocation within the workflow."""

    agent_id: str
    order: int
    run_id: str | None
    status: str
    summary: str
    report_markdown: str
    structured_result: dict[str, Any]
    errors: tuple[str, ...] = ()
    requested_plan_revision: bool = False
    review_verdict: str | None = None
    tests_passed: bool | None = None
    review_round: int | None = None
    plan_revision: int = 1

    def to_record(self) -> WorkflowStageRecord:
        return WorkflowStageRecord(
            agent_id=self.agent_id,
            order=self.order,
            run_id=self.run_id,
            status=self.status,
            summary=self.summary,
            report_markdown=self.report_markdown,
            structured_result=dict(self.structured_result),
            errors=list(self.errors),
            requested_plan_revision=self.requested_plan_revision,
            review_verdict=self.review_verdict,
            tests_passed=self.tests_passed,
            review_round=self.review_round,
            plan_revision=self.plan_revision,
        )


@dataclass(frozen=True)
class WorkflowResult:
    """The durable outcome of one engineering workflow."""

    status: str
    workflow_id: str
    stages: tuple[WorkflowStage, ...]
    review_rounds: int
    plan: dict[str, Any]
    plan_revision: int
    blocking_findings: tuple[dict[str, Any], ...]
    error: dict[str, Any] | None


RevisionHandler = Callable[[str, str], Awaitable[PlanRecord]]


@dataclass
class _RunState:
    plan_record: PlanRecord
    workflow_id: str = ""
    started_at: datetime | None = None
    stages: list[WorkflowStage] = field(default_factory=list)
    review_rounds: int = 0
    blocking_findings: list[dict[str, Any]] = field(default_factory=list)
    active_stage: WorkflowStage | None = None


class AgentWorkflowService:
    """Execute a validated plan through the approved engineering roles."""

    def __init__(
        self,
        *,
        registry: AgentRegistry,
        runtime: AgentRuntime,
        store: WorkflowStore,
        redactor: SecretRedactor | None = None,
        now: Callable[[], datetime] = utc_now,
        max_review_attempts: int = MAX_REVIEW_ATTEMPTS,
        max_plan_revisions: int = MAX_PLAN_REVISIONS,
        workflow_id_factory: Callable[[], str] | None = None,
    ) -> None:
        if not 1 <= max_review_attempts <= MAX_REVIEW_ATTEMPTS:
            raise ValueError(f"max_review_attempts must be between 1 and {MAX_REVIEW_ATTEMPTS}.")
        if not 1 <= max_plan_revisions <= MAX_PLAN_REVISIONS:
            raise ValueError(f"max_plan_revisions must be between 1 and {MAX_PLAN_REVISIONS}.")
        self._registry = registry
        self._runtime = runtime
        self._store = store
        self._redactor = redactor or SecretRedactor()
        self._now = now
        self._max_review_attempts = max_review_attempts
        self._max_plan_revisions = max_plan_revisions
        self._new_workflow_id = workflow_id_factory or (lambda: uuid.uuid4().hex)

    def get(self, *, user_key: str, execution_id: str) -> WorkflowRecord | None:
        return self._store.get(user_key=user_key, execution_id=execution_id)

    def finalize_incomplete(
        self,
        *,
        user_key: str,
        execution_id: str,
        status: str,
        code: str,
        message: str,
    ) -> bool:
        """Finalize a workflow record left ``running`` by a crash or hard stop.

        The Execution record is authoritative: when it is already terminal (or
        is being marked Interrupted during recovery) a lingering ``running``
        workflow record must not stay in progress forever.
        """
        record = self._store.get(user_key=user_key, execution_id=execution_id)
        if record is None or record.status != "running":
            return False
        finished_at = self._now()
        record.status = status
        record.finished_at = finished_at
        record.error = {"code": code, "message": message}
        for stage in record.stages:
            if stage.status == "running":
                stage.status = "failed"
                stage.errors = list(stage.errors) + [code]
                if not stage.summary:
                    stage.summary = self._redactor.redact_text(message[:2000])
        try:
            self._store.save(record)
        except WorkflowStoreError:
            logger.exception(
                "workflow_result_persist_failed",
                extra={"context": {"execution_id": execution_id}},
            )
            return False
        logger.info(
            "workflow_finalized_incomplete",
            extra={
                "context": {
                    "execution_id": execution_id,
                    "status": status,
                    "error_code": code,
                }
            },
        )
        return True

    async def run(
        self,
        context: WorkflowContext,
        *,
        plan: PlanRecord,
        request_revision: RevisionHandler | None = None,
    ) -> WorkflowResult:
        """Run the plan to a durable result, never raising for expected failures."""
        workflow_id = self._new_workflow_id()
        started_at = self._now()
        state = _RunState(plan_record=plan, workflow_id=workflow_id, started_at=started_at)
        status = "completed"
        error: dict[str, Any] | None = None
        logger.info(
            "workflow_started",
            extra={
                "context": {
                    "execution_id": context.execution_id,
                    "workflow_id": workflow_id,
                    "plan_id": plan.plan_id,
                    "plan_revision": plan.revision,
                    "agents": len(plan.plan.get("agents", []))
                    if isinstance(plan.plan, dict)
                    else 0,
                }
            },
        )
        self._persist_progress(context, state)
        cancellation: asyncio.CancelledError | None = None
        try:
            await self._execute(context, state, request_revision)
        except asyncio.CancelledError as exc:
            # A hard cancellation (for example an MCP client stopping the tool
            # call) must still finalize the durable workflow record instead of
            # leaving it ``running`` forever.
            cancellation = exc
            status = "cancelled"
            error = {"code": "cancelled", "message": "The Execution was cancelled."}
        except WorkflowCancelled:
            status = "cancelled"
            error = {"code": "cancelled", "message": "The Execution was cancelled."}
        except WorkflowError as exc:
            status = "failed"
            error = {"code": exc.code, "message": exc.message}
            if exc.details:
                error["details"] = exc.details
        except AgentContractError as exc:
            status = "failed"
            error = {"code": exc.code, "message": exc.message}
        except AgentRuntimeError as exc:
            if exc.code == "cancelled":
                status = "cancelled"
                error = {"code": "cancelled", "message": "The Execution was cancelled."}
            else:
                status = "failed"
                error = {"code": "agent_failed", "message": exc.message}
        except Exception:
            logger.exception(
                "agent_workflow_error",
                extra={"context": {"execution_id": context.execution_id}},
            )
            status = "failed"
            error = {
                "code": "workflow_error",
                "message": "The agent workflow failed unexpectedly.",
            }

        record = self._record(
            workflow_id=workflow_id,
            context=context,
            state=state,
            status=status,
            started_at=started_at,
            finished_at=self._now(),
            error=error,
        )
        try:
            self._store.save(record)
        except WorkflowStoreError:
            logger.exception(
                "workflow_result_persist_failed",
                extra={"context": {"execution_id": context.execution_id}},
            )
            if status == "completed":
                status = "failed"
                error = {
                    "code": "workflow_store_error",
                    "message": "The workflow result could not be persisted.",
                }
                record = self._record(
                    workflow_id=workflow_id,
                    context=context,
                    state=state,
                    status=status,
                    started_at=started_at,
                    finished_at=self._now(),
                    error=error,
                )

        logger.info(
            "workflow_finished",
            extra={
                "context": {
                    "execution_id": context.execution_id,
                    "workflow_id": workflow_id,
                    "status": status,
                    "stages": len(state.stages),
                    "review_rounds": state.review_rounds,
                    "duration_ms": max(
                        0,
                        int((record.finished_at - started_at).total_seconds() * 1000)
                        if record.finished_at is not None
                        else 0,
                    ),
                    "error_code": (error or {}).get("code"),
                }
            },
        )
        if cancellation is not None:
            raise cancellation
        return WorkflowResult(
            status=status,
            workflow_id=workflow_id,
            stages=tuple(state.stages),
            review_rounds=state.review_rounds,
            plan=dict(state.plan_record.plan),
            plan_revision=state.plan_record.revision,
            blocking_findings=tuple(state.blocking_findings),
            error=error,
        )

    # ---- orchestration --------------------------------------------------

    async def _execute(
        self,
        context: WorkflowContext,
        state: _RunState,
        request_revision: RevisionHandler | None,
    ) -> None:
        revisions = 0
        carried: dict[str, WorkflowStage] = {}
        carryable = {ANALYST_AGENT_ID.casefold(), CODEBASE_ANALYST_AGENT_ID.casefold()}
        while True:
            planned = self._planned_agents(state.plan_record)
            self._preflight(planned)
            planned_ids = {str(item.get("agent_id", "")).casefold() for item in planned}
            # Completed analysis reports stay valid across a plan revision; a
            # re-dispatch should not re-investigate the repository from scratch.
            current: dict[str, WorkflowStage] = {
                key: stage
                for key, stage in carried.items()
                if key in planned_ids and key in carryable and stage.status == "completed"
            }
            restarted = False

            for plan_agent in planned:
                self._check_cancel(context)
                if str(plan_agent.get("agent_id", "")).casefold() in current:
                    continue
                stage = await self._run_stage(
                    context,
                    state,
                    plan_agent,
                    current,
                    review_round=None,
                )
                current[stage.agent_id.casefold()] = stage
                self._raise_for_failed_stage(stage)
                escalation = self._escalation_for(stage)
                if escalation is not None:
                    carried.update(current)
                    state.plan_record, revisions = await self._apply_revision(
                        state, stage.agent_id, escalation, request_revision, revisions
                    )
                    restarted = True
                    break
            if restarted:
                continue

            reviewer = current.get(REVIEWER_AGENT_ID.casefold())
            if reviewer is not None:
                # Count every Reviewer verdict across plan revisions so a
                # revision cannot reset the five-attempt Review-Fix bound.
                state.review_rounds = max(
                    1,
                    sum(
                        1
                        for stage in state.stages
                        if stage.agent_id.casefold() == REVIEWER_AGENT_ID.casefold()
                        and stage.review_verdict is not None
                    ),
                )

            while True:
                # A failed mandatory test is routed to the Developer exactly
                # like a Reviewer changes_required verdict. Both consume the
                # same bounded Review-Fix attempts.
                findings = self._repair_findings(state.plan_record, current, reviewer)
                if findings is None:
                    state.blocking_findings = []
                    self._evaluate_gates(state.plan_record, current)
                    return

                state.blocking_findings = self._redact_findings(findings)
                if state.review_rounds >= self._max_review_attempts:
                    raise WorkflowError(
                        self._exhaustion_message(state, reviewer),
                        code="review_attempts_exhausted",
                        details={"blocking_findings": state.blocking_findings},
                    )

                developer_plan = self._plan_agent(state.plan_record, DEVELOPER_AGENT_ID)
                if developer_plan is None:
                    if reviewer is None:
                        # No Developer can repair the mandatory test failure;
                        # surface the real gate failure.
                        self._evaluate_gates(state.plan_record, current)
                    raise WorkflowError(
                        "The workflow requires changes but no Developer is planned.",
                        code="review_fix_unavailable",
                    )

                state.review_rounds += 1
                fix = await self._run_stage(
                    context,
                    state,
                    developer_plan,
                    current,
                    review_round=state.review_rounds,
                    extra_artifacts=self._review_artifacts(
                        state.blocking_findings,
                        current,
                        include_developer=True,
                        include_tester=True,
                        include_e2e=True,
                    ),
                )
                current[fix.agent_id.casefold()] = fix
                self._raise_for_failed_stage(fix)
                escalation = self._escalation_for(fix)
                if escalation is not None:
                    state.plan_record, revisions = await self._apply_revision(
                        state, fix.agent_id, escalation, request_revision, revisions
                    )
                    restarted = True
                    break

                tester_plan = self._plan_agent(state.plan_record, TESTER_AGENT_ID)
                if tester_plan is not None:
                    retest = await self._run_stage(
                        context,
                        state,
                        tester_plan,
                        current,
                        review_round=state.review_rounds,
                        extra_artifacts=self._review_artifacts(
                            state.blocking_findings,
                            current,
                            include_developer=True,
                            include_tester=True,
                            include_e2e=True,
                        ),
                    )
                    current[retest.agent_id.casefold()] = retest
                    self._raise_for_failed_stage(retest)
                    escalation = self._escalation_for(retest)
                    if escalation is not None:
                        state.plan_record, revisions = await self._apply_revision(
                            state,
                            retest.agent_id,
                            escalation,
                            request_revision,
                            revisions,
                        )
                        restarted = True
                        break

                e2e_plan = self._plan_agent(state.plan_record, E2E_TESTER_AGENT_ID)
                if e2e_plan is not None:
                    e2e_retest = await self._run_stage(
                        context,
                        state,
                        e2e_plan,
                        current,
                        review_round=state.review_rounds,
                        extra_artifacts=self._review_artifacts(
                            state.blocking_findings,
                            current,
                            include_developer=True,
                            include_tester=True,
                            include_e2e=True,
                        ),
                    )
                    current[e2e_retest.agent_id.casefold()] = e2e_retest
                    self._raise_for_failed_stage(e2e_retest)
                    escalation = self._escalation_for(e2e_retest)
                    if escalation is not None:
                        state.plan_record, revisions = await self._apply_revision(
                            state,
                            e2e_retest.agent_id,
                            escalation,
                            request_revision,
                            revisions,
                        )
                        restarted = True
                        break

                reviewer_plan = self._plan_agent(state.plan_record, REVIEWER_AGENT_ID)
                if reviewer_plan is None:
                    # Without a Reviewer the mandatory retest is the signal;
                    # re-evaluate the gates on the next pass.
                    reviewer = None
                    continue
                reviewer = await self._run_stage(
                    context,
                    state,
                    reviewer_plan,
                    current,
                    review_round=state.review_rounds,
                    extra_artifacts=self._review_artifacts(
                        state.blocking_findings,
                        current,
                        include_developer=True,
                        include_tester=True,
                        include_e2e=True,
                    ),
                )
                current[reviewer.agent_id.casefold()] = reviewer
                self._raise_for_failed_stage(reviewer)
                escalation = self._escalation_for(reviewer)
                if escalation is not None:
                    state.plan_record, revisions = await self._apply_revision(
                        state,
                        reviewer.agent_id,
                        escalation,
                        request_revision,
                        revisions,
                    )
                    restarted = True
                    break

            if restarted:
                continue

    # ---- stage execution ------------------------------------------------

    async def _run_stage(
        self,
        context: WorkflowContext,
        state: _RunState,
        plan_agent: dict[str, Any],
        prior_stages: dict[str, WorkflowStage],
        *,
        review_round: int | None,
        extra_artifacts: Sequence[ContextArtifact] = (),
    ) -> WorkflowStage:
        plan_record = state.plan_record
        state.active_stage = self._active_stage(plan_agent, plan_record, review_round)
        started_at = self._now()
        logger.info(
            "workflow_stage_started",
            extra={
                "context": {
                    "execution_id": context.execution_id,
                    "agent_id": str(plan_agent.get("agent_id", "")),
                    "order": plan_agent.get("order"),
                    "review_round": review_round,
                    "plan_revision": plan_record.revision,
                }
            },
        )
        self._persist_progress(context, state)
        stage = await self._run_stage_once(
            context,
            plan_record,
            plan_agent,
            prior_stages,
            review_round=review_round,
            extra_artifacts=extra_artifacts,
        )
        if stage.status == "failed" and "agent_contract_invalid" in stage.errors:
            # One bounded corrective re-dispatch: a model that produced a valid
            # envelope but the wrong structured_result gets a chance to fix it
            # before the whole Execution fails.
            correction = ContextArtifact(
                "contract_correction",
                (
                    "Your previous result was rejected by the Runtime contract: "
                    f"{stage.summary}\n"
                    "Return exactly one JSON envelope. structured_result must be a JSON "
                    "object with the role-specific fields required by your instructions; "
                    "for the Tester that includes a boolean tests_passed and a commands "
                    "list of every command you ran with its actual result."
                ),
                "runtime",
            )
            stage = await self._run_stage_once(
                context,
                plan_record,
                plan_agent,
                prior_stages,
                review_round=review_round,
                extra_artifacts=tuple(extra_artifacts) + (correction,),
            )
        state.active_stage = None
        state.stages.append(stage)
        self._persist_progress(context, state)
        logger.info(
            "workflow_stage_completed",
            extra={
                "context": {
                    "execution_id": context.execution_id,
                    "agent_id": stage.agent_id,
                    "order": stage.order,
                    "run_id": stage.run_id,
                    "status": stage.status,
                    "review_verdict": stage.review_verdict,
                    "tests_passed": stage.tests_passed,
                    "review_round": review_round,
                    "duration_ms": max(0, int((self._now() - started_at).total_seconds() * 1000)),
                    "errors": list(stage.errors[:5]),
                }
            },
        )
        return stage

    async def _run_stage_once(
        self,
        context: WorkflowContext,
        plan_record: PlanRecord,
        plan_agent: dict[str, Any],
        prior_stages: dict[str, WorkflowStage],
        *,
        review_round: int | None,
        extra_artifacts: Sequence[ContextArtifact] = (),
    ) -> WorkflowStage:
        definition = self._definition(plan_agent)
        effective_tools = tuple(plan_agent["tools"] if "tools" in plan_agent else definition.tools)
        try:
            validate_role_tools(definition, effective_tools)
        except RolePolicyError as exc:
            return self._failed_stage(plan_agent, plan_record, exc.code, exc.message)

        narrowed = AgentDefinition(
            agent_id=definition.agent_id,
            description=definition.description,
            instructions=definition.instructions,
            tools=effective_tools,
            model=definition.model,
            source_path=definition.source_path,
            schema_version=definition.schema_version,
        )
        try:
            artifacts = self._artifacts(
                context,
                plan_record,
                plan_agent,
                prior_stages,
                review_round=review_round,
                extra_artifacts=extra_artifacts,
            )
        except WorkflowError as exc:
            return self._failed_stage(plan_agent, plan_record, exc.code, exc.message)

        retry = plan_agent.get("retry_policy") or DEFAULT_RETRY_POLICY
        request = AgentRunRequest(
            agent=narrowed,
            context=ToolContext(
                execution_id=context.execution_id,
                owner_key=context.owner_key,
                workspace_path=context.workspace_path,
                agent_id=narrowed.agent_id,
                cancellation=context.cancellation,
            ),
            artifacts=artifacts,
            max_attempts=int(retry["max_attempts"]),
            retry_delays=tuple(int(value) for value in retry["delays_seconds"]),
        )
        try:
            result = await self._runtime.run(request)
        except AgentRuntimeError as exc:
            if exc.code in {"cancelled", "tool_cancelled"}:
                raise WorkflowCancelled() from exc
            return self._failed_stage(plan_agent, plan_record, exc.code, exc.message)

        envelope = result.envelope
        summary = self._redactor.redact_text(envelope.summary)
        report = self._redactor.redact_text(envelope.report_markdown)
        errors = tuple(self._redactor.redact_text(str(item)) for item in envelope.errors)
        structured = dict(self._redactor.redact(dict(envelope.structured_result)))
        agent_role = definition.agent_id.casefold()
        verification_reported_failure = (
            agent_role == TESTER_AGENT_ID.casefold() and structured.get("tests_passed") is False
        ) or (agent_role == E2E_TESTER_AGENT_ID.casefold() and structured.get("passed") is False)
        if envelope.status == "failed" and not verification_reported_failure:
            return WorkflowStage(
                agent_id=definition.agent_id,
                order=int(plan_agent["order"]),
                run_id=result.record.run_id,
                status="failed",
                summary=summary,
                report_markdown=report,
                structured_result=structured,
                errors=errors,
                requested_plan_revision=envelope.requested_plan_revision,
                review_round=review_round,
                plan_revision=plan_record.revision,
            )

        try:
            validate_declared_outputs(
                plan_agent,
                structured_result=structured,
                report_markdown=report,
            )
            escalation = parse_escalation(
                status=envelope.status,
                requested_plan_revision=envelope.requested_plan_revision,
                structured_result=structured,
                errors=errors,
                fallback_reason=summary,
            )
            review_verdict: str | None = None
            tests_passed: bool | None = None
            if escalation is None:
                if definition.agent_id.casefold() == REVIEWER_AGENT_ID.casefold():
                    review_verdict = parse_review_outcome(structured).verdict
                elif definition.agent_id.casefold() == TESTER_AGENT_ID.casefold():
                    tests_passed = parse_tester_outcome(structured).tests_passed
                elif definition.agent_id.casefold() == E2E_TESTER_AGENT_ID.casefold():
                    tests_passed = parse_e2e_outcome(structured)
        except AgentContractError as exc:
            return WorkflowStage(
                agent_id=definition.agent_id,
                order=int(plan_agent["order"]),
                run_id=result.record.run_id,
                status="failed",
                summary=self._redactor.redact_text(exc.message),
                report_markdown=report,
                structured_result=structured,
                errors=(exc.code,),
                requested_plan_revision=envelope.requested_plan_revision,
                review_round=review_round,
                plan_revision=plan_record.revision,
            )

        return WorkflowStage(
            agent_id=definition.agent_id,
            order=int(plan_agent["order"]),
            run_id=result.record.run_id,
            status=("completed" if verification_reported_failure else envelope.status),
            summary=summary,
            report_markdown=report,
            structured_result=structured,
            errors=errors,
            requested_plan_revision=envelope.requested_plan_revision,
            review_verdict=review_verdict,
            tests_passed=tests_passed,
            review_round=review_round,
            plan_revision=plan_record.revision,
        )

    # ---- context --------------------------------------------------------

    def _artifacts(
        self,
        context: WorkflowContext,
        plan_record: PlanRecord,
        plan_agent: dict[str, Any],
        prior_stages: dict[str, WorkflowStage],
        *,
        review_round: int | None,
        extra_artifacts: Sequence[ContextArtifact],
    ) -> list[ContextArtifact]:
        artifacts = [
            ContextArtifact(
                "task",
                json.dumps(self._task(plan_record), ensure_ascii=False, sort_keys=True),
                "runtime",
            ),
            ContextArtifact(
                "plan_step",
                json.dumps(
                    self._plan_step(plan_record, plan_agent),
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                "plan",
            ),
            ContextArtifact("repository_profile", self._profile(context), "runtime"),
            ContextArtifact(
                "execution_context",
                json.dumps(self._execution_context(context), ensure_ascii=False, sort_keys=True),
                "runtime",
            ),
        ]
        role_id = str(plan_agent.get("agent_id") or "").casefold()
        if role_id in {
            DEVELOPER_AGENT_ID.casefold(),
            TESTER_AGENT_ID.casefold(),
            E2E_TESTER_AGENT_ID.casefold(),
            REVIEWER_AGENT_ID.casefold(),
        }:
            artifacts.append(
                ContextArtifact(
                    "workspace_inventory",
                    self._workspace_inventory(context),
                    "runtime",
                )
            )
        if review_round is not None:
            artifacts.append(
                ContextArtifact(
                    "review_round",
                    f"Review round {review_round} of {self._max_review_attempts}.",
                    "runtime",
                )
            )
        seen = {artifact.name for artifact in artifacts}
        for item in plan_agent.get("inputs") or []:
            artifact = self._resolve_input(plan_record, plan_agent, item, prior_stages)
            if artifact is not None and artifact.name not in seen:
                artifacts.append(artifact)
                seen.add(artifact.name)
        for artifact in extra_artifacts:
            if artifact.name not in seen:
                artifacts.append(artifact)
                seen.add(artifact.name)
        return artifacts

    def _resolve_input(
        self,
        plan_record: PlanRecord,
        plan_agent: dict[str, Any],
        item: dict[str, Any],
        prior_stages: dict[str, WorkflowStage],
    ) -> ContextArtifact | None:
        name = str(item.get("name") or "")
        source = str(item.get("source") or "")
        if source == "runtime:code_factory_profile" or source == "runtime:jira_issue":
            return None
        if source == "runtime:execution_context":
            return None
        if source == "runtime:repository":
            return ContextArtifact(
                name or "repository",
                json.dumps(
                    {
                        "repository": plan_record.plan["task"]["repository"],
                        "task_branch": plan_record.plan["task"]["task_branch"],
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                "runtime",
            )
        if not source.startswith("agent:"):
            raise WorkflowError(
                f"Input source {source!r} is not supported.",
                code="invalid_input_source",
            )
        producer_id, _, output_name = source.removeprefix("agent:").partition(":")
        if not producer_id or not output_name:
            raise WorkflowError(
                f"Input source {source!r} is malformed.",
                code="invalid_input_source",
            )
        producer_stage = prior_stages.get(producer_id.casefold())
        producer_plan = self._plan_agent(plan_record, producer_id)
        if producer_stage is None or producer_plan is None:
            raise WorkflowError(
                f"Input producer {producer_id!r} has not run in this plan revision.",
                code="missing_input_artifact",
            )
        output = next(
            (
                candidate
                for candidate in producer_plan.get("outputs") or []
                if candidate.get("name") == output_name
            ),
            None,
        )
        if output is None:
            raise WorkflowError(
                f"Producer {producer_id!r} has no output {output_name!r}.",
                code="missing_input_artifact",
            )
        artifact_name = name or f"{producer_id}:{output_name}"
        if output.get("kind") == "json":
            payload = producer_stage.structured_result
            if isinstance(payload.get(output_name), dict):
                payload = payload[output_name]
            return ContextArtifact(
                artifact_name,
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
                "json",
            )
        return ContextArtifact(artifact_name, producer_stage.report_markdown, "markdown")

    def _review_artifacts(
        self,
        findings: Sequence[dict[str, Any]],
        current: dict[str, WorkflowStage],
        *,
        include_developer: bool,
        include_tester: bool,
        include_e2e: bool,
    ) -> list[ContextArtifact]:
        artifacts = [
            ContextArtifact(
                "review_findings",
                json.dumps(list(findings), ensure_ascii=False, sort_keys=True),
                "review",
            )
        ]
        developer = current.get(DEVELOPER_AGENT_ID.casefold())
        if include_developer and developer is not None:
            artifacts.append(
                ContextArtifact("latest_implementation", developer.report_markdown, "report")
            )
        tester = current.get(TESTER_AGENT_ID.casefold())
        if include_tester and tester is not None:
            artifacts.append(
                ContextArtifact("latest_test_report", tester.report_markdown, "report")
            )
        e2e = current.get(E2E_TESTER_AGENT_ID.casefold())
        if include_e2e and e2e is not None:
            artifacts.append(ContextArtifact("latest_e2e_report", e2e.report_markdown, "report"))
        return artifacts

    @staticmethod
    def _workspace_inventory(context: WorkflowContext) -> str:
        """Return a truthful, compact inventory of the Workspace tree.

        Small directories are listed file by file; very large asset directories
        are summarized so the artifact stays small. Secret-bearing files and
        ignored directories are excluded.
        """
        workspace = context.workspace_path
        top_level_files: list[str] = []
        grouped: dict[str, list[str]] = {}
        total = 0
        try:
            for path in sorted(workspace.rglob("*")):
                try:
                    relative = path.relative_to(workspace)
                except ValueError:
                    continue
                if any(part in IGNORED_DIRECTORIES for part in relative.parts):
                    continue
                if path.is_symlink() or not path.is_file():
                    continue
                if is_secret_file(path.name):
                    continue
                total += 1
                posix = relative.as_posix()
                if len(relative.parts) == 1:
                    top_level_files.append(posix)
                else:
                    grouped.setdefault(relative.parts[0], []).append(posix)
        except OSError:
            return json.dumps(
                {"file_count": total, "files": [], "note": "Workspace inventory unavailable."},
                ensure_ascii=False,
                sort_keys=True,
            )
        files = list(top_level_files)
        summarized: list[str] = []
        for directory in sorted(grouped):
            entries = grouped[directory]
            if len(entries) > 50:
                summarized.append(f"{directory}/ ({len(entries)} files; use list_files to inspect)")
            else:
                files.extend(entries)
        return json.dumps(
            {
                "file_count": total,
                "files": sorted(files),
                "summarized_directories": summarized,
                "note": "Runtime-computed Workspace tree state.",
            },
            ensure_ascii=False,
            sort_keys=True,
        )

    def _profile(self, context: WorkflowContext) -> str:
        path = context.workspace_path / PROFILE_FILENAME
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise WorkflowError(
                "The repository profile is missing; INIT must complete first.",
                code="profile_missing",
            ) from exc

    @staticmethod
    def _task(plan_record: PlanRecord) -> dict[str, Any]:
        return dict(plan_record.plan["task"])

    @staticmethod
    def _plan_step(plan_record: PlanRecord, plan_agent: dict[str, Any]) -> dict[str, Any]:
        step = dict(plan_agent)
        step["stop_conditions"] = list(plan_record.plan.get("stop_conditions") or [])
        notes = plan_record.plan.get("notes")
        if notes:
            step["plan_notes"] = notes
        return step

    @staticmethod
    def _execution_context(context: WorkflowContext) -> dict[str, Any]:
        return {
            "execution_id": context.execution_id,
            "jira_issue_key": context.jira_issue_key,
            "jira_issue_summary": context.jira_issue_summary,
            "repository": context.repository_full_name,
            "task_branch": context.task_branch,
            "default_branch": context.default_branch,
            "base_commit_sha": context.base_commit_sha,
        }

    # ---- plan, roles, revision, gates ----------------------------------

    @staticmethod
    def _planned_agents(plan_record: PlanRecord) -> list[dict[str, Any]]:
        agents = plan_record.plan.get("agents")
        if not isinstance(agents, list) or not agents:
            raise WorkflowError("The Execution Plan has no agents.", code="plan_empty")
        return sorted(agents, key=lambda agent: int(agent["order"]))

    def _preflight(self, planned: Sequence[dict[str, Any]]) -> None:
        for plan_agent in planned:
            definition = self._definition(plan_agent)
            effective_tools = tuple(
                plan_agent["tools"] if "tools" in plan_agent else definition.tools
            )
            try:
                validate_role_tools(definition, effective_tools)
            except RolePolicyError as exc:
                raise WorkflowError(exc.message, code=exc.code) from exc

    def _definition(self, plan_agent: dict[str, Any]) -> AgentDefinition:
        agent_id = str(plan_agent.get("agent_id") or "")
        definition = self._registry.get(agent_id)
        if definition is None:
            raise WorkflowError(
                f"Agent {agent_id!r} is not registered.", code="agent_not_registered"
            )
        return definition

    @staticmethod
    def _plan_agent(plan_record: PlanRecord, agent_id: str) -> dict[str, Any] | None:
        for plan_agent in plan_record.plan.get("agents") or []:
            if str(plan_agent.get("agent_id", "")).casefold() == agent_id.casefold():
                return plan_agent
        return None

    async def _apply_revision(
        self,
        state: _RunState,
        requester_agent_id: str,
        escalation: Escalation,
        request_revision: RevisionHandler | None,
        revisions: int,
    ) -> tuple[PlanRecord, int]:
        if request_revision is None:
            raise WorkflowError(
                "The agent requested a plan revision but no Planner is available.",
                code="plan_revision_unavailable",
            )
        if revisions >= self._max_plan_revisions:
            message = "The agent requested more plan revisions than the Runtime allows."
            # The escalation reason is already bounded by parse_escalation
            # (MAX_REASON_CHARS); keep it whole so the failure explanation and
            # Jira comment carry the agent's actual request.
            reason = escalation.reason.strip()
            if reason:
                message = f"{message} Last request: {reason}"
            raise WorkflowError(message, code="plan_revision_limit")
        previous = state.plan_record
        try:
            revised = await request_revision(requester_agent_id, escalation.reason)
        except Exception as exc:
            raise WorkflowError(
                "The Planner could not revise the plan.",
                code="plan_revision_failed",
            ) from exc
        if revised.plan.get("task") != previous.plan.get("task"):
            raise WorkflowError(
                "A revised plan may not change the task identity or requirements.",
                code="plan_task_changed",
            )
        if revised.plan == previous.plan:
            raise WorkflowError(
                "The Planner did not change the plan; the escalation remains unresolved.",
                code="plan_revision_unresolved",
            )
        state.plan_record = revised
        state.blocking_findings = []
        return revised, revisions + 1

    def _evaluate_gates(
        self,
        plan_record: PlanRecord,
        current: dict[str, WorkflowStage],
    ) -> None:
        failed = self._failed_gates(plan_record, current)
        if not failed:
            return
        gate_ids = [str(gate.get("id") or "quality_gate") for _, gate in failed]
        raise WorkflowError(
            "Blocking quality gates did not pass: " + ", ".join(gate_ids) + ".",
            code="quality_gate_failed",
            details={"failed_gates": gate_ids},
        )

    def _failed_gates(
        self,
        plan_record: PlanRecord,
        current: dict[str, WorkflowStage],
    ) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        planned = plan_record.plan.get("agents") or []
        blocking = [
            (plan_agent, gate)
            for plan_agent in planned
            for gate in plan_agent.get("quality_gates") or []
            if gate.get("blocking")
        ]
        if not blocking:
            raise WorkflowError(
                "The plan has no blocking quality gate.", code="quality_gate_missing"
            )

        reviewer = current.get(REVIEWER_AGENT_ID.casefold())
        tester = current.get(TESTER_AGENT_ID.casefold())
        e2e = current.get(E2E_TESTER_AGENT_ID.casefold())
        analyst = current.get(ANALYST_AGENT_ID.casefold())
        codebase_analyst = current.get(CODEBASE_ANALYST_AGENT_ID.casefold())
        all_completed = all(
            current.get(str(agent["agent_id"]).casefold()) is not None
            and current[str(agent["agent_id"]).casefold()].status == "completed"
            for agent in planned
        )

        failed: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for plan_agent, gate in blocking:
            category = self._gate_category(gate)
            if category == "e2e":
                satisfied = e2e is not None and e2e.tests_passed is True
            elif category == "test":
                test_result = tester if tester is not None else e2e
                satisfied = test_result is not None and test_result.tests_passed is True
            elif category == "review":
                satisfied = reviewer is not None and reviewer.review_verdict == "approved"
            elif category == "spec":
                satisfied = (
                    (analyst is not None and analyst.status == "completed")
                    or (codebase_analyst is not None and codebase_analyst.status == "completed")
                    or (reviewer is not None and reviewer.review_verdict == "approved")
                )
            else:
                satisfied = (
                    all_completed
                    and (reviewer is None or reviewer.review_verdict == "approved")
                    and (tester is None or tester.tests_passed is True)
                )
            if not satisfied:
                failed.append((plan_agent, gate))
        return failed

    def _repair_findings(
        self,
        plan_record: PlanRecord,
        current: dict[str, WorkflowStage],
        reviewer: WorkflowStage | None,
    ) -> list[dict[str, Any]] | None:
        """Return findings requiring a Developer fix, or None to finish.

        A Reviewer ``changes_required`` verdict takes precedence. When the
        Reviewer approved (or no Reviewer is planned), a failed mandatory test
        gate is routed to the Developer so the implementation is repaired
        instead of failing immediately.
        """
        if reviewer is not None:
            outcome = parse_review_outcome(reviewer.structured_result)
            if outcome.verdict != "approved":
                return list(outcome.blocking_findings)
        return self._test_failure_findings(plan_record, current)

    def _test_failure_findings(
        self,
        plan_record: PlanRecord,
        current: dict[str, WorkflowStage],
    ) -> list[dict[str, Any]] | None:
        """Return blocking test findings when mandatory tests are the only failure.

        A completed Tester/E2E Tester that reports ``tests_passed: false`` is
        always routed to the Developer through the Review-Fix cycle, regardless
        of how the plan named or categorized its quality gates.
        """
        _ = plan_record
        tester = current.get(TESTER_AGENT_ID.casefold())
        if tester is not None and tester.status == "completed" and tester.tests_passed is False:
            try:
                defects = list(parse_tester_outcome(tester.structured_result).defects)
            except AgentContractError:
                defects = []
            return defects or [self._test_finding(tester)]
        e2e = current.get(E2E_TESTER_AGENT_ID.casefold())
        if e2e is not None and e2e.status == "completed" and e2e.tests_passed is False:
            return [self._test_finding(e2e)]
        return None

    @staticmethod
    def _gate_category(gate: dict[str, Any]) -> str:
        text = f"{gate.get('id') or 'quality_gate'} {gate.get('description', '')}".casefold()
        if "e2e" in text or "end-to-end" in text or "end to end" in text:
            return "e2e"
        if "test" in text:
            return "test"
        if "review" in text or "quality" in text:
            return "review"
        if "spec" in text or "requirement" in text or "analysis" in text:
            return "spec"
        return "other"

    @staticmethod
    def _test_finding(stage: WorkflowStage) -> dict[str, Any]:
        return safe_finding(
            {
                "severity": "high",
                "location": stage.agent_id,
                "issue": stage.summary or "The mandatory tests did not pass.",
                "correction": "Fix the implementation and rerun the mandatory tests.",
            }
        )

    @staticmethod
    def _exhaustion_message(state: _RunState, reviewer: WorkflowStage | None) -> str:
        if reviewer is not None:
            try:
                rejected = parse_review_outcome(reviewer.structured_result).verdict != "approved"
            except AgentContractError:
                rejected = False
            if rejected:
                return (
                    "The Reviewer rejected the implementation after "
                    f"{state.review_rounds} attempts."
                )
        return f"The mandatory tests did not pass after {state.review_rounds} attempts."

    # ---- helpers --------------------------------------------------------

    def _escalation_for(self, stage: WorkflowStage) -> Escalation | None:
        return parse_escalation(
            status=stage.status,
            requested_plan_revision=stage.requested_plan_revision,
            structured_result=stage.structured_result,
            errors=stage.errors,
            fallback_reason=stage.summary,
        )

    @staticmethod
    def _raise_for_failed_stage(stage: WorkflowStage) -> None:
        if stage.status != "failed":
            return
        code = stage.errors[0] if stage.errors else "agent_failed"
        raise WorkflowError(
            stage.summary or "An agent did not complete successfully.",
            code=code,
        )

    def _failed_stage(
        self,
        plan_agent: dict[str, Any],
        plan_record: PlanRecord,
        code: str,
        message: str,
    ) -> WorkflowStage:
        return WorkflowStage(
            agent_id=str(plan_agent["agent_id"]),
            order=int(plan_agent["order"]),
            run_id=None,
            status="failed",
            summary=self._redactor.redact_text(
                message[:2000] or "The agent did not complete successfully."
            ),
            report_markdown="",
            structured_result={},
            errors=(code,),
            requested_plan_revision=False,
            review_round=None,
            plan_revision=plan_record.revision,
        )

    def _redact_findings(self, findings: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        redacted = self._redactor.redact(safe_findings(findings))
        if not isinstance(redacted, list):
            return []
        return [item for item in redacted if isinstance(item, dict)]

    @staticmethod
    def _check_cancel(context: WorkflowContext) -> None:
        if context.cancellation is not None and context.cancellation.is_cancelled:
            raise WorkflowCancelled()

    def _record(
        self,
        *,
        workflow_id: str,
        context: WorkflowContext,
        state: _RunState,
        status: str,
        started_at: datetime,
        finished_at: datetime | None,
        error: dict[str, Any] | None,
        active_stage: WorkflowStage | None = None,
    ) -> WorkflowRecord:
        stages = [stage.to_record() for stage in state.stages]
        if active_stage is not None:
            stages.append(active_stage.to_record())
        return WorkflowRecord(
            workflow_id=workflow_id,
            execution_id=context.execution_id,
            owner_key=context.owner_key,
            plan_id=state.plan_record.plan_id,
            plan_revision=state.plan_record.revision,
            status=status,
            started_at=started_at,
            finished_at=finished_at,
            review_rounds=state.review_rounds,
            stages=stages,
            blocking_findings=[dict(item) for item in state.blocking_findings],
            error=error,
        )

    @staticmethod
    def _active_stage(
        plan_agent: dict[str, Any],
        plan_record: PlanRecord,
        review_round: int | None,
    ) -> WorkflowStage:
        return WorkflowStage(
            agent_id=str(plan_agent["agent_id"]),
            order=int(plan_agent["order"]),
            run_id=None,
            status="running",
            summary="",
            report_markdown="",
            structured_result={},
            review_round=review_round,
            plan_revision=plan_record.revision,
        )

    def _persist_progress(self, context: WorkflowContext, state: _RunState) -> None:
        if not state.workflow_id or state.started_at is None:
            return
        record = self._record(
            workflow_id=state.workflow_id,
            context=context,
            state=state,
            status="running",
            started_at=state.started_at,
            finished_at=None,
            error=None,
            active_stage=state.active_stage,
        )
        try:
            self._store.save(record)
        except WorkflowStoreError:
            logger.warning(
                "workflow_progress_persist_failed",
                extra={"context": {"execution_id": context.execution_id}},
            )


__all__ = [
    "AgentWorkflowService",
    "MAX_PLAN_REVISIONS",
    "MAX_REVIEW_ATTEMPTS",
    "RevisionHandler",
    "WorkflowCancelled",
    "WorkflowContext",
    "WorkflowError",
    "WorkflowResult",
    "WorkflowStage",
]
