# Phase 7 Handover — Core Engineering Agents

**Phase:** 7 — Core Engineering Agents
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `e1495c1` ("phase 7 completed"; the commit message is
misleading — its content is the Phase 6 Planner implementation)
**Phase 7 commit:** the commit containing this handover on
`create-initial-code`; the exact SHA and push result are reported with the
handover.
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` §10–§15 and
`ai-specs/PHASE_7_ENGINEERING_AGENTS.md`

## Status

Phase 7 is complete and locally verified. The Agent Registry now contains the
Planner plus all six approved MVP engineering roles. A launch runs INIT →
Planner → the Runtime-owned engineering workflow and ends `Completed`, `Failed`,
or `Cancelled`. The workflow enforces role tool boundaries, sequential
handoffs, the Review–Fix loop, blocking quality gates, escalation-only plan
revision, conditional E2E selection, context minimization, and report
persistence. The backend suite passes **405 tests**. No live LLM, Jira, GitHub,
or remote Git call was made. Phase 8 has not started.

Git commit/push and Jira publication remain Phase 9. A `Completed` Execution
means the engineering workflow and mandatory gates passed; it is **not** a
publication claim.

Detailed design, mapping, and evidence are in
`PHASE_7_IMPLEMENTATION_REPORT.md` and `docs/AGENT_WORKFLOW.md`.

## Delivered

- Six native Claude Code definitions under `.claude/agents/`:
  `ANALYST_AGENT`, `CODEBASE_ANALYST_AGENT`, `DEVELOPER_AGENT`,
  `TESTER_AGENT`, `REVIEWER_AGENT`, conditional `E2E_TESTER_AGENT`.
- Retained toolkit methods: evidence-led analysis/RCA, repository mapping,
  smallest coherent implementation, TDD, systematic debugging, independent
  testing, verification-before-completion, severity/location/impact/correction
  review, and complete-workflow E2E scenarios. CRTKU/Java/Struts/Oracle/JSP/
  JUnit and IDE-specific assumptions are removed. Docs and DevOps roles remain
  excluded.
- Role policy registry (`agents/roles.py`): Reviewer and Analyst/Codebase
  Analyst are read-only; Tester/E2E Tester may only write test code; Developer
  may edit production code; unknown roles are rejected; plan tool narrowing is
  enforced.
- `write_test_file` tool: conventional test directories/filenames only;
  production files, documentation, configuration, secret paths, and path
  escapes are denied.
- Runtime-owned workload (`workflow/`):
  - sequential plan execution with explicit artifacts only;
  - output-envelope and plan-declared JSON output schema validation;
  - per-agent plan retry policies;
  - Review–Fix loop with Developer fix, Tester retest, E2E retest when planned,
    and Reviewer recheck;
  - five Reviewer verdicts maximum; exhaustion fails with remaining findings;
  - blocking quality-gate evaluation;
  - escalation to the Planner only, at most two revisions, task block immutable;
  - conditional E2E execution;
  - cancellation between stages;
  - redacted workflow-stage persistence.
- Execution integration: launch runs the workflow after `plan_ready` and
  terminalizes the Execution; History receives workflow/stage events; the
  Worker is released; `GET /api/executions/{id}/workflow` exposes the
  owner-authorized result.
- Plan schema extension: role ordering (Analyst/Codebase Analyst before
  Developer, Developer before Tester/E2E/Reviewer, Tester before Reviewer) and
  the Reviewer→Developer handoff for the Review–Fix cycle.
- Configuration: `CODE_FACTORY_AGENT_WORKFLOW_MAX_REVIEW_ATTEMPTS` (default 5)
  and `CODE_FACTORY_AGENT_WORKFLOW_MAX_PLAN_REVISIONS` (default 2).
- Documentation: `docs/AGENT_WORKFLOW.md`, updated root/backend READMEs,
  `CLAUDE.md`, and `.env.example`.

## Role and tool matrix

| Role | Tools | Boundary |
|---|---|---|
| `ANALYST_AGENT` | list/read/search | Read-only; requirements, RCA, acceptance criteria, specification |
| `CODEBASE_ANALYST_AGENT` | list/read/search | Read-only; evidence-based repository research |
| `DEVELOPER_AGENT` | list/read/search + `write_file`, `run_command` | Task-relevant implementation; no requirement/plan changes |
| `TESTER_AGENT` | list/read/search + `write_test_file`, `run_command` | Test code only; never production code |
| `REVIEWER_AGENT` | list/read/search | Strictly read-only; approved or changes_required verdict |
| `E2E_TESTER_AGENT` | list/read/search + `write_test_file`, `run_command` | Conditional; test code only |
| `PLANNER_AGENT` | none | Phase 6 Planner; not an execution role |

No role receives a System Operation. No role commits, pushes, creates pull
requests, or changes Jira.

## Review–Fix semantics

- The initial Reviewer verdict is round 1.
- `changes_required` routes Reviewer findings → Developer fix → Tester retest →
  E2E retest when planned → Reviewer recheck.
- At most **five Reviewer verdicts total**. Exhaustion fails with
  `review_attempts_exhausted`, preserves the remaining blocking findings, and
  marks the Execution `Failed`.
- Review rounds are counted across plan revisions; a revision cannot reset the
  bound.
- A Reviewer rejection without a planned Developer fails with
  `review_fix_unavailable`.

## Exact commands and actual results

```powershell
cd backend
uv run ruff check src tests scripts
# All checks passed!

uv run ruff format --check src tests
# 128 files already formatted

uv run pytest -o addopts="" --tb=short -q tests/test_agent_roles.py tests/test_workflow_service.py tests/test_workflow_integration.py tests/test_builtin_tools.py tests/test_execution_routes.py
# 45 passed in 5.90s

uv run pytest -o addopts="" --tb=short -q
# 405 passed in 23.35s
```

Frontend baseline (unchanged by this phase):

```powershell
cd frontend
npm run lint        # pass (exit 0)
npm run typecheck   # pass (exit 0)
npm test -- --run   # 1 file, 2 tests passed
npm run build       # built successfully (19 modules transformed)
```

No live capability probe, Jira, GitHub, or remote Git operation was run.

## Git diff and changed files

Phase 7 commit against base `e1495c1`: **37 files changed, approximately 5.47k
insertions and 177 deletions** (21 modified tracked files and 16 new files).
Paths are reported below; the current branch is `create-initial-code`.

New code/test/doc files (15, 4,144 lines); the new
`PHASE_7_IMPLEMENTATION_REPORT.md` is the 16th new file:

```text
.claude/agents/analyst.md
.claude/agents/codebase-analyst.md
.claude/agents/developer.md
.claude/agents/e2e-tester.md
.claude/agents/reviewer.md
.claude/agents/tester.md
backend/src/code_factory/agents/roles.py
backend/src/code_factory/workflow/__init__.py
backend/src/code_factory/workflow/contracts.py
backend/src/code_factory/workflow/service.py
backend/src/code_factory/workflow/store.py
backend/tests/test_agent_roles.py
backend/tests/test_workflow_integration.py
backend/tests/test_workflow_service.py
docs/AGENT_WORKFLOW.md
```

Modified: `.claude/agents/planner.md`, `CLAUDE.md`, `README.md`,
`backend/.env.example`, `backend/README.md`, `agents/__init__.py`,
`api/routes/executions.py`, `core/config.py`, `execution/{models,naming,service}.py`,
`main.py`, `planner/{schema,service}.py`, `runtime/agent_runtime.py`,
`tools/{__init__,builtin}.py`, and
`tests/{fakes,test_builtin_tools,test_execution_routes}.py`.

## Dependency and configuration inventory

- **No new dependencies.** `jsonschema`, `pydantic`, and `pyyaml` were already
  present.
- New settings:
  `CODE_FACTORY_AGENT_WORKFLOW_MAX_REVIEW_ATTEMPTS` (default `5`, range 1–5)
  and `CODE_FACTORY_AGENT_WORKFLOW_MAX_PLAN_REVISIONS` (default `2`, range 1–5).
- New storage:
  `storage/workflows/<owner_hash>/<execution_id>.json` behind `WorkflowStore`.
  Per-run reports/results remain at
  `storage/runtime/<owner_hash>/<execution_id>/<run_id>.json`.

## Security notes

- Role policies are Runtime-owned. The Reviewer cannot receive write/command
  tools; the Tester/E2E Tester cannot receive `write_file`; unknown roles are
  rejected. Plan tool narrowing is applied to the run-specific definition.
- `write_test_file` resolves the path inside the Workspace before checking the
  test-path heuristic; traversal and symlink escapes are rejected by the
  existing Workspace guard.
- No agent receives Git commit/push, Jira publication/transition, Workspace
  lifecycle, secrets, or privileged-persistence tools.
- Context is explicit artifacts only; no conversation history or tool
  transcripts. Secrets are redacted from assembled artifacts, stage records,
  workflow records, diagnostics, and API responses.
- The Reviewer is read-only and cannot modify the plan or implementation.
- Only the Planner edits a plan; an agent can only request a revision with a
  reason. The task block is compared on every revision.
- No secrets or live credentials are included in this handover.

## External verification still required

1. Live LLM planning and agent execution against the configured endpoint
   (deterministic fakes used here).
2. Real repository test/lint/build commands via the operator-configured
   `CODE_FACTORY_TOOL_COMMAND_ALLOWLIST`.
3. Live Jira reporting after workflow exhaustion (Phase 9).
4. Git commit/push and Jira publication (Phase 9).
5. Protected/restricted repository behavior and real GitHub credentials.

## Decisions and known issues

1. **Review-Fix counting:** five Reviewer verdicts total (initial review plus up
   to four rechecks). Documented in `docs/AGENT_WORKFLOW.md`.
2. **Workflow wiring:** production runs the workflow after planning. Existing
   Phase 6 tests inject a fake Planner; the workflow is then disabled unless a
   workflow is explicitly injected, preserving the `plan_ready` test seam.
3. **Tester boundary:** a dedicated `write_test_file` tool rather than a
   role-specific mutation of `write_file`.
4. **Unknown custom roles** are not executable until a role policy is defined;
   the Planner catalog also excludes them. This is fail-safe for the MVP.
5. **Jira reporting after five failed reviews** is deferred to Phase 9; the
   Execution and workflow record preserve the remaining findings.
6. **No API/UI report viewer** beyond `GET /api/executions/{id}/workflow`;
   Phase 10 builds the full UI and History views.
7. **No live external verification** was performed.

## Acceptance criteria

| Criterion | Result |
|---|---|
| All approved roles represented in Agent Registry | Yes — six roles plus Planner |
| Analyst / Codebase Analyst / Developer / Tester / Reviewer / conditional E2E | Yes |
| Planner integrated, not duplicated | Yes — Phase 6 Planner consumes the larger catalog |
| Reviewer read-only | Yes — definition + policy + tool allowlist |
| Tester cannot modify production code | Yes — `write_test_file` only |
| Developer cannot change requirements | Yes — escalation routes to Planner |
| Agent output schema validation | Yes — envelope + plan-declared JSON schema |
| Review–Fix loop and five-attempt exhaustion | Yes |
| Conditional E2E selection | Yes — plan-selected only |
| Context minimization and report persistence | Yes — explicit artifacts; run/workflow stores |
| No agent can commit/push or mutate Jira | Yes — no such tools exist |
| Mandatory quality gates govern completion | Yes — blocking-gate evaluation |
| Deterministic tests, no live external calls | Yes — 405 backend tests |

## Handover package

`PHASE_7_HANDOVER.zip` contains this handover, the implementation report,
`docs/`, the updated root/backend documentation and `CLAUDE.md`,
`.claude/agents/` (all seven definitions), the `backend/` source/tests/scripts/
config (including `uv.lock` and `.env.example`), the unchanged `frontend/`
source/config, `.github/`, and `ai-specs/`. It excludes `.git`, `.idea`, `.venv`,
`.env`, `node_modules`, `dist`, `var`, caches, bytecode, logs, and all ZIP
archives. No secrets or live credentials are included.

**Stop here. Phase 8 must not begin until this handover is reviewed and
approved.**
