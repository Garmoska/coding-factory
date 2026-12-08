# Phase 6 Implementation Report — Planner and Execution Plan

**Phase:** 6 — Planner and Execution Plan
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `ca95019` ("phase 5 completed")
**Phase 6 commit:** none (working tree uncommitted; no commit was explicitly
authorized)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` §10–§11 and
`ai-specs/PHASE_6_PLANNER_EXECUTION_PLAN.md`

## Status

Phase 6 is implemented and locally verified. The API launch now runs the Phase 5
Workspace/INIT path and then a bounded Planner loop that produces a validated,
persisted Execution Plan before the `plan_ready` handoff. The schema, semantic
validation, retry feedback, plan persistence, and agent-requested revision path
are covered by deterministic tests. The backend suite passes 376 tests (61 new);
no live LLM, Jira, GitHub, or remote Git call was made. Phase 7 has not started.

**Approved Option A:** only `PLANNER_AGENT` is registered in Phase 6. A real
launch therefore fails fast with `no_plan_agents` after INIT until Phase 7 adds
the engineering role definitions. Tests use temporary fixture agents to prove
valid planning. The failure is explicit and does not fabricate a plan.

## Scope delivered

- Versioned Execution Plan JSON Schema v1 with agents/order, dependencies,
  tools, inputs, outputs, permitted handoffs, quality gates, task-specific stop
  conditions, and retry policies.
- Draft 2020-12 structural validation and semantic validation against the Agent
  Registry and Tool Registry allowlists.
- `PLANNER_AGENT` definition in `.claude/agents/planner.md`, with no tools.
- Dedicated async `PlannerService` using the configured OpenAI-compatible
  provider, the `CODE_FACTORY.md` profile, the task, and the available-agent
  catalog. It does not use `AgentRuntime` because the plan is not the generic
  agent envelope.
- Maximum 5 attempts with 2/4/8/16-second delays; structured validation feedback
  on each rejected plan; no retry for authentication/config failures or
  cancellation.
- Current-plan persistence at
  `storage/plans/<owner_hash>/<execution_id>.json`, with a revision number and
  change note and no plan-version history.
- Runtime entry point for an agent-requested revision; only the Planner rewrites
  the plan, and Runtime validates before replacement.
- API integration: the launch awaits planning after INIT and ends at
  `plan_ready`; owner-authorized `GET /api/executions/{id}/plan`.
- Execution record and History integration for planning start, plan rejection,
  plan readiness, and revision.

## Architecture and data flow

```text
POST /api/executions
  -> GitHub credential check
  -> LLM readiness gate
  -> Worker claim + Execution record
  -> Phase 5 branch selection + fresh clone + INIT
       (runs in a worker thread because Git/INIT are blocking)
  -> phase planning (event loop)
       -> PLANNER_AGENT definition + task + CODE_FACTORY.md + agent catalog
       -> LlmProvider.complete (no tools)
       -> parse one JSON plan
       -> structural + semantic validation
       -> invalid: structured errors fed back; max 5 attempts, 2/4/8/16 s
       -> valid: normalize and persist the current PlanRecord
  -> record plan_id/revision/status, phase `plan_ready`
  -> Ticket Execution boundary (Phase 7 consumes the plan)
```

The synchronous `launch` remains the internal post-INIT step
(`ticket_execution_ready`). The async wrapper `launch_with_planning` is the
canonical API entry point; it uses `asyncio.to_thread` only for the blocking
Git/INIT phase and keeps the LLM call on the application event loop, where the
provider's `httpx.AsyncClient` belongs.

## Execution Plan schema v1

Full contract and example: `docs/EXECUTION_PLAN_SCHEMA.md`.

Top-level fields:

```text
schema_version, task, agents, stop_conditions, notes (optional)
```

Per-agent fields:

```text
agent_id, order, depends_on, tools, inputs, outputs,
allowed_handoffs, quality_gates, retry_policy
```

Key validation rules:

- `schema_version` must be 1; extra properties are rejected.
- The `task` block must exactly copy the execution's Jira key, summary,
  repository, and task branch (prevents requirement changes).
- At least one agent; unique IDs/orders; ascending order; the Planner cannot
  select itself.
- Every referenced agent exists in the Agent Registry.
- Plan tools are a subset of the agent definition's allowlist; unknown,
  System Operation, and probe tools are rejected.
- Dependencies reference planned agents only; no self/cycles; dependencies have
  a lower order.
- Handoffs reference planned agents only; no self. Backward handoffs remain
  permitted for the Phase 7 Review–Fix loop.
- Inputs use `runtime:<code_factory_profile|jira_issue|repository|
  execution_context>` or `agent:<earlier-agent>:<output>`.
- Outputs are non-empty and uniquely named; JSON outputs carry a valid Draft
  2020-12 schema; Markdown outputs do not.
- At least one blocking quality gate; gate IDs are unique per agent.
- At least one non-empty, unique task-specific stop condition.
- Retry policies use 1–5 attempts with the corresponding 2/4/8/16 prefix; the
  default is 5/2/4/8/16.
- A plan over 200,000 JSON characters is rejected as a safety bound.
- Valid plans are normalized (canonical IDs, effective tools, default retry
  policies) before persistence.

## Planner prompt, service, and retry behavior

- The Planner receives only: the task block, the generated profile, the agent
  catalog (ID, description, tools; Planner excluded), the authoritative JSON
  Schema, and output rules. No conversation history, credentials, or tools.
- The system prompt is the redacted `PLANNER_AGENT` instructions plus the
  Runtime planning contract. The user prompt is size-capped by
  `CODE_FACTORY_PLANNER_CONTEXT_MAX_CHARS` (default 120,000).
- The model must return exactly one JSON plan (fenced JSON accepted) and must
  not request tools.
- Invalid JSON, schema/semantic errors, tool-call responses, and transient LLM
  errors are fed back with structured `{code, path, message}` issues and retried.
- Authentication/configuration failures and cancellation are not retried.
- After five invalid plans: Execution `Failed` with `plan_invalid`; Worker
  released; Workspace preserved; structured last-attempt issues in diagnostics.
  Jira reporting is Phase 9 work.
- Missing Planner (`planner_not_registered`) and no executable agents
  (`no_plan_agents`) fail before any LLM call.

## Persistence and revision

`PlanRecord` contains: plan ID, execution/owner, revision, plan content, status,
timestamps, change note, attempts, model, usage, and `generated_by`.
`JsonPlanStore` writes one current record under
`storage/plans/<owner_hash>/<execution_id>.json` and redacts persisted text
while preserving numeric usage counts.

Revision flow:

1. An agent in the current plan requests a revision with a reason.
2. Runtime builds the same minimal context plus the current plan and request.
3. The Planner returns a complete replacement plan (never a patch).
4. Runtime validates it with the same matrix.
5. On success, the plan ID is retained, `revision` increments, and the change
   note is recorded. On failure after five attempts, the current plan remains in
   force and the caller receives structured issues.
6. No plan-version history is stored.

## API and execution integration

- `POST /api/executions` now awaits `launch_with_planning`; the response is at
  `plan_ready` with `plan_id`, `plan_revision`, and `plan_status`.
- `GET /api/executions/{execution_id}/plan` is owner-authorized and returns the
  current validated plan record.
- `ExecutionManager.request_plan_revision(...)` is the Runtime entry point for
  Phase 7 agent requests. It is not an HTTP endpoint; agents do not call it
  directly.
- `create_app` accepts an injectable `planner_service` test seam and wires the
  Agent Registry, redactor, plan store, Planner, and Execution Manager in
  dependency order.

## Tests

New files:

- `tests/test_plan_schema.py` — valid plans; schema version; task mismatch;
  duplicate agent/order; unknown agent; Planner self-selection; tool expansion;
  unknown/self/cyclic/order dependencies; unknown/self handoffs; missing and
  duplicate outputs; invalid JSON output schemas; Markdown/schema mismatch;
  runtime/forward/unknown inputs; duplicate inputs; duplicate/no-blocking gates;
  blank/empty stop conditions; invalid retry policies; oversized plan; input
  immutability; JSON parsing/fencing.
- `tests/test_planner_service.py` — valid first plan; invalid→valid feedback;
  five-attempt exhaustion and delays; authentication non-retry; transient LLM
  retry; tool-call rejection; malformed JSON; cancellation; empty registry;
  missing Planner; missing profile; prompt minimization/redaction; authorized
  and unauthorized revision; invalid revision preserving the current plan; plan
  store redaction and numeric usage.
- `tests/test_phase6_integration.py` — real PlannerService with deterministic
  fake LLM and fixture agents: planning after INIT; `plan_ready` handoff;
  five-attempt failure; no-agent failure; cancelled planning; Runtime revision
  updating the Execution.
- Updated `tests/test_execution_routes.py` for async launch, plan fields, plan
  endpoint, and cross-user denial; updated `tests/test_config_phase4.py`,
  `tests/fakes.py`, and `tests/test_phase5_integration.py` for the new seams.

Exact commands and actual results:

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
untracked files: **9** code/test/doc files plus this report and the Phase 6
handover.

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
PHASE_HANDOVER.md
```

Modified: `CLAUDE.md`, `README.md`, `backend/.env.example`, `backend/README.md`,
`api/routes/executions.py`, `core/config.py`, `execution/{models,naming,service}.py`,
`main.py`, and the affected
`backend/tests/{fakes,test_config_phase4,test_execution_routes,test_phase5_integration}.py`.

## Dependency and configuration inventory

- No new dependencies; `jsonschema` was already present.
- New configuration: `CODE_FACTORY_PLANNER_CONTEXT_MAX_CHARS` (default
  `120000`, positive integer).
- New storage: `storage/plans/<owner_hash>/<execution_id>.json` behind the
  `PlanStore` interface.

## Security review

- The Planner receives no credentials, tools, conversation history, or private
  reasoning. The prompt is redacted and size-capped.
- Plan content and change notes are redacted before persistence; numeric usage
  counts are preserved.
- Names of unknown agents/tools and validation issue paths/messages are the only
  plan-derived diagnostics persisted; no prompt text or raw model output is
  stored.
- Authentication/config failures and cancellation are not retried.
- Plan and revision endpoints/entry points enforce Execution ownership.
- The Planner cannot select itself, invent agents, expand tools, or change the
  task block.
- No Git commit/push, Jira mutation, or PR creation is performed.

## External verification still required

1. **Real engineering agents:** only the Planner is registered; Phase 7 adds the
   roles. Real launches fail fast with `no_plan_agents` until then.
2. **Live LLM planning:** not exercised against the configured endpoint in this
   phase; deterministic fake responses were used.
3. **Jira failure reporting after plan exhaustion:** Phase 9 work.
4. **Agent execution and revision triggers:** Phase 7 wires the Runtime entry
   point to actual agent requests.
5. **Protected/restricted repositories:** unchanged from Phase 5.

## Decisions and known issues

1. **Option A approved:** planning is wired into the API launch; with only the
   Planner registered, real launches stop with `no_plan_agents` until Phase 7.
2. **Dedicated PlannerService:** chosen over AgentRuntime because the plan is a
   distinct contract and validation errors drive retries.
3. **Async wrapper:** the blocking Git/INIT step runs in a thread; planning stays
   on the application event loop for the provider's async HTTP client.
4. **Schema requires the task block:** exact matching prevents requirement
   changes by the Planner.
5. **Backward handoffs allowed:** supports the Phase 7 Review–Fix loop while the
   initial dependency graph remains acyclic.
6. **No plan-version history:** one current plan with revision/change note.
7. **Revision failure preserves the current plan:** the Execution is not failed
   merely because a requested revision is invalid; Phase 7 can decide the
   workflow consequence.
8. **No live LLM/Jira/GitHub verification.**

## Acceptance criteria

| Criterion | Result |
|---|---|
| Versioned JSON Execution Plan schema | Yes — schema v1 + docs/example |
| Plan defines agents/order, dependencies, handoffs, inputs, outputs, gates, stop conditions, retry policies | Yes |
| Planner selects only registered/available agents | Yes — catalog + validator |
| Runtime validates agents, tools, dependencies, schemas, invariants | Yes — full matrix + tests |
| Valid plan requires no user approval; Runtime continues | Yes — async launch reaches `plan_ready` |
| Invalid plan receives structured errors; max 5 attempts with 2/4/8/16 s | Yes |
| Fifth invalid plan fails the Execution | Yes — `plan_invalid`, Worker released |
| Agent can request a revision through Runtime; Planner alone edits | Yes — service + Runtime entry point |
| No plan-version history; current plan + change note retained | Yes |
| Planner owns plan content; Runtime owns system stop conditions | Yes |
| No agent can add itself/another agent | Yes — catalog/validator/revision rules |
| Deterministic planner mocking | Yes — 60 new Phase 6 tests |
| No live Jira mutation or real repository push | Yes |

## Handover package

`PHASE_6_HANDOVER.zip` contains this report, `PHASE_HANDOVER.md`, the docs, the
updated root/backend documentation and `CLAUDE.md`, `.claude/agents/planner.md`,
the `backend/` source/tests/scripts/config (including `uv.lock` and
`.env.example`), the unchanged `frontend/` source/config, `.github/`, and
`ai-specs/`. It excludes `.git`, `.idea`, `.venv`, `.env`, `node_modules`,
`dist`, `var`, caches, bytecode, logs, and all ZIP archives. No secrets or live
credentials are included.
