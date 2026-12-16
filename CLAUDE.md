# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Repository state

Code Factory is a complete MVP (Phases 0–11). A launch runs INIT → Planner → agent workflow → one Runtime commit → verified Push → Jira comment/Review, ending `Completed` or `Failed`, with Jira publication tracked and retryable separately. The UI provides local sign-in, readiness/LLM state, issue/repository selection, launch with busy-Worker rejection, live monitoring, separate Git/Jira publication panels, configuration forms with non-displayed secrets, and ticket-grouped History. The current tree contains **621 backend tests** under `backend/tests` and **11 frontend test files** under `frontend/src`. Living documentation is under `docs/` (`AGENT_WORKFLOW.md`, `OPERATIONS_RUNBOOK.md`, `KNOWN_LIMITATIONS.md`, `UI_AND_HISTORY.md`, and others).

Do not assume any code path, file, or command exists. Inspect the tree before referencing one.

## What Code Factory is

An autonomous corporate software engineering platform. A user selects a Jira issue and a GitHub repository; the system analyzes the issue, plans the work, selects specialist agents, implements and tests changes, publishes one Git commit to the task branch, and reports back in Jira. Users interact through a web UI and Jira workflow, not a free-form chat agent.

Tech stack: Python 3.13+ / FastAPI backend (managed with `uv`), React 19 + TypeScript + Vite 8 frontend (`oxlint`, `vitest`), filesystem/JSON persistence, a configurable OpenAI-compatible LLM endpoint (DeepSeek development default; self-hosted/corporate URL supported), Git CLI for local Git operations. Agent planning, tool access, workflow state, validation, and review cycles are managed by Code Factory's own Runtime — **LangChain and LangGraph are not used**. Ruff is configured for line length 100 with rules `E, F, I, UP, B`; pytest-asyncio runs in `auto` mode.

## Authoritative documents

Read in this order:
1. `README.md` — product overview, boundaries, local run instructions.
2. `docs/AGENT_WORKFLOW.md` — agent roles, tool policies, sequential workflow, Review-Fix cycle, quality gates, escalation, persistence.
3. `docs/KNOWN_LIMITATIONS.md` — MVP boundaries and deferred capabilities.
4. `docs/OPERATIONS_RUNBOOK.md` — configuration, live setup, troubleshooting, release/upgrade procedure.
5. `backend/README.md` and `frontend/README.md` — backend module boundaries and UI/local-dev notes.
6. Module-specific docs in `docs/` — branch selection, configuration and secrets, execution plan schema, Git/Jira publication, project profile format, tool permission matrix, UI and history, agent definition schema.

If a change would conflict with a non-negotiable architecture invariant below, **stop and ask**; never silently pick one.

## Development workflow

1. Inspect the repository and current Git status.
2. Read the relevant docs and code paths before proposing changes.
3. For non-trivial or architectural changes, present a concrete plan (files, commands, external side effects, test strategy) and wait for explicit user approval before changing files or running anything with side effects.
4. Run relevant tests and report the exact commands and actual output. Never claim tests passed unless executed.
5. Do not commit or push unless the user asks.

## Non-negotiable architecture invariants

Violating any of these is an architecture change requiring explicit approval:

- **Modular monolith**, one deployable app with explicit logical module boundaries. No separate queue service.
- **One global Worker.** At most one Ticket Execution runs instance-wide. If busy, reject the launch — do not create a queued record or a `Queued` state.
- **Exactly five execution states:** `Running`, `Completed`, `Failed`, `Cancelled`, `Interrupted`. INIT has its own separate status.
- **Fresh Workspace per Ticket Execution:** every attempt is a new ordinary `git clone` of the remote task branch. No `git worktree`, no reuse. Retries are new Executions with new IDs.
- **Runtime owns all System Operations:** Worker/lifecycle, Workspace management, secrets/config writes, Git commit & push, Jira publication/transitions, privileged persistence. Agents never commit, push, create PRs, or transition Jira.
- **Successful Push is the publication boundary:** never automatically revert a published commit; never auto-create PRs; never auto-merge/rebase in MVP.
- **Credential isolation:** secrets never enter LLM context, agent reports, logs, diagnostics, History, or Git. Persisted OAuth tokens must be encrypted at rest, never plaintext.
- **Storage behind interfaces:** business logic must not depend on the JSON file layout. Filesystem/JSON is MVP-only; a database may replace it later.
- **History survives Workspace deletion** (14-day cleanup for inactive Workspaces; never delete active/pending ones).
- **Stable user key:** the configured local user ID in open-source mode, or ISID from Corporate SSO in enterprise mode, for ownership, workspace hierarchy, history authorization, execution access control, and per-user token storage.
- **Dynamic agent selection:** Planner chooses agents from the Agent Registry per ticket; the plan is validated by Runtime before execution (max 5 attempts). Agents cannot add agents or change requirements.
- **Authorization enforced server-side** on every API touching executions, reports, artifacts, configuration, cancellation, or history — never rely on hidden UI controls.
- **Honest readiness:** the server runs with the LLM unavailable (UI/history usable, new launches disabled); no placeholder endpoint may claim an unimplemented feature works.
- **GitHub metadata is backend-only:** GitHub REST is the default; a self-hosted or hosted MCP server is an optional mode. Never expose either to agents as a Git-operation interface; local clone/branch/commit/push remain Git CLI System Operations.
- **LLM provider is configured, not hardcoded:** one OpenAI-compatible endpoint/model at a time; DeepSeek is the development default; no unconfigured providers.
- **Identity is pluggable:** local user is the open-source default; OIDC/SSO is an enterprise adapter. Never present local identity as SSO; readiness must report SSO/OIDC as not configured until implemented.

## System shape

Core logical modules: FastAPI API layer; Worker with atomic global lock; Agent Runtime; Agent Registry; Tool Registry; Project Profile Manager; Workspace Manager; Configuration Manager; Execution History; integration adapters (identity/SSO, Atlassian Remote MCP, GitHub OAuth + REST/MCP metadata, LLM provider); filesystem/JSON persistence adapters. See `backend/README.md` for the package-to-responsibility map.

MVP agent roles: Analyst, Codebase Analyst, Planner, Developer, Tester (read-only to production code), Reviewer (read-only), E2E Tester (conditional). Docs and DevOps agents are excluded. Agents receive minimal context (profile, plan details, prior reports) — never full conversation history or private reasoning.

Agent definitions use Claude Code's native format: Markdown with YAML frontmatter under `.claude/agents/`, loaded by the backend Agent Registry. **These files are product code, not just Claude Code configuration** — editing them changes shipped agent behavior, tool policies, and role contracts.

End-to-end target flow: Jira ticket → fresh Workspace → INIT if needed → Analysis → Plan → Development → Testing → Review → Runtime commit → Git push → Jira comment/status update.

Per-execution flow details:
- **Launch gate:** before claiming the Worker or creating any record, Runtime reads the Jira issue as the signed-in user. A ticket in `In Review` or `Done` (configurable via `CODE_FACTORY_JIRA_NON_LAUNCHABLE_STATUSES`) is rejected with `jira_status_not_launchable`; an unreadable status fails closed (`jira_not_connected`/`jira_status_unavailable`). The task text always comes from the Jira ticket itself — summary, type/priority/status, and description are composed by the Runtime; the request's optional summary is ignored, and an issue with no text fails with `jira_issue_text_unavailable`.
- **Task branch selection:** discover the actual default branch from the remote (`git ls-remote --symref`), derive the task branch from the Jira key/title and existing branch conventions (documented default `feature/<JIRA-KEY>-<slug>`), reuse an existing branch containing the key, or create it from the default with a create-only push. A creation race re-queries and uses the branch that already exists; never merge/rebase a task branch. `source_branch` is an optional explicit override.
- **INIT** is separate but, when auto-triggered at launch, runs in the same new Workspace and hands it to the Ticket Execution. It fully regenerates root `CODE_FACTORY.md`; staleness is determined solely by the file's `Last Updated` date (>14 days); invalid/future dates are treated as stale. INIT has its own persisted status/result, validates the format, writes atomically, and does not commit. Failure fails the Execution (`init_failed`) and prevents the Ticket Execution.
- **Planner:** every API launch then generates a schema-v1 Execution Plan from the task, `CODE_FACTORY.md`, and the available-agent catalog. Runtime validates agents/tools, dependencies/cycles, handoffs, inputs/outputs and JSON schemas, gates, stop conditions, and retry policies. Invalid plans retry up to 5 attempts with 2/4/8/16-second delays; exhaustion fails the Execution (`plan_invalid`). Only the Planner edits a plan; an agent may request a revision with a reason, and Runtime validates it before replacement. Role ordering invariants (Analyst/Codebase Analyst before Developer, Developer before Tester/E2E/Reviewer, Tester before Reviewer, and the Reviewer→Developer handoff) are validated with the plan.
- **Engineering workflow:** Runtime executes the validated plan through the registered MVP roles (`ANALYST_AGENT`, `CODEBASE_ANALYST_AGENT`, `DEVELOPER_AGENT`, `TESTER_AGENT`, `REVIEWER_AGENT`, conditional `E2E_TESTER_AGENT`). Agents run sequentially in plan order with explicit artifacts only (no conversation history). The Reviewer is read-only; Tester/E2E Tester may write only conventional test files via `write_test_file`. The Review-Fix cycle allows five review/repair rounds total (initial review plus rechecks), with Developer fix, Tester retest, and E2E retest when planned between verdicts; a mandatory test failure reported by a completed Tester/E2E Tester returns to the Developer through the same cycle, and exhaustion fails with `review_attempts_exhausted`. Blocking quality gates must pass before completion. An agent can only request a plan revision; Runtime routes it to the Planner (at most two revisions), and the task block can never change. Reports/results persist in the Agent Run Store and the workflow store; `GET /api/executions/{id}/workflow` exposes the owner-authorized workflow record.
- **Configuration and secrets:** Developer/Tester/E2E may call `request_configuration`, which blocks while Runtime stores a metadata-only pending request and the Execution phase becomes `awaiting_configuration`. An authorized owner submits values through the configuration API; the Backend writes them atomically into an existing config file or a template-derived working file. Secret-bearing files must be untracked, are written `0600` on POSIX, added to `.git/info/exclude`, and never returned to the model. If no working file or template exists, the Execution fails with `configuration_unavailable`; no format is invented. Submitted secrets are added to the shared redactor. Live Jira On Hold publication is wired through the notifier hook.
- **Tool Calling** is split into Agent Tools (coarse-grained, per-agent allowlists, validated by Runtime) and System Operations (Runtime-only, inaccessible to agents). The LLM never executes operations directly.
- **Publication:** after all gates pass, Runtime inspects the Workspace, unstages/validates secret files and known secret values, creates one common commit (including `CODE_FACTORY.md`), and pushes it. No per-agent commits, PRs, merge, rebase, or force push. The final commit SHA, remote SHA, branch, attempts, and result are persisted in a separate Git publication record.
- **Push retries:** 5 attempts total, delays 2/4/8/16s, transient errors only. Auth failures and Git conflicts are not retried; before retries inspect the remote branch and reconcile an uncertain push by exact SHA or ancestry. Exhaustion fails the Execution while preserving the Workspace and local commit.
- **Jira publication** is separate from Git publication and retryable: comment as the authenticated user, discover transition tools/IDs semantically from advertised MCP schemas (never hardcode IDs/statuses), and never treat a write tool as a transition lister. The success path prefers **In Review**, then **Done**, then another review-completion status (QA/verification), and records `transition unavailable` when none fits; blockers attempt On Hold only, never Blocked. When the primary tool list has no transition lister, use the discover/executeRead operation path; the live server's object-shape transition contract is handled by a bounded `targetStatus`/`transition` fallback. Jira failure never rolls back Git; the Execution still reaches `Completed` with a separate Jira status and a safe retry (`POST /api/executions/{id}/publication/jira/retry`) that does not rerun development and may re-evaluate an unavailable transition.

## Integrations and PoCs

Reimplement integration behavior in Python; do not mechanically port the Java PoCs. Preserve verified protocol behavior:

- **Identity:** pluggable `IdentityProvider`. The open-source/self-hosted default is a configured local user (`CODE_FACTORY_LOCAL_USER_ID`, default `local-user`) with hardened server-side sessions. OIDC/Corporate SSO (server-side client authentication, configurable user-key claim such as `isid`) is an enterprise adapter deferred until implemented; never present local identity as SSO.
- **Atlassian/Jira:** per-user OAuth 2.1/PKCE (DCR and metadata discovery), Atlassian Remote MCP, token refresh, issue read and comment write; site URL and MCP endpoint share configuration. Comment listing and transitions only after confirming live tool contracts/scopes. Never hardcode tool or transition IDs.
- **GitHub:** per-user OAuth. Open-source default is a **GitHub OAuth App** with `read:user` + `public_repo`; private-repository users grant `repo`, and a GitHub App with selected repositories is an optional enterprise replacement. The GitHub PoC is **JGit + OAuth, not MCP** — do not describe it as MCP. Repository/default-branch metadata is read through a **backend-only GitHub REST adapter** by default; a self-hosted or hosted MCP adapter is optional (`CODE_FACTORY_GITHUB_METADATA_MODE`). Use Git CLI for local clone/branch/commit/push. Neither metadata adapter is exposed to agents as a Git interface. No PR creation in MVP.
- **LLM:** one configured OpenAI-compatible endpoint/model at a time. DeepSeek is the development default; base URL/model/credentials are configurable for a self-hosted or corporate endpoint. No unconfigured providers. Startup capability check must verify reachability and native Tool Calling without fabricating success.

## Commands

CI (`.github/workflows/ci.yml`) runs on `develop`, `main`, and `create-initial-code`: backend `uv sync --locked`, `uv run ruff check src tests`, `uv run ruff format --check src tests`, `uv run pytest`; frontend `npm ci`, `npm run lint`, `npm run typecheck`, `npm test -- --run`, `npm run build`. Match these before pushing.

Backend (Windows/PowerShell):

```powershell
cd backend
uv sync
Copy-Item .env.example .env
# Generate a token-encryption key for CODE_FACTORY_TOKEN_ENCRYPTION_KEY in .env:
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
uv run uvicorn --factory code_factory.main:create_app --reload --reload-dir src --port 8000

# Lint / format / test (CI scope)
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest

# Single test or focused suite
uv run pytest tests/test_config.py::test_invalid_log_level_is_rejected -q
uv run pytest tests/test_agent_roles.py tests/test_workflow_service.py -q

# Optional checks
uv run --with pip-audit pip-audit
# Live capability probe (fixed probe text only; never prints the key)
uv run python scripts/llm_capability_probe.py
```

Frontend:

```powershell
cd frontend
npm install
npm run dev        # http://localhost:5173 — use localhost, not 127.0.0.1 (session cookie must match OAuth callback host http://localhost:8000)
npm run lint       # oxlint
npm run typecheck
npm test -- --run
npm test -- --run src/App.test.tsx   # single test file
npm run build
npm audit --audit-level=low
```

Local setup details and provider configuration are in `docs/OPERATIONS_RUNBOOK.md`. Use `localhost:5173` (Vite proxies `/api` to `http://127.0.0.1:8000`); requests to `127.0.0.1:5173` are redirected so the session cookie host matches the OAuth callback.

## Git conventions

- The repository's default/integration branch is `develop`; `main` also exists. Base new work on `develop` unless the user says otherwise.
- Remote: `origin` → `https://github.com/Garmoska/coding-factory.git`.
- Do not commit secrets, `.env` values, tokens, private keys, virtual environments, `node_modules`, caches, or build artifacts.
