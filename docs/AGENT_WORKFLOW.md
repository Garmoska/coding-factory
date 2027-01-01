# Engineering Agent Workflow — Phase 7

Every Ticket Execution that reaches `plan_ready` is executed by the Runtime-owned
engineering workflow. The Planner authors the plan; the Runtime invokes each
approved role in order, controls every handoff, validates each result, and
decides whether the configured quality gates have passed.

## Role inventory

| Role ID | Definition | Retained methods | Tools |
|---|---|---|---|
| `ANALYST_AGENT` | `.claude/agents/analyst.md` | Problem/outcome framing, defect RCA, evidence vs assumptions, requirements, acceptance criteria, open questions | read tools + `inspect_configuration` |
| `CODEBASE_ANALYST_AGENT` | `.claude/agents/codebase-analyst.md` | Repository/subsystem map, behavior tracing, conventions, tests, uncertainty | read tools + `inspect_configuration` |
| `PLANNER_AGENT` | `.claude/agents/planner.md` | Phase 6 Planner; not an execution role | none |
| `DEVELOPER_AGENT` | `.claude/agents/developer.md` | Smallest coherent change, project conventions, TDD, local checks, complete-diff review | read tools + `inspect_configuration`, `request_configuration`, `write_file`, `delete_file`, `run_command` |
| `TESTER_AGENT` | `.claude/agents/tester.md` | Acceptance-derived tests, test levels, deterministic fixtures, regression scope, defect reporting | read tools + `inspect_configuration`, `request_configuration`, `write_test_file`, `delete_file`, `run_command` |
| `REVIEWER_AGENT` | `.claude/agents/reviewer.md` | Priority checklist, severity/location/impact/correction, approved or changes_required verdict | read tools + `inspect_configuration` only |
| `E2E_TESTER_AGENT` | `.claude/agents/e2e-tester.md` | Conditional complete-workflow scenarios, prerequisites, expected results, cleanup | read tools + `inspect_configuration`, `request_configuration`, `write_test_file`, `delete_file`, `run_command` |

## Configuration requests

Agents inspect configuration with `inspect_configuration`, which returns
parameter names, types, presence, and template paths but never secret values.
When required values are missing, Developer, Tester, or E2E Tester may call
`request_configuration`. The tool blocks while Runtime records a pending request
and the Execution phase becomes `awaiting_configuration`; an authorized user
submits values through the configuration API, and the Backend writes them into
the current Workspace. The tool then returns only the request ID, applied
parameter names, and classification metadata.

If no working configuration file or template exists, the tool fails the
Execution with `configuration_unavailable`; no configuration format is invented.
Secret files must be untracked, are excluded from Git, and are never returned to
an agent. See `CONFIGURATION_AND_SECRETS.md`.

The toolkit's Architect, Decomposition, Decomposition Reviewer, Data Engineer,
Frontend Engineer, DevOps, Documentation, Retrospective, and Delivery
Coordinator roles are outside the MVP. Their useful design, atomicity, and
verdict concepts are folded into the approved roles where relevant.

All roles are technology-neutral. They discover the repository's actual
language, framework, conventions, and commands from the Workspace and the
`CODE_FACTORY.md` profile.

## Role boundaries

- **Reviewer is read-only.** The definition and role policy allow only read
  tools; the Tool Registry would deny a write or command request even if the
  model produced one.
- **Tester may edit tests only.** The Tester and E2E Tester receive
  `write_test_file`, which accepts only conventional test directories or test
  filenames. They never receive `write_file`; production application code,
  configuration, documentation, and repository tooling are denied. They also
  receive `delete_file`, restricted to the same test-only paths, so temporary
  or scratch test files can be removed instead of left as placeholders.
- **Developer may remove files it created** with `delete_file` within the
  Workspace (`.git` and secret-bearing files are always denied).
- **Developer may edit task-relevant files** within the plan's effective tools.
- **Analyst and Codebase Analyst are read-only.**
- No role receives a System Operation. Git commit/push, Jira transitions,
  Workspace lifecycle, secrets, and privileged persistence remain Runtime-only.
- No role commits, pushes, creates pull requests, or changes Jira.
- No role changes the task, requirements, or Execution Plan. Only the Planner
  edits the plan, through the Runtime revision entry point.

## Execution order

1. The plan is validated and ordered by the Planner (`plan_ready`).
2. Runtime preflights every planned role against its tool policy.
3. Runtime invokes the planned agents sequentially in ascending plan order.
4. Each agent receives only the task, its plan step (including plan stop
   conditions), the repository profile, its declared inputs, and any explicit
   review-fix reports. Developer, Tester, E2E Tester, and Reviewer also receive
   a Runtime-computed `workspace_inventory` artifact listing the actual tree so
   reports are checked against reality. Full conversation history, tool
   transcripts, and private reasoning are never passed.
   Agent invocations are bounded by tool-round, total tool-call, and per-response
   tool-call limits (`CODE_FACTORY_AGENT_RUNTIME_MAX_TOOL_ROUNDS`,
   `CODE_FACTORY_AGENT_RUNTIME_MAX_TOOL_CALLS`,
   `CODE_FACTORY_AGENT_RUNTIME_MAX_TOOL_CALLS_PER_ROUND`). When half of the
   tool-call budget is spent without a single file write, the agent is nudged
   once to stop investigating, make the required edits, run the tests, and
   return the envelope. When a response fails
   envelope validation, the retry keeps the tool results already gathered and
   asks for the JSON envelope instead of re-investigating from scratch.
5. After the initial sequence, if a Reviewer is planned, the Review-Fix cycle
   runs. Otherwise Runtime evaluates the blocking quality gates directly.
6. A completed mandatory test that reports a failure is routed back to the
   Developer through the same bounded cycle instead of failing immediately.
7. Completion requires every blocking gate to pass. The Execution then becomes
   `Completed`; an unresolvable gate or agent failure makes it `Failed`;
   cancellation makes it `Cancelled`. Git and Jira publication remain Phase 9
   work.

## Review-Fix cycle

- The initial Reviewer verdict is review round 1.
- A `changes_required` verdict routes the blocking findings to the Developer for
  a fix, then to the Tester for the retest scope it chooses, then to the E2E
  Tester when the plan selected it, then back to the Reviewer for a recheck.
- A blocking **test** or **e2e** gate that fails because a completed Tester or
  E2E Tester reported failure is also routed to the Developer with the reported
  defects as blocking findings. This applies whether the Reviewer approved or no
  Reviewer is planned; the mandatory retest decides whether the gate now passes.
- The cycle accepts at most **five review/repair rounds total**. Exhaustion
  fails the Execution with `review_attempts_exhausted`; the remaining blocking
  findings are persisted and shown as diagnostics.
- Review rounds are counted across plan revisions; a revision cannot reset the
  five-attempt bound.
- If repair is required but no Developer is planned, the workflow fails with
  `review_fix_unavailable` (or the normal gate failure when no Reviewer is
  planned and the gate cannot be repaired).

## Quality gates

The plan must declare at least one blocking quality gate. Runtime evaluates each
blocking gate from the role outcomes:

| Gate wording | Satisfied when |
|---|---|
| `e2e`, `end-to-end`, `end to end` | The E2E Tester reports `passed: true`. |
| `test` | The Tester reports `tests_passed: true` (or the E2E Tester passes). |
| `review`, `quality` | The Reviewer verdict is `approved`. |
| `spec`, `requirement`, `analysis` | An Analyst or Codebase Analyst completed, or the Reviewer approved. |
| other | Every planned agent completed; the Reviewer approved if planned; the Tester passed if planned. |

A failed mandatory test/e2e gate first enters the bounded repair cycle above.
If it remains unsatisfied after the cycle (or the failure is not a repairable
test failure), the Execution fails with `quality_gate_failed` and the gate IDs
in the error details.

## Role result contracts

Every agent returns the generic schema-v1 envelope: `status`, `summary`,
`report_markdown`, `structured_result`, `errors`, and
`requested_plan_revision`. The Runtime interprets these role-specific
`structured_result` fields:

- **Reviewer:** `verdict` (`approved` or `changes_required`) and
  `blocking_findings` (required when changes are requested).
- **Tester:** boolean `tests_passed`, plus `retest_scope`, `commands`, and
  `defects`. A `tests_passed: true` claim is rejected unless at least one
  `commands` entry reports `passed: true`, so a passing claim always carries
  the command that produced it.
- **E2E Tester:** boolean `passed`, plus `scenarios`.
- **Developer:** `changes` and `checks`; optional `escalation`.

The plan may declare JSON outputs with Draft 2020-12 schemas. When a plan declares
one JSON output, the whole `structured_result` is validated against it. When it
declares several, each payload is nested under the output name. Markdown outputs
are satisfied by the non-empty report.

## Escalation and plan revision

An agent may return `status: needs_input` (with
`requested_plan_revision: true`) and an `escalation` object containing a type
and reason. Supported types are `requirement_change`, `architecture_change`,
`plan_revision`, `specialist_recommendation`, and `missing_information`.

Runtime routes the request to the Planner through the approved revision path.
The requesting agent cannot edit the plan or invoke another agent. The Planner
decides whether to add an Analyst or another role. A revised plan is accepted
only if it preserves the task block; otherwise it fails with
`plan_task_changed`. An unchanged plan fails with `plan_revision_unresolved`; the
Runtime allows at most two revisions.

A completed stage that merely sets `requested_plan_revision: true` without an
escalation payload is ignored rather than failing the Execution, and the agent
summary is used as the reason when one is genuinely needed. Completed Analyst and
Codebase Analyst reports are reused across plan revisions, so a re-dispatch of a
later role does not re-run the analysis from scratch. A role result that violates
its machine contract gets one bounded corrective re-dispatch with a
`contract_correction` artifact before the stage fails.

## Context minimization and persistence

- Context is assembled from explicit artifacts; there is no conversation
  history input.
- The Developer sees the Analyst's declared markdown output, not its structured
  result or reasoning. Review-fix reports are added only as explicit artifacts.
- Secret redaction is applied to assembled artifacts and to persisted records.
- Each agent invocation is persisted by the Agent Run Store at
  `storage/runtime/<owner_hash>/<execution_id>/<run_id>.json`: final report,
  structured result, status, attempts, usage, and errors only.
- The workflow-level record is persisted at
  `storage/workflows/<owner_hash>/<execution_id>.json`: role stages, run IDs,
  summaries, reports, verdicts, review rounds, blocking findings, and the final
  error. There is one current record per Execution. While the workflow runs, the
  record is updated with `status: "running"`, `finished_at: null`, completed
  stages, and the active stage (`status: "running"`) after each stage transition
  so the monitor can show live progress.
- Execution History receives `agent_workflow_started`,
  `agent_stage_completed`, `agent_workflow_completed`, and the final
  `status_changed` event (no prompts or private reasoning).

## Runtime entry points

- `AgentWorkflowService.run` — execute a validated plan with the role policies,
  review-fix loop, gates, escalation, cancellation, and persistence.
- `GET /api/executions/{id}/workflow` — owner-authorized current workflow record
  (reports, verdicts, findings, and errors). HTTP 404 (`workflow_not_found`) before the
  workflow runs.
- `ExecutionManager.launch_with_planning` — runs the workflow after
  `plan_ready` when a workflow service is wired, then terminalizes the Execution.

## Configuration

- `CODE_FACTORY_AGENT_WORKFLOW_MAX_REVIEW_ATTEMPTS` — default `5`, range 1–5.
- `CODE_FACTORY_AGENT_WORKFLOW_MAX_PLAN_REVISIONS` — default `2`, range 1–5.
- `CODE_FACTORY_AGENT_CONTEXT_MAX_CHARS` — existing context size bound.
- `CODE_FACTORY_TOOL_COMMAND_ALLOWLIST` — required for agents to run test/lint/
  build commands; empty disables `run_command`.

## Tests

- `tests/test_agent_roles.py` — definitions, retained methods, tool policies,
  plan role ordering, Reviewer handoff, unsupported roles.
- `tests/test_workflow_service.py` — successful sequence, Review-Fix success and
  five-attempt exhaustion, mandatory-test repair with and without a Reviewer,
  conditional E2E, context minimization/redaction, plan tool narrowing, schema
  validation, escalation/revision, cancellation, gate failures, per-plan retry
  policy, and role-boundary preflight.
- `tests/test_phase11_e2e_release.py` — consolidated ticket-to-publication
  scenario against a real local bare remote, HTTP launch/monitor flow, and
  cancellation preserving uncommitted changes.
- `tests/test_workflow_integration.py` — launch to `Completed`/`Failed`/
  `Cancelled`, Worker release, and History events.
- `tests/test_builtin_tools.py` — `write_test_file` allows test code and denies
  production files.
- `tests/test_execution_routes.py` — workflow result authorization and absence.
