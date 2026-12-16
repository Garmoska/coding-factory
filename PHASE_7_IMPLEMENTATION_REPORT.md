# Phase 7 Implementation Report — Core Engineering Agents

**Phase:** 7 — Core Engineering Agents
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `e1495c1`
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` §10–§15 and
`ai-specs/PHASE_7_ENGINEERING_AGENTS.md`

## 1. Objective and scope

Implement the approved MVP engineering roles as native Claude Code agent
definitions and add the Runtime-owned workflow that executes a validated
Execution Plan: sequential handoffs, role boundaries, Review–Fix, quality gates,
escalation-only plan revision, conditional E2E selection, context minimization,
and report persistence.

Out of scope for Phase 7: Git commit/push, Jira publication/transitions, Docs and
DevOps agents, UI, and live external verification. Those remain Phases 8–10.

## 2. Preflight evidence

### 2.1 Repository state

- The latest commit `e1495c1` is labelled "phase 7 completed" but its content is
  the Phase 6 Planner work. No Phase 7 implementation existed.
- Phase 6 stopped at `plan_ready` with only `PLANNER_AGENT` registered.
- Existing interfaces were reused: `AgentRegistry`, `AgentRuntime`,
  `ToolRegistry`, `ContextAssembler`, `AgentOutputEnvelope`, `PlannerService`,
  `PlanRecord`, and `ExecutionManager`.

### 2.2 Supplied toolkit inspection

The path named in the phase instruction (`c:\temp\demos\agents`) was empty. The
actual library was inspected at
`c:\temp\demos\universal-agent-toolkit\universal-agent-toolkit\`: all 17 agents,
4 skills, and 8 workflows, plus the manifest and README.

### 2.3 Retained-method mapping

| Toolkit source | Retained method | Code Factory destination |
|---|---|---|
| Analyst | Problem/outcome, evidence vs assumptions, RCA, requirements, acceptance criteria, open questions | `ANALYST_AGENT` |
| Codebase Analyst | Repository/subsystem map, behavior tracing, conventions, tests, uncertainty | `CODEBASE_ANALYST_AGENT` |
| Planner | Plan milestones and gates | Phase 6 `PLANNER_AGENT`; no duplicate |
| Software Engineer | Smallest coherent change, conventions, TDD, local checks, diff review | `DEVELOPER_AGENT` |
| Review Fixer | Classify findings, fix approved scope, map resolutions, re-verify | Developer path of the Review–Fix loop |
| Tester | Acceptance-derived tests, levels, fixtures, regression scope | `TESTER_AGENT` |
| Reviewer | Priority checklist, finding format, verdict | `REVIEWER_AGENT` |
| E2E Tester | Workflow scenarios, prerequisites, expected results, cleanup | `E2E_TESTER_AGENT` |
| Systematic Debugging / TDD / Verification skills | Procedures embedded in role instructions | Analyst, Developer, Tester, Reviewer |
| Architect, Decomposition, Decomposition Reviewer, Data/Frontend/DevOps, Documentation, Retrospective, Delivery Coordinator | Excluded as separate MVP roles; useful design/atomicity/verdict concepts retained | — |

Removed assumptions: CRTKU/Java 8/Struts/Oracle/JSP/JUnit, IDE-specific
workflows, self-commit/push/PR/Jira-transition behavior, and
runtime/provider-specific commands.

## 3. Architecture and design

### 3.1 Role definitions

Six definitions were added under `.claude/agents/`:

| File | Agent ID | Tools |
|---|---|---|
| `analyst.md` | `ANALYST_AGENT` | `list_files`, `read_file`, `search_text` |
| `codebase-analyst.md` | `CODEBASE_ANALYST_AGENT` | same read-only set |
| `developer.md` | `DEVELOPER_AGENT` | read set + `write_file`, `run_command` |
| `tester.md` | `TESTER_AGENT` | read set + `write_test_file`, `run_command` |
| `reviewer.md` | `REVIEWER_AGENT` | read-only set |
| `e2e-tester.md` | `E2E_TESTER_AGENT` | read set + `write_test_file`, `run_command` |

All use schema v1, `model: inherit`, explicit frontmatter tool allowlists, and
Markdown instructions with role-specific `structured_result` contracts. The
Planner instructions gained role-ordering and Review–Fix handoff guidance.

### 3.2 Role policies (`agents/roles.py`)

`ROLE_POLICIES` pins each MVP role's allowed tool set and capability flags.
`validate_role_definition` rejects a definition whose full allowlist exceeds its
policy; `validate_role_tools` additionally rejects effective plan tools outside
the definition or policy. Unknown roles fail with `unsupported_agent_role`.
The Planner catalog excludes unsupported roles, and plan validation rejects them.

### 3.3 Test-only write boundary

`write_test_file` was added to the coarse tool set. `is_test_path` normalizes
separators and `..`, accepts conventional test directories (`tests`, `spec`,
`__tests__`, `e2e`, etc.) or conventional test filenames (`test_*.py`,
`*_test.py`, `*.test.ts`, `*Tests.java`, `*_test.go`, `conftest.py`, etc.), and
rejects absolute/escaping/production paths. `WriteTestFileTool` resolves the
path through the existing Workspace guard before applying the heuristic, so
traversal cannot disguise production code as a test path.

### 3.4 Plan schema extension

`planner/schema.py` now rejects agents that are not approved MVP roles and
adds role invariants:

- Analyst/Codebase Analyst before Developer when both are planned;
- Developer before Tester/E2E Tester/Reviewer;
- Tester before Reviewer/E2E Tester;
- Reviewer must allow a handoff to Developer when both are planned.

This gives the Planner structured feedback during its existing bounded retry
loop instead of failing later in execution.

## 4. Runtime-owned workflow (`workflow/`)

### 4.1 Components

- `contracts.py` — Review verdicts, Tester outcomes, E2E outcomes, escalation
  parsing, safe finding normalization, and plan-declared output schema
  validation.
- `service.py` — `AgentWorkflowService`, `WorkflowContext`, `WorkflowStage`,
  `WorkflowResult`, role orchestration, Review–Fix, gates, revision, and
  cancellation.
- `store.py` — `WorkflowRecord`, `WorkflowStageRecord`, `WorkflowStore`, and
  `JsonWorkflowStore`.
- `__init__.py` — public exports.

### 4.2 Execution sequence

1. Preflight every planned role against its policy.
2. Invoke planned agents in ascending plan order with a run-specific
   `AgentDefinition` whose tools are the plan's effective tools.
3. Assemble explicit artifacts only: task, plan step (including plan stop
   conditions), `CODE_FACTORY.md`, execution context, declared inputs, and
   relevant Review–Fix reports. No conversation history or tool transcripts.
4. Validate the output envelope and any plan-declared JSON output schema.
5. Apply the plan's retry policy through `AgentRuntime` (default 5 attempts,
   2/4/8/16-second delays).
6. After the initial sequence, run the Review–Fix cycle if a Reviewer is
   planned; otherwise evaluate gates directly.
7. Persist the workflow record and return a `WorkflowResult`.

### 4.3 Review–Fix loop

- Initial Reviewer verdict = round 1.
- `changes_required` → Developer fix → Tester retest (Tester chooses scope) →
  E2E retest when planned → Reviewer recheck.
- Maximum five Reviewer verdicts across the whole workflow, including plan
  revisions. Exhaustion raises `review_attempts_exhausted` with the remaining
  blocking findings.
- A Reviewer rejection without a planned Developer raises
  `review_fix_unavailable`.

### 4.4 Quality gates

Blocking gates are evaluated from role outcomes:

| Wording | Requirement |
|---|---|
| `e2e`, `end-to-end`, `end to end` | E2E Tester passed |
| `test` | Tester passed (or E2E passed) |
| `review`, `quality` | Reviewer approved |
| `spec`, `requirement`, `analysis` | Analyst/Codebase Analyst completed or Reviewer approved |
| other | All planned agents completed; Reviewer approved if planned; Tester passed if planned |

Any unsatisfied gate fails with `quality_gate_failed` and gate IDs in details.

### 4.5 Escalation and plan revision

An agent may return `status: needs_input` or `requested_plan_revision: true` with
an `escalation` object (`requirement_change`, `architecture_change`,
`plan_revision`, `specialist_recommendation`, or `missing_information`) and a
reason. Runtime calls the Planner revision entry point; the agent cannot edit the
plan or invoke another agent. The revised plan must preserve the task block; an
unchanged plan fails as `plan_revision_unresolved`; at most two revisions are
allowed. A Developer requirement-change escalation therefore reaches the Analyst
only through a Planner-authored plan that includes the Analyst.

### 4.6 Context and persistence

- `ContextAssembler` receives only explicit `ContextArtifact` values.
- All envelope fields, findings, and stage records are redacted with the
  configured `SecretRedactor` before they enter the workflow result, diagnostics,
  History events, or workflow store.
- Agent Run Store: final report, structured result, status, attempts, usage,
  model, and errors; no prompts or tool transcripts.
- Workflow Store: one record per Execution with role stages, run IDs, summaries,
  reports, verdicts, review rounds, blocking findings, plan revision, and final
  error.
- Execution History: `agent_workflow_started`, `agent_stage_completed`,
  `agent_workflow_completed`, and final `status_changed`.

## 5. Execution and API integration

- `ExecutionManager` accepts an optional `AgentWorkflowService`. After
  `plan_ready` it sets phase `agent_workflow`, runs the workflow, records stage
  events, terminalizes the Execution (`Completed`/`Failed`/`Cancelled`), and
  releases the Worker.
- A workflow failure raises a safe `ExecutionServiceError` with the workflow
  code and up to ten blocking findings in details; the Execution record and
  diagnostics remain.
- `GET /api/executions/{id}/workflow` returns the owner-authorized workflow
  record; HTTP 404 (`workflow_not_found`) before a workflow runs or when the workflow is
  disabled.
- `create_app` injects the real workflow in production. A custom Planner test
  injection keeps the workflow disabled unless a workflow is explicitly
  supplied, preserving the Phase 6 `plan_ready` API contract.
- `ExecutionPhase` gained `agent_workflow` and `completed`.

## 6. Configuration

| Setting | Default | Range |
|---|---|---|
| `CODE_FACTORY_AGENT_WORKFLOW_MAX_REVIEW_ATTEMPTS` | `5` | 1–5 |
| `CODE_FACTORY_AGENT_WORKFLOW_MAX_PLAN_REVISIONS` | `2` | 1–5 |

No new dependencies were added. `run_command` remains disabled until the
operator configures `CODE_FACTORY_TOOL_COMMAND_ALLOWLIST`.

## 7. Tests and verification

### 7.1 New and updated tests

- `tests/test_agent_roles.py` (8) — real definitions, retained methods,
  publication-behavior absence, role policies, effective-tool limits, plan role
  ordering, Reviewer handoff, unsupported roles.
- `tests/test_workflow_service.py` (14) — successful sequence, Review–Fix
  success, five-attempt exhaustion, conditional E2E and E2E retest, context
  minimization/redaction, plan tool narrowing, declared output schema
  validation, Developer requirement-change revision, unresolved revision,
  cancellation, gate failure, agent failure, per-plan retry policy, role-policy
  preflight.
- `tests/test_workflow_integration.py` (4) — Completed/Failed/Cancelled/error
  launch paths, Worker release, History events.
- `tests/test_builtin_tools.py` (9) — `write_test_file` allows test code and
  denies production/config/documentation/traversal paths.
- `tests/test_execution_routes.py` (10) — workflow endpoint authorization and
  absence.

### 7.2 Verification results

```text
ruff check src tests scripts: All checks passed!
ruff format --check src tests: 128 files already formatted
Phase 7 focused tests: 45 passed in 5.90s
Full backend suite: 405 passed in 23.35s
Frontend lint/typecheck: pass
Frontend tests: 1 file, 2 tests passed
Frontend build: built successfully (19 modules transformed)
```

No live LLM, Jira, GitHub, or remote Git call was made.

## 8. Security analysis

- **Least privilege:** each role has an explicit allowlist and a policy that is
  stricter than or equal to it. Reviewer and Analyst/Codebase Analyst cannot
  write or run commands. Tester/E2E Tester cannot use `write_file`.
- **Path safety:** test writes resolve through the existing Workspace guard and
  reject `..`, absolute paths, secret files, and `.git`; the test-path check is
  applied to the resolved workspace-relative path.
- **No System Operations:** agents cannot commit, push, create PRs, transition
  Jira, manage Workspaces, write secrets, or perform privileged persistence.
- **Context isolation:** no conversation history, tool transcripts, prompts, or
  private reasoning are passed between agents or persisted.
- **Secret redaction:** inputs, reports, structured results, findings, stage
  records, workflow records, diagnostics, and API responses are redacted.
- **Plan integrity:** only the Planner edits a plan; revisions preserve the task
  block; Runtime validates the revised plan; agents cannot add agents.
- **Cancellation:** checked between stages and inside the Agent Runtime/tool
  path; no continuation after cancellation.
- **Failure honesty:** a `Completed` Execution means the engineering gates
  passed; no Git/Jira publication is claimed before Phase 9.

## 9. Decisions, deviations, and known issues

1. **Review attempt semantics:** five Reviewer verdicts total. The toolkit and
   phase text do not define whether the initial review counts; counting it is
   conservative and documented.
2. **Workflow test seam:** when a fake Planner is injected, the workflow is
   disabled unless explicitly injected. This preserves Phase 6 API tests and is
   a test-only seam; production always wires the real workflow.
3. **Review-Fix bound across revisions:** revisions do not reset the five-verdict
   bound.
4. **Unknown roles:** fail safe as `unsupported_agent_role` until a policy is
   defined. This is an MVP restriction, not an architecture change.
5. **Jira after exhaustion:** deferred to Phase 9; remaining findings are in the
   workflow record and Execution diagnostics.
6. **No live verification:** deterministic fakes/local fixtures only. Live
   planning/execution, command allowlist behavior, Git publication, and Jira
   reporting remain to be verified in later phases.
7. **Command tool:** if the operator leaves the allowlist empty, agents cannot
   run tests/builds; they must report that limitation. This is an operational
   configuration, not a code fallback.

## 10. Changed files

Tracked code/documentation modifications (20 files, 804 insertions, 53
deletions). The full Phase 7 commit, including the rewritten
`PHASE_HANDOVER.md` and the new implementation report, is **37 files changed,
approximately 5.47k insertions and 177 deletions**.

```text
.claude/agents/planner.md
CLAUDE.md
README.md
backend/.env.example
backend/README.md
backend/src/code_factory/agents/__init__.py
backend/src/code_factory/api/routes/executions.py
backend/src/code_factory/core/config.py
backend/src/code_factory/execution/models.py
backend/src/code_factory/execution/naming.py
backend/src/code_factory/execution/service.py
backend/src/code_factory/main.py
backend/src/code_factory/planner/schema.py
backend/src/code_factory/planner/service.py
backend/src/code_factory/runtime/agent_runtime.py
backend/src/code_factory/tools/__init__.py
backend/src/code_factory/tools/builtin.py
backend/tests/fakes.py
backend/tests/test_builtin_tools.py
backend/tests/test_execution_routes.py
```

New implementation files (15); the new `PHASE_7_IMPLEMENTATION_REPORT.md` is a
16th new file.

```text
.claude/agents/{analyst,codebase-analyst,developer,e2e-tester,reviewer,tester}.md
backend/src/code_factory/agents/roles.py
backend/src/code_factory/workflow/{__init__,contracts,service,store}.py
backend/tests/{test_agent_roles,test_workflow_integration,test_workflow_service}.py
docs/AGENT_WORKFLOW.md
```

## 11. Conclusion

Phase 7 meets the approved scope: all six engineering roles are registered and
boundary-checked, the Runtime executes plans through sequential handoffs, the
Review–Fix loop and five-attempt exhaustion are enforced, mandatory gates govern
completion, escalation is routed only through the Planner, E2E is conditional,
and context/report handling is minimal and redacted. The backend suite passes
405 tests with no live external side effects.

Phase 8 has not started.
