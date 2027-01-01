"""Planner: generate, validate, persist, and revise the Execution Plan.

The Planner is a registered agent definition but is invoked through a dedicated
service rather than AgentRuntime: its output is the versioned Execution Plan,
not the generic agent envelope, and validation errors must be fed back for the
bounded 5-attempt planning loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ..agents.definition import AgentDefinition
from ..agents.registry import AgentRegistry
from ..agents.roles import is_supported_role
from ..execution.cancellation import (
    CancellationController,
    WaitCancelled,
    await_cancellable,
)
from ..execution.models import utc_now
from ..integrations.llm.base import (
    LlmAuthenticationError,
    LlmError,
    LlmNotConfigured,
    LlmProvider,
    LlmResponse,
)
from ..project_profile.profile import PROFILE_FILENAME
from ..tools.redaction import SecretRedactor
from .schema import (
    EXECUTION_PLAN_SCHEMA_VERSION,
    MAX_ISSUES,
    PLANNER_AGENT_ID,
    PlanParseError,
    PlanValidationError,
    PlanValidationIssue,
    parse_plan_json,
    plan_schema_text,
    validate_plan,
)
from .store import PlanRecord, PlanStore, PlanStoreError

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
RETRY_DELAYS_SECONDS = (2, 4, 8, 16)
MAX_FEEDBACK_PLAN_CHARS = 30_000
MAX_ERRORS_IN_FEEDBACK = 25
DEFAULT_CONTEXT_MAX_CHARS = 120_000

PLANNER_CONTRACT = """Runtime planning contract:
- You are producing an Execution Plan, not an agent report.
- Return exactly one JSON object and nothing else. Fenced JSON is accepted.
- Do not request or call tools. The plan is your only output.
- Use only agents listed in AVAILABLE AGENTS and only tools listed for each.
- Do not add yourself or any agent that is not in the catalog.
- Copy the TASK block exactly; never change the issue, repository, or branch.
- Agents must be listed in ascending order. Dependencies must be planned agents
  with a lower order and must not form a cycle.
- Handoffs may target any other planned agent; an agent cannot hand off to itself.
- Input sources use exactly runtime:<artifact> or agent:<AGENT_ID>:<output_name>.
  Valid runtime artifacts are code_factory_profile, jira_issue, repository, and
  execution_context. Example: {"name": "spec", "source":
  "agent:ANALYST_AGENT:technical_specification"}.
- Every agent declares at least one output. JSON outputs declare a Draft
  2020-12 schema; Markdown outputs do not.
- The MVP engineering roles (ANALYST_AGENT, CODEBASE_ANALYST_AGENT,
  DEVELOPER_AGENT, TESTER_AGENT, E2E_TESTER_AGENT, REVIEWER_AGENT) have fixed
  Runtime result contracts. Declare their outputs with kind "markdown" (a
  non-empty report); do not invent JSON output schemas for these roles.
- When both are planned, Analyst and Codebase Analyst precede Developer,
  Developer precedes Tester/E2E Tester/Reviewer, and Tester precedes Reviewer.
  If Reviewer and Developer are both planned, the Reviewer must allow a handoff
  to the Developer for the Review-Fix cycle.
- The plan declares at least one blocking quality gate and at least one
  task-specific stop condition.
- Retry policies use max_attempts 1-5. For max_attempts N, delays_seconds has
  exactly N-1 entries and is the prefix of [2, 4, 8, 16]: N=1 -> [],
  N=2 -> [2], N=3 -> [2, 4], N=4 -> [2, 4, 8], N=5 -> [2, 4, 8, 16].
- Use max_attempts 5 with delays_seconds [2, 4, 8, 16] for every agent.
"""

PLANNER_OUTPUT_RULES = """Output rules:
1. Return the complete plan; do not return a patch.
2. Include schema_version, task, agents, and stop_conditions. notes is optional.
3. No extra properties beyond the JSON Schema.
4. If the available agents cannot fully satisfy the task, select the minimum
   viable planned agents and explain the gap in notes. Do not invent agents.
"""


@dataclass(frozen=True)
class PlannerContext:
    """The explicit, minimal context the Planner may use."""

    execution_id: str
    owner_key: str
    jira_issue_key: str
    jira_issue_summary: str | None
    repository_full_name: str
    task_branch: str
    workspace_path: Path
    cancellation: CancellationController | None = None

    @property
    def task(self) -> dict[str, Any]:
        return {
            "jira_issue_key": self.jira_issue_key,
            "jira_issue_summary": self.jira_issue_summary,
            "repository": self.repository_full_name,
            "task_branch": self.task_branch,
        }


class PlanningError(Exception):
    """A safe, structured planning failure."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        issues: list[PlanValidationIssue] | None = None,
        attempts: int = 0,
        cancelled: bool = False,
        model: str | None = None,
        usage: dict[str, int] | None = None,
    ) -> None:
        self.message = message
        self.code = code
        self.issues = list(issues or [])
        self.attempts = attempts
        self.cancelled = cancelled
        self.model = model
        self.usage = dict(usage or {})
        super().__init__(message)

    def issue_dicts(self) -> list[dict[str, str]]:
        return [issue.to_dict() for issue in self.issues[:MAX_ISSUES]]


class PlannerService:
    """Generate, validate, persist, and revise the current Execution Plan."""

    def __init__(
        self,
        *,
        provider: LlmProvider,
        registry: AgentRegistry,
        store: PlanStore,
        max_context_chars: int = DEFAULT_CONTEXT_MAX_CHARS,
        redactor: SecretRedactor | None = None,
        now: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_attempts: int = MAX_ATTEMPTS,
        retry_delays: tuple[int, ...] = RETRY_DELAYS_SECONDS,
        plan_id_factory: Callable[[], str] | None = None,
    ) -> None:
        if max_context_chars <= 0:
            raise ValueError("max_context_chars must be positive.")
        if not 1 <= max_attempts <= MAX_ATTEMPTS:
            raise ValueError("max_attempts must be between 1 and 5.")
        if len(retry_delays) < max_attempts - 1:
            raise ValueError("retry_delays does not cover max_attempts.")
        self._provider = provider
        self._registry = registry
        self._store = store
        self._max_context_chars = max_context_chars
        self._redactor = redactor or SecretRedactor()
        self._now = now
        self._sleep = sleep
        self._max_attempts = max_attempts
        self._retry_delays = tuple(retry_delays)
        self._new_plan_id = plan_id_factory or (lambda: str(uuid.uuid4()))

    def get(self, *, user_key: str, execution_id: str) -> PlanRecord | None:
        return self._store.get(user_key=user_key, execution_id=execution_id)

    async def create_plan(self, context: PlannerContext) -> PlanRecord:
        """Generate and persist an initial validated plan."""
        planner = self._planner_definition()
        catalog = self._catalog(planner)
        profile = self._profile(context)
        base_messages = self._build_messages(
            context,
            planner=planner,
            catalog=catalog,
            profile=profile,
            revision=None,
        )
        return await self._run_attempts(
            context,
            base_messages,
            plan_id=self._new_plan_id(),
            revision=1,
            change_note="Initial plan.",
            created_at=self._now(),
        )

    async def request_revision(
        self,
        context: PlannerContext,
        *,
        current: PlanRecord,
        requester_agent_id: str,
        reason: str,
    ) -> PlanRecord:
        """Let the Planner revise the current plan at an agent's request."""
        if not reason.strip():
            raise PlanningError(
                "A plan revision request requires a reason.",
                code="invalid_revision_request",
            )
        planned = {
            str(agent.get("agent_id", "")).casefold()
            for agent in current.plan.get("agents", [])
            if isinstance(agent, dict)
        }
        if requester_agent_id.casefold() not in planned:
            raise PlanningError(
                "Only an agent in the current plan may request a revision.",
                code="revision_not_authorized",
            )

        planner = self._planner_definition()
        catalog = self._catalog(planner)
        profile = self._profile(context)
        base_messages = self._build_messages(
            context,
            planner=planner,
            catalog=catalog,
            profile=profile,
            revision=(current, requester_agent_id, reason.strip()),
        )
        change_note = self._redactor.redact_text(
            f"Revision requested by {requester_agent_id}: {reason.strip()}"
        )
        return await self._run_attempts(
            context,
            base_messages,
            plan_id=current.plan_id,
            revision=current.revision + 1,
            change_note=change_note[:500],
            created_at=current.created_at,
        )

    # ---- prompt construction --------------------------------------------

    def _planner_definition(self) -> AgentDefinition:
        planner = self._registry.get(PLANNER_AGENT_ID)
        if planner is None:
            raise PlanningError(
                "The Planner agent definition is not registered.",
                code="planner_not_registered",
            )
        return planner

    def _catalog(self, planner: AgentDefinition) -> list[dict[str, Any]]:
        catalog = [
            {
                "agent_id": agent.agent_id,
                "description": agent.description,
                "tools": list(agent.tools),
            }
            for agent in self._registry.list()
            if agent.agent_id.casefold() != planner.agent_id.casefold()
            and is_supported_role(agent.agent_id)
        ]
        if not catalog:
            raise PlanningError(
                "No executable agents are registered; engineering agent "
                "definitions are added in Phase 7.",
                code="no_plan_agents",
            )
        return catalog

    def _profile(self, context: PlannerContext) -> str:
        target = Path(context.workspace_path).resolve() / PROFILE_FILENAME
        try:
            return target.read_text(encoding="utf-8")
        except OSError as exc:
            raise PlanningError(
                "The repository profile is missing; INIT must complete first.",
                code="profile_missing",
            ) from exc

    def _build_messages(
        self,
        context: PlannerContext,
        *,
        planner: AgentDefinition,
        catalog: list[dict[str, Any]],
        profile: str,
        revision: tuple[PlanRecord, str, str] | None,
    ) -> list[dict[str, str]]:
        system = f"{planner.instructions.strip()}\n\n{PLANNER_CONTRACT}"
        user_parts = [
            "## TASK\n" + json.dumps(context.task, indent=2, ensure_ascii=False),
            "## REPOSITORY PROFILE\n" + profile,
            "## AVAILABLE AGENTS\n" + json.dumps(catalog, indent=2, ensure_ascii=False),
            "## EXECUTION PLAN JSON SCHEMA\n" + plan_schema_text(),
            "## OUTPUT RULES\n" + PLANNER_OUTPUT_RULES,
        ]
        if revision is not None:
            current, requester, reason = revision
            user_parts.append(
                "## REVISION REQUEST\n"
                f"Requester: {requester}\n"
                f"Reason: {reason}\n\n"
                "## CURRENT PLAN\n" + self._bounded_plan_text(current.plan)
            )
        system = self._redactor.redact_text(system)
        user = self._redactor.redact_text("\n\n".join(user_parts))
        if len(system) + len(user) > self._max_context_chars:
            raise PlanningError(
                "The Planner context exceeds the configured size limit.",
                code="planner_context_too_large",
            )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    # ---- bounded planning loop ------------------------------------------

    async def _run_attempts(
        self,
        context: PlannerContext,
        base_messages: list[dict[str, str]],
        *,
        plan_id: str,
        revision: int,
        change_note: str,
        created_at: datetime,
    ) -> PlanRecord:
        last_issues: list[PlanValidationIssue] = []
        last_plan: dict[str, Any] | None = None
        usage: dict[str, int] = {}
        model: str | None = None

        for attempt in range(1, self._max_attempts + 1):
            self._raise_if_cancelled(context, attempts=attempt - 1, model=model, usage=usage)
            messages = list(base_messages)
            if last_issues:
                messages.append(
                    {
                        "role": "user",
                        "content": self._feedback(last_issues, last_plan),
                    }
                )
            try:
                response = await await_cancellable(
                    self._provider.complete(messages),
                    context.cancellation,
                )
            except WaitCancelled as exc:
                raise PlanningError(
                    "The Execution was cancelled during planning.",
                    code="execution_cancelled",
                    attempts=attempt,
                    cancelled=True,
                    model=model,
                    usage=usage,
                ) from exc
            except (LlmNotConfigured, LlmAuthenticationError) as exc:
                raise PlanningError(
                    exc.message,
                    code=exc.code,
                    attempts=attempt,
                    model=model,
                    usage=usage,
                ) from exc
            except LlmError as exc:
                last_issues = [
                    PlanValidationIssue(
                        code=exc.code,
                        path="$",
                        message=exc.message,
                    )
                ]
                last_plan = None
            except Exception as exc:
                logger.exception(
                    "planner_call_failed",
                    extra={
                        "context": {
                            "execution_id": context.execution_id,
                            "attempt": attempt,
                        }
                    },
                )
                raise PlanningError(
                    "The Planner call failed unexpectedly.",
                    code="planner_error",
                    attempts=attempt,
                    model=model,
                    usage=usage,
                ) from exc
            else:
                model = response.model or model
                self._merge_usage(usage, response)
                self._raise_if_cancelled(context, attempts=attempt, model=model, usage=usage)
                if response.tool_calls:
                    last_issues = [
                        PlanValidationIssue(
                            "plan_tool_calls_not_allowed",
                            "$",
                            "The Planner must not request tools.",
                        )
                    ]
                    last_plan = None
                else:
                    try:
                        candidate = parse_plan_json(response.content)
                    except PlanParseError as exc:
                        last_issues = [PlanValidationIssue(exc.code, "$", exc.message)]
                        last_plan = None
                    else:
                        try:
                            normalized = validate_plan(
                                candidate,
                                expected_task=context.task,
                                registry=self._registry,
                            )
                        except PlanValidationError as exc:
                            last_issues = exc.issues
                            last_plan = candidate
                        else:
                            record = PlanRecord(
                                plan_id=plan_id,
                                execution_id=context.execution_id,
                                owner_key=context.owner_key,
                                revision=revision,
                                plan=normalized,
                                status="valid",
                                created_at=created_at,
                                updated_at=self._now(),
                                change_note=change_note,
                                attempts=attempt,
                                model=model,
                                usage=dict(usage),
                            )
                            try:
                                self._store.save(record)
                            except PlanStoreError as exc:
                                raise PlanningError(
                                    "The validated plan could not be persisted.",
                                    code="plan_store_error",
                                    attempts=attempt,
                                    model=model,
                                    usage=usage,
                                ) from exc
                            logger.info(
                                "planner_succeeded",
                                extra={
                                    "context": {
                                        "execution_id": context.execution_id,
                                        "revision": revision,
                                        "attempt": attempt,
                                        "model": model,
                                        "agents": (
                                            len(record.plan.get("agents", []))
                                            if isinstance(record.plan, dict)
                                            else 0
                                        ),
                                    }
                                },
                            )
                            return record

            if last_issues:
                logger.info(
                    "planner_attempt_rejected",
                    extra={
                        "context": {
                            "execution_id": context.execution_id,
                            "revision": revision,
                            "attempt": attempt,
                            "issue_codes": [issue.code for issue in last_issues[:10]],
                        }
                    },
                )
            if attempt < self._max_attempts:
                if self._is_cancelled(context):
                    self._raise_if_cancelled(context, attempts=attempt, model=model, usage=usage)
                await self._sleep(self._retry_delays[attempt - 1])

        raise PlanningError(
            "The Planner did not produce a valid Execution Plan after "
            f"{self._max_attempts} attempts. Retry with a new Execution.",
            code="plan_invalid",
            issues=last_issues,
            attempts=self._max_attempts,
            model=model,
            usage=usage,
        )

    # ---- helpers --------------------------------------------------------

    def _feedback(
        self,
        issues: list[PlanValidationIssue],
        previous_plan: dict[str, Any] | None,
    ) -> str:
        parts = [
            "The previous plan was rejected. Correct the errors and return the "
            "complete plan again.",
            "## VALIDATION ERRORS\n"
            + json.dumps(
                [issue.to_dict() for issue in issues[:MAX_ERRORS_IN_FEEDBACK]],
                indent=2,
                ensure_ascii=False,
            ),
        ]
        if previous_plan is not None:
            text = json.dumps(previous_plan, ensure_ascii=False)
            if len(text) <= MAX_FEEDBACK_PLAN_CHARS:
                parts.append("## PREVIOUS PLAN\n" + text)
            else:
                parts.append("The previous plan was too large to repeat; use the errors above.")
        return self._redactor.redact_text("\n\n".join(parts))

    def _bounded_plan_text(self, plan: dict[str, Any]) -> str:
        text = json.dumps(plan, indent=2, ensure_ascii=False)
        if len(text) <= MAX_FEEDBACK_PLAN_CHARS:
            return text
        return "The current plan is too large to repeat in full."

    @staticmethod
    def _is_cancelled(context: PlannerContext) -> bool:
        return bool(context.cancellation is not None and context.cancellation.is_cancelled)

    def _raise_if_cancelled(
        self,
        context: PlannerContext,
        *,
        attempts: int,
        model: str | None,
        usage: dict[str, int],
    ) -> None:
        if self._is_cancelled(context):
            raise PlanningError(
                "The Execution was cancelled during planning.",
                code="execution_cancelled",
                attempts=attempts,
                cancelled=True,
                model=model,
                usage=usage,
            )

    @staticmethod
    def _merge_usage(usage: dict[str, int], response: LlmResponse) -> None:
        for key, value in (response.usage or {}).items():
            if isinstance(value, int) and not isinstance(value, bool):
                usage[key] = usage.get(key, 0) + value


__all__ = [
    "EXECUTION_PLAN_SCHEMA_VERSION",
    "MAX_ATTEMPTS",
    "PLANNER_AGENT_ID",
    "PlanningError",
    "PlannerContext",
    "PlannerService",
]
