# coding-factory

A tool that creates source code based on Jira tickets.

> **Current status:** Phase 11 end-to-end validation, hardening, and MVP release
> is complete and awaiting review. The suite has **555 backend tests** and 12
> frontend tests, and Python/npm vulnerability audits are clean. A **live pilot
> on Jira CALC-4** completed the full workflow: the Reviewer approved, Runtime
> published one commit to `feature/CALC-4-initialize-calculator-web-application`
> (73 tests passed from an independent clone), Jira received one comment, and
> the issue moved to **In Review**. Phase 11 fixed the mandatory-test
> return-to-Developer defect, added same-origin checks to integration mutations,
> and hardened the Planner/LLM/Jira transition paths. Phase 10 added the UI,
> History, and operational visibility; Phase 9 Runtime-owned Git publication and
> independent, retryable Jira publication; Phase 8 configuration
> requests/secrets; Phase 7 the engineering workflow; Phase 6 the Planner; Phase
> 5 branch selection and INIT; Phase 4 the startup LLM capability check (verified
> live against DeepSeek on 2026-12-08), Tool Registry, Agent Registry, and
> Runtime foundation. The live Atlassian MCP transition tool advertises string
> inputs but validates object fields; a bounded object-shape fallback is
> documented. Corporate OIDC/SSO remains unimplemented. See
> `PHASE_11_RELEASE_REPORT.md`, `docs/OPERATIONS_RUNBOOK.md`, and
> `docs/KNOWN_LIMITATIONS.md`.

## Repository layout

```
backend/   Python 3.13 / FastAPI modular monolith
frontend/  React + TypeScript + Vite
ai-specs/  Authoritative architecture and phase instructions
```

Within the backend, `src/code_factory/` separates `api/` (HTTP), `core/`
(configuration and logging), `identity/` (local identity and server-side
sessions), `integrations/` (OAuth, MCP, Atlassian, GitHub, LLM capability),
`execution/` (records, Worker lock, History), `workspace/` (fresh clones, branch
selection, and cleanup), `project_profile/` (root `CODE_FACTORY.md` generation
and the INIT operation), `planner/` (versioned Execution Plan schema, validation,
Planner, and plan persistence), `workflow/` (Runtime-owned engineering roles,
Review-Fix loop, gates, escalation, and workflow persistence), `agents/` (Claude
Code Agent Registry and MVP role policies), `tools/` (agent tools and the System
Operations boundary), `runtime/` (sequential Agent Runtime foundation),
`publication/` (Runtime-only Git commit/push, Jira comment/transition, separate
publication state, and safe Jira retry), and `storage/` (interface-first
persistence). Agent definitions live in `.claude/agents/`.

## Prerequisites

- Python 3.13+
- [uv](https://docs.astral.sh/uv/)
- Node.js 24+ (Vite 8 requires a modern Node release) and npm
- Git

## Backend

```powershell
cd backend
uv sync
uv run uvicorn --factory code_factory.main:create_app --reload --port 8000
```

Optional local configuration: copy `backend/.env.example` to `backend/.env` and
adjust values. Never commit `.env` or real secret values.

Endpoints:

- `GET http://127.0.0.1:8000/api/health` — process liveness.
- `GET http://127.0.0.1:8000/api/readiness` — foundation readiness, integration
  configuration, cached LLM capability, and `execution_launch` status.
- `GET /api/worker` — Worker availability and the caller's busy issue/phase.
- `POST /api/executions`, `GET /api/executions`, `GET /api/executions/{id}`,
  `GET /api/executions/{id}/history`, `GET /api/executions/{id}/init`,
  `GET /api/executions/{id}/plan`, `GET /api/executions/{id}/workflow`,
  `GET /api/executions/{id}/configuration`,
  `POST /api/executions/{id}/configuration/{request_id}`,
  `GET /api/executions/{id}/publication`,
  `POST /api/executions/{id}/publication/jira/retry`,
  `POST /api/executions/{id}/cancel` — launch, status, History, INIT, the current
  Execution Plan, the engineering workflow result, pending configuration
  requests/values, separate Git/Jira publication state, safe Jira retry, and
  cancellation. Launch
  requires a connected GitHub account and an LLM capability check with status
  `ok`; otherwise it returns `409 llm_unavailable`. The task branch is derived
  from the Jira key/title and repository conventions; `source_branch` is an
  optional explicit override. After INIT, the Planner validates a plan and the
  Runtime executes the engineering roles. A busy Worker rejects the launch with
  no queued record.
- `GET /api/integrations/llm/readiness` — cached system readiness, not a live
  probe.

Backend checks:

```powershell
cd backend
uv run ruff check src tests scripts
uv run ruff format --check src tests
uv run pytest
```

Run the live LLM capability probe (sends fixed probe text only; requires the
configured key and your approval):

```powershell
cd backend
uv run python scripts/llm_capability_probe.py
```

Run a single test:

```powershell
uv run pytest tests/test_config.py::test_invalid_log_level_is_rejected
```

## Phase 2 local setup and endpoints

The open-source default identity is a configured local user, not SSO. Generate
a token-encryption key once and set it in `backend/.env`:

```powershell
cd backend
Copy-Item .env.example .env
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

If you are not using the project environment, install `cryptography` and run
the equivalent directly:

```powershell
pip install cryptography; python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Then set `CODE_FACTORY_TOKEN_ENCRYPTION_KEY` to the generated value and,
optionally, `CODE_FACTORY_LOCAL_USER_ID`. See `backend/.env.example` for the
Atlassian, GitHub, and LLM configuration. GitHub repository metadata uses the
REST API by default; no local MCP server is required.

Endpoints:

- `POST /api/auth/local-login`, `GET /api/auth/session`, `POST /api/auth/logout`
- Atlassian: status, connect, callback, disconnect, issue read, comment add
- GitHub: status, connect, callback, disconnect, repository list/metadata
- `GET /api/integrations/llm/readiness`

State-changing requests require the `X-CSRF-Token` returned by the session
endpoint. No endpoint returns an access token or client secret.

A development-only integration test page is served at
`http://127.0.0.1:8000/test`. Use `127.0.0.1` (not `localhost`) so the OAuth
callback and session cookie share an origin. It logs in automatically as the
configured local user and supports Atlassian/GitHub connect/disconnect,
issue/repository lookup, and an LLM readiness check. It is disabled when
`CODE_FACTORY_APP_ENV=production`.

## Frontend

```powershell
cd frontend
npm install
npm run dev
```

The dev server runs on `http://localhost:5173` and proxies `/api` to
`http://127.0.0.1:8000`.

The Phase 10 UI provides local sign-in/logout, readiness and LLM status,
Jira/GitHub selection, launch with busy-Worker rejection, Execution monitoring
(separate Execution state, phase, and INIT; planned/completed agent stages;
reports and structured results; diagnostics and History), separate Git/Jira
publication panels with attempt numbers and safe Jira retry, configuration forms
whose secret values are never displayed or pre-filled, History grouped by Jira
ticket with numbered attempts, and Settings for identity, integrations, LLM
readiness, and backend health. Polling defaults to about two seconds and never
overlaps or applies a stale response. See `docs/UI_AND_HISTORY.md`.

Frontend checks:

```powershell
cd frontend
npm run lint
npm run typecheck
npm test -- --run
npm run build
npm audit --audit-level=low
```

Run a single test file:

```powershell
npm test -- --run src/App.test.tsx
```

## Configuration

All backend settings use the `CODE_FACTORY_` environment-variable prefix.

| Variable | Default | Purpose |
|---|---|---|
| `CODE_FACTORY_APP_ENV` | `development` | `development`, `test`, or `production` |
| `CODE_FACTORY_LOG_LEVEL` | `INFO` | Python log level |
| `CODE_FACTORY_STORAGE_ROOT` | `var/storage` | Root for the filesystem JSON adapter |
| `CODE_FACTORY_WORKSPACE_ROOT` | `var/workspaces` | Root for isolated Execution Workspaces |
| `CODE_FACTORY_WORKSPACE_RETENTION_DAYS` | `14` | Days after last use before inactive Workspace cleanup |
| `CODE_FACTORY_GIT_CLONE_BASE_URL` | `https://github.com` | Base URL used to build clone URLs |
| `CODE_FACTORY_CORS_ORIGINS` | `http://localhost:5173` | Comma-separated allowed origins |
| `CODE_FACTORY_SECRET_KEY` | unset | Secret value masked in logs and settings output |

Phase 2 adds identity/session, token-encryption, Atlassian, GitHub, and LLM
keys. Phase 3 adds Workspace, Git CLI, clone-timeout, and clone-base keys.
Phase 4 adds `CODE_FACTORY_LLM_CAPABILITY_CHECK_ENABLED`,
`CODE_FACTORY_LLM_READINESS_REFRESH_SECONDS`, `CODE_FACTORY_LLM_CA_BUNDLE`,
`CODE_FACTORY_AGENTS_ROOT`, the Agent tool/context limits, and
`CODE_FACTORY_TOOL_COMMAND_ALLOWLIST`. Phase 5 adds no new configuration; the
14-day profile threshold and documented branch rule are fixed by the
architecture. Phase 6 adds `CODE_FACTORY_PLANNER_CONTEXT_MAX_CHARS` (default
`120000`). Phase 7 adds
`CODE_FACTORY_AGENT_WORKFLOW_MAX_REVIEW_ATTEMPTS` (default `5`, range 1–5) and
`CODE_FACTORY_AGENT_WORKFLOW_MAX_PLAN_REVISIONS` (default `2`, range 1–5).
Phase 8 adds `CODE_FACTORY_CONFIGURATION_REQUEST_TIMEOUT_SECONDS` (default
`1800`), `CODE_FACTORY_CONFIGURATION_MAX_VALUE_CHARS` (default `4096`), and
`CODE_FACTORY_CONFIGURATION_MAX_FIELDS` (default `50`). Phase 9 adds
`CODE_FACTORY_GIT_COMMIT_AUTHOR_NAME` / `..._EMAIL`, and
`CODE_FACTORY_JIRA_PUBLICATION_MAX_ATTEMPTS` (default `3`, range 1–5) with
`CODE_FACTORY_JIRA_PUBLICATION_RETRY_DELAYS_SECONDS` (default `2,4`). The full
commented inventory is in `backend/.env.example`.

Execution storage uses `storage/executions/`, `storage/history/`,
`storage/workspaces/`, `storage/worker/`, and `storage/locks/worker.lock`.
Phase 4 adds `storage/system/llm_readiness.json` (system readiness only, never
credentials) and `storage/runtime/<owner_hash>/<execution_id>/<run_id>.json`
(final agent results only, never prompts or tool transcripts). Phase 5 adds
`storage/init/<owner_hash>/<execution_id>.json` for the separate INIT
status/result. Phase 6 adds
`storage/plans/<owner_hash>/<execution_id>.json` for the current validated
Execution Plan (no plan-version history). Phase 7 adds
`storage/workflows/<owner_hash>/<execution_id>.json` for the current role-stage
record: reports, verdicts, review rounds, blocking findings, and the final
error. Phase 8 adds
`storage/configurations/<owner_hash>/<execution_id>/<request_id>.json` for
request metadata (target/template, field names, classification, status, applied
parameter names; never values). Phase 9 adds
`storage/publications/git/<execution_id>.json` and
`storage/publications/jira/<execution_id>.json` for the independent Git/Jira
publication records (SHAs, attempts, transition metadata, safe errors; never
credentials or secret values). Business logic depends on storage interfaces,
not this layout.
Workspace trees live under `workspace_root/<owner_hash>/<execution_id>/repo/`.
Cleanup never deletes active or pending Workspaces, and History survives
Workspace deletion.

## Phase 5 — branch selection and INIT

- The default branch is discovered from `git ls-remote --symref`; `main` and
  `develop` are never assumed.
- Existing remote branch names determine the convention; the documented default
  is `feature/<JIRA-KEY>-<slug>`. An existing branch containing the Jira key is
  reused. Otherwise the branch is created from the default branch with a
  create-only push; a creation race re-queries the remote and uses the branch
  that already exists. Task branches are never merged or rebased.
- INIT checks only the root `CODE_FACTORY.md` `Last Updated` date (>14 calendar
  days is stale). It regenerates the file deterministically from filenames and
  manifests, validates the format, and writes atomically. It does not commit.
- INIT failure fails the Execution with `init_failed` and prevents the Ticket
  Execution from starting. The same Workspace is handed off on success.
- See `docs/BRANCH_SELECTION.md` and `docs/PROJECT_PROFILE_FORMAT.md`.

## Phase 6 — Planner and Execution Plan

- Schema v1 defines the task identity, agents/order, dependencies, tools,
  inputs, outputs, handoffs, quality gates, task-specific stop conditions, and
  retry policies. Full contract: `docs/EXECUTION_PLAN_SCHEMA.md`.
- `PLANNER_AGENT` has no tools. It works from the task, the `CODE_FACTORY.md`
  profile, and the available-agent catalog.
- Runtime validates every referenced agent/tool, dependencies/cycles, handoffs,
  inputs/outputs and JSON schemas, quality gates, stop conditions, and retry
  policies; invalid plans are returned with structured errors.
- Planning retries at most 5 times with 2/4/8/16-second delays. Exhaustion fails
  the Execution (`plan_invalid`) and releases the Worker. No user approval is
  required for a valid plan.
- Only the Planner edits a plan. An agent may request a revision through
  Runtime; the requester cannot supply a replacement plan. The current plan is
  replaced in place with an incremented revision and change note.
- Phase 7 adds the engineering roles and the Runtime-owned workflow that
  consumes the plan.

## Phase 7 — engineering agents

- **Roles:** `ANALYST_AGENT`, `CODEBASE_ANALYST_AGENT`, `DEVELOPER_AGENT`,
  `TESTER_AGENT`, `REVIEWER_AGENT`, and conditional `E2E_TESTER_AGENT`, each a
  native `.claude/agents/*.md` definition. `PLANNER_AGENT` remains Phase 6.
- **Boundaries:** the Reviewer is read-only; Tester/E2E Tester may write only
  conventional test files through `write_test_file`; no role receives Git,
  Jira, Workspace, secrets, or privileged-persistence tools; no role commits,
  pushes, creates pull requests, or changes Jira.
- **Workflow:** agents run sequentially in plan order. Runtime supplies only
  explicit artifacts (task, plan step, profile, declared inputs, and relevant
  prior reports), validates the output envelope and plan-declared JSON output
  schemas, and enforces planner-assigned retry policies.
- **Review-Fix:** the initial Reviewer verdict is round 1; changes route
  Reviewer → Developer fix → Tester retest → E2E retest when planned → Reviewer
  recheck. A mandatory test/e2e failure reported by a completed Tester or E2E
  Tester also returns to the Developer through the same cycle. Five
  review/repair rounds total are allowed. Exhaustion fails with
  `review_attempts_exhausted` and preserves the remaining findings.
- **Gates and escalation:** blocking quality gates must pass before completion.
  An agent can only *request* a plan revision; Runtime routes it to the Planner,
  which alone edits the plan. Two revisions are allowed. The task block can
  never change.
- **Conditional E2E:** the E2E Tester runs only when the plan selects it.
- **Persistence/API:** final agent results at
  `storage/runtime/<owner_hash>/<execution_id>/<run_id>.json`; workflow result at
  `storage/workflows/<owner_hash>/<execution_id>.json`; `GET
  /api/executions/{id}/workflow`. Full contract: `docs/AGENT_WORKFLOW.md`.
- **Publication:** Phase 9 adds the Runtime commit/push and Jira publication
  after these gates. The workflow itself still never commits or transits Jira.

## Phase 8 — configuration and secrets

- **Agent tools:** `inspect_configuration` returns parameter names, types,
  presence, and templates but never secret values. `request_configuration`
  (Developer/Tester/E2E) blocks until an authorized user submits values; Runtime
  writes them and returns names/status only.
- **Write rules:** values are written atomically into the current Workspace, from
  an existing working file or a conventional template. If neither exists, the
  Execution fails with `configuration_unavailable`; no format is invented.
- **Secret handling:** secret-bearing files are untracked, written with POSIX
  `0600`, added to `.git/info/exclude`, and never returned to the model. A secret
  field targeting an already tracked file is rejected before writing. Ordinary
  non-secret configuration remains commit-eligible.
- **Redaction:** submitted secret values are registered with the shared redactor
  so later tool output is redacted. Request records, API responses, logs,
  diagnostics, History, and reports contain metadata only.
- **API:** `GET /api/executions/{id}/configuration` returns the server-rendered
  field descriptors (`text`, `number`, `checkbox`, or `password`);
  `POST /api/executions/{id}/configuration/{request_id}` accepts values and never
  echoes them. Both enforce session ownership; POST also requires CSRF/origin.
- **Lifecycle:** the Execution phase becomes `awaiting_configuration`; timeout
  fails with `configuration_timeout`, cancellation releases the tool, and
  restart recovery expires stale requests. Phase 9 publishes the Jira
  explanation and attempts On Hold for these failures.
- **Verification:** `backend/tests/test_configuration_canaries.py` checks a
  secret canary is absent from LLM messages, logs, reports, diagnostics, History,
  storage, API responses, `git diff`, and a real local commit tree. Full contract:
  `docs/CONFIGURATION_AND_SECRETS.md`.

## Phase 9 — Git and Jira publication

- **Git:** after every blocking gate passes, the Runtime inspects the Workspace,
  unstages and validates secret-bearing files, refuses a staged known secret,
  creates exactly one commit (including `CODE_FACTORY.md`), and pushes to the
  task branch. No per-agent commits, PRs, merge, rebase, or force push.
- **Retries:** five attempts total with 2/4/8/16-second delays; only transient
  network/unavailability errors retry. Auth failures and conflicts are
  non-retryable. Before retrying, Runtime inspects the remote SHA and reconciles
  an uncertain successful push by exact SHA or ancestry. Exhaustion fails the
  Execution while preserving the Workspace and local commit.
- **Jira:** after a verified push, Runtime comments as the authenticated user
  (summary, test results, branch, commit SHA) and discovers transition
  tools/IDs semantically from the MCP-advertised schemas, then transitions to
  Review where available. Configuration/requirement blockers comment and
  attempt On Hold; the Blocked state is never used.
- **Separation:** Git and Jira publication have separate durable states.
  Jira failure after push never rolls back Git; the Execution remains
  `Completed` with `jira_publication=failed` and
  `POST /api/executions/{id}/publication/jira/retry` retries only Jira.
- **Verification:** fake runners/adapters cover transient/permanent errors,
  uncertain push, idempotency, secret exclusion, dynamic transitions, Jira
  outage after push, and retry exhaustion; a real local bare-remote test verifies
  the commit/push path. Full contract: `docs/GIT_JIRA_PUBLICATION.md`.

Logs are emitted as single-line JSON. Sensitive keys and configured secret
values are redacted before output.

## Phase 10 — UI, History, and operational visibility

- **Session and readiness:** local sign-in/logout (open-source default, not
  SSO), server-side session restoration, and a readiness banner that disables
  new launches while the LLM is unavailable. History and Settings remain usable.
- **Launch:** Jira issue key/load, GitHub repository search or manual entry, and
  `POST /api/executions` with CSRF. A busy Worker is shown with the caller's
  current Jira issue and phase; launches are rejected and never queued.
- **Monitor:** separate Execution state, internal phase, and INIT badges;
  branch/base/commit/remote SHAs; planned and completed agent stages; stage
  summaries, final reports, structured results, review verdicts, test results,
  blocking findings, diagnostics, and History events.
- **Publication:** Git and Jira are separate panels with status, attempts,
  outcomes, computed delays, and next action. The Jira-only retry is offered
  only after a successful Push and a failed/partial Jira result.
- **Cancellation:** available only while the Execution is `Running`; the server
  enforces the same transition.
- **Configuration:** metadata-only request display; secret inputs are empty
  password fields, never pre-filled, and cleared after submission. Applied
  parameters and Git exclusion are shown without values.
- **History:** grouped by Jira ticket, numbered attempts, and full detail per
  attempt. History survives Workspace cleanup because it is sourced from
  Execution records and immutable History events.
- **Polling:** about two seconds; in-flight guard, AbortController cleanup, stale
  response checks, and a 401 returns the user to sign-in.
- **Accessibility:** keyboard-operable tabs, labelled inputs, `aria-live`
  notices, `progressbar` semantics, focus-visible outlines, and responsive
  single-column layout.
- **Tests:** 12 frontend tests plus 6 backend UI-contract tests. Contract and
  behavior details are in `docs/UI_AND_HISTORY.md`.

## Phase 11 — end-to-end validation, hardening, and release

- **Live pilot (2026-12-09):** Jira `CALC-4` → fresh Workspace → INIT → Analyst
  → Codebase Analyst → Planner → Developer → Tester → E2E Tester → Reviewer
  **approved** → one Runtime commit `6d47ef3…` → verified push → Jira comment →
  **In Review**. An independent clone of the published branch passed 73 tests;
  `main` stayed unchanged at `293993e…`.
- **Full workflow:** a consolidated test drives ticket launch → fresh Workspace
  → INIT → plan → engineering workflow → one Runtime commit → real push to a
  local bare remote → Jira comment/Review against a deterministic Jira double.
  An HTTP-level test covers sign-in → launch → monitor → publication → History.
- **Jira transitions:** dynamic listing via the primary tool or
  `discover`/`executeRead`; success prefers In Review → Done → other
  review-completion status; a bounded object-shape fallback handles the live
  server's `targetStatus`/`transition` contract.
- **Cancellation:** a mid-development cancellation preserves uncommitted
  Workspace files, never commits, and never publishes.
- **Authorization:** an AST matrix covers all 32 route functions; every
  protected route calls `require_session`, and every mutation except
  `local_login`/`logout` calls `require_csrf` and `check_origin`. A runtime
  matrix asserts `401` on every protected GET route, and cross-user
  configuration/publication access returns `404`.
- **Hardening:** symlink/traversal escapes are denied in tools; adversarial
  branch/repository inputs are rejected before Git; five concurrent launches
  admit exactly one; the Git token is absent from storage and Workspaces; the
  Git surface has no merge/rebase/PR operation and never uses a shell.
- **Dependencies:** `pip-audit` and `npm audit` found no known vulnerabilities.
- **Operations:** install, configuration, health, backup/restore, restart
  recovery, retention, incident actions, and upgrade steps are in
  `docs/OPERATIONS_RUNBOOK.md`. Accepted limitations and explicit non-goals are
  in `docs/KNOWN_LIMITATIONS.md`. The full matrix is in
  `PHASE_11_RELEASE_REPORT.md`.

## Development workflow

This project is implemented phase by phase from `ai-specs/`. Read
`ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` and the current phase instruction
before changing code. Every phase requires a plan, explicit approval, tests, and
a handover. `CLAUDE.md` summarizes the workflow and non-negotiable invariants.
