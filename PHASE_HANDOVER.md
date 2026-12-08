# Phase 6 Handover — Planner and Execution Plan

**Phase:** 6 — Planner and Execution Plan
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `ca95019` ("phase 5 completed")
**Phase 6 commit:** none (working tree uncommitted; no commit was explicitly
authorized)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` §10–§11 and
`ai-specs/PHASE_6_PLANNER_EXECUTION_PLAN.md`

## Status

Phase 6 is complete and locally verified. The API launch now runs the Phase 5
Workspace/INIT path and then a bounded Planner loop that produces a validated,
persisted Execution Plan before the `plan_ready` handoff. Schema v1, semantic
validation, retry feedback, plan persistence, and the agent-requested revision
path are covered by deterministic tests. The backend suite passes 376 tests
(61 new); no live LLM, Jira, GitHub, or remote Git call was made. Phase 7 has
not started.

**Approved Option A:** only `PLANNER_AGENT` is registered. A real launch fails
fast with `no_plan_agents` after INIT until Phase 7 adds the engineering role
definitions. Tests use temporary fixture agents to prove valid planning. No
placeholder plan or placeholder engineering agents were created.

Detailed design, decisions, and evidence are in
`PHASE_6_IMPLEMENTATION_REPORT.md`. Full schema:
`docs/EXECUTION_PLAN_SCHEMA.md`.

## Delivered

- Versioned Execution Plan JSON Schema v1: task identity, agents/order,
  dependencies, tools, inputs, outputs, permitted handoffs, quality gates,
  task-specific stop conditions, and retry policies.
- Draft 2020-12 structural validation plus semantic validation against the
  Agent Registry and tool allowlists.
- `.claude/agents/planner.md` (`PLANNER_AGENT`, no tools).
- Dedicated async `PlannerService` using the configured OpenAI-compatible
  provider, the task, the `CODE_FACTORY.md` profile, and the available-agent
  catalog. It does not use `AgentRuntime` because the plan is not the generic
  agent envelope.
- Maximum 5 attempts with 2/4/8/16-second delays; structured errors fed back;
  no retry for authentication/config failures or cancellation.
- One current `PlanRecord` at
  `storage/plans/<owner_hash>/<execution_id>.json`, with revision and change
  note and no plan-version history.
- Planner-alone revision through a Runtime entry point; the requester supplies a
  reason, never a replacement plan; Runtime validates before replacement.
- API launch planning after INIT; final phase `plan_ready`;
  owner-authorized `GET /api/executions/{id}/plan`; Execution responses include
  `plan_id`, `plan_revision`, and `plan_status`.
- Failure behavior: `plan_invalid` after five attempts; `no_plan_agents` and
  `planner_not_registered` fail fast before any LLM call; the Worker is released
  and the Workspace is preserved. Jira reporting is Phase 9 work.

## Exact commands and actual results

```powershell
cd backend
uv run ruff check src tests scripts
# All checks passed!

uv run ruff format --check src tests
# 120 files already formatted

uv run pytest -o addopts="" --tb=short -q tests/test_plan_schema.py tests/test_planner_service.py tests/test_phase6_integration.py
# 60 passed in 0.83s

uv run pytest -o addopts="" --tb=short -q
# 376 passed in 21.97s
```

Frontend baseline (unchanged by this phase):

```powershell
cd frontend
npm run lint        # pass
npm run typecheck   # pass
npm test -- --run   # 1 file, 2 tests passed
npm run build       # built successfully
```

## Git diff and changed files

Tracked changes against base `ca95019`: **15 files changed, 709 insertions, 162
deletions** (the deletions include replacing the Phase 5 handover). New
untracked files: 4 planner modules, 3 test files, 1 schema doc,
`.claude/agents/planner.md`, this handover, and the implementation report.

New backend modules:

```text
backend/src/code_factory/planner/{__init__,schema,service,store}.py
.claude/agents/planner.md
```

New tests:

```text
backend/tests/test_plan_schema.py
backend/tests/test_planner_service.py
backend/tests/test_phase6_integration.py
```

New documents:

```text
docs/EXECUTION_PLAN_SCHEMA.md
PHASE_6_IMPLEMENTATION_REPORT.md
```

Modified: `CLAUDE.md`, `README.md`, `backend/.env.example`, `backend/README.md`,
`api/routes/executions.py`, `core/config.py`, `execution/{models,naming,service}.py`,
`main.py`, and the affected
`backend/tests/{fakes,test_config_phase4,test_execution_routes,test_phase5_integration}.py`.

## Dependency and configuration inventory

No new dependencies; `jsonschema` was already present. New configuration:
`CODE_FACTORY_PLANNER_CONTEXT_MAX_CHARS` (default `120000`). New storage:
`storage/plans/<owner_hash>/<execution_id>.json` behind the `PlanStore`
interface.

## Security notes

- The Planner receives no credentials, tools, conversation history, or private
  reasoning; its prompt is redacted and size-capped.
- Plan content and change notes are redacted before persistence; numeric usage
  counts are preserved.
- No prompt text or raw model output is persisted; validation issues contain
  only codes, paths, and safe messages.
- Authentication/config failures and cancellation are not retried.
- Plan and revision access is ownership-checked.
- The Planner cannot select itself, invent agents, expand tools, or change the
  task block.
- No Git commit/push, Jira mutation, or PR creation is performed.

## External verification still required

1. Real engineering agents (Phase 7); until then real launches end with
   `no_plan_agents` after INIT.
2. Live LLM planning against the configured endpoint (deterministic fakes used
   here).
3. Jira reporting after plan exhaustion (Phase 9).
4. Phase 7 agent execution wiring for revision requests.
5. Protected/restricted repository behavior (unchanged from Phase 5).

## Decisions and known issues

1. **Option A approved:** planning is wired into the API launch; with only the
   Planner registered, real launches stop with `no_plan_agents`.
2. **Dedicated PlannerService** rather than AgentRuntime.
3. **Async wrapper:** blocking Git/INIT runs in a thread; planning stays on the
   application event loop for the async LLM client.
4. **Task block is required and exact-matched** to prevent requirement changes.
5. **Backward handoffs allowed** for the Phase 7 Review–Fix loop.
6. **No plan-version history;** one current plan with revision/change note.
7. **Invalid revision preserves the current plan;** the Execution is not failed
   solely for a rejected revision.
8. **No live LLM/Jira/GitHub verification.**

## Acceptance criteria

| Criterion | Result |
|---|---|
| Versioned JSON Execution Plan schema | Yes — schema v1 + docs |
| Agents/order, dependencies, handoffs, inputs, outputs, gates, stop conditions, retry policies | Yes |
| Planner selects only registered/available agents | Yes |
| Runtime validates agents, tools, dependencies, schemas, invariants | Yes |
| Valid plan needs no user approval; Runtime continues | Yes — `plan_ready` |
| Structured invalid-plan feedback; max 5 attempts with 2/4/8/16 s | Yes |
| Fifth invalid plan fails the Execution | Yes — `plan_invalid` |
| Agent revision through Runtime; Planner alone edits | Yes |
| No plan-version history; current plan + change note retained | Yes |
| Deterministic planner mocking | Yes — 61 new Phase 6 tests |
| No live Jira mutation or real repository push | Yes |

## Handover package

`PHASE_6_HANDOVER.zip` contains this handover, the implementation report,
`docs/`, the updated root/backend documentation and `CLAUDE.md`,
`.claude/agents/planner.md`, the `backend/` source/tests/scripts/config
(including `uv.lock` and `.env.example`), the unchanged `frontend/`
source/config, `.github/`, and `ai-specs/`. It excludes `.git`, `.idea`, `.venv`,
`.env`, `node_modules`, `dist`, `var`, caches, bytecode, logs, and all ZIP
archives. No secrets or live credentials are included.

**Stop here. Phase 7 must not begin until this handover is reviewed and
approved.**
