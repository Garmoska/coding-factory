# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Repository state

Phases 0–3 are complete and accepted as implementation baselines. Phase 4 (LLM capability, Tool Registry, Agent Registry, and sequential Runtime foundation) is implemented and locally verified, including a live DeepSeek capability probe on 2026-12-08. Phase 5 (task branch selection and INIT) is implemented and locally verified. Phase 6 (Planner and Execution Plan) is implemented and locally verified. Phase 7 (engineering agents, role policies, workflow, Review-Fix loop, gates, and workflow persistence) is implemented and locally verified. Phase 8 (configuration requests, secret classification, Backend-only writes, redaction, and Git exclusion) is implemented and locally verified. Phase 9 (Runtime-owned common commit/push and independent, retryable Jira publication) is implemented and locally verified. Phase 10 (UI, History, and operational visibility) is implemented and locally verified. Phase 11 (end-to-end validation, hardening, and MVP release) is complete and locally verified with **555 backend tests** and 12 frontend tests, including a **live end-to-end pilot on Jira CALC-4**: the Reviewer approved, Runtime published one commit, and Jira received the comment and the In Review transition. It fixed the mandatory-test return-to-Developer defect and closed an integration origin-check gap. Phases 8–11 are committed as `a3830eb`; the 14 live-pilot hardening files remain in the working tree. Its handover awaits review. A launch runs INIT → Planner → agent workflow → one Runtime commit → verified Push → Jira comment/Review, ending `Completed` or `Failed`, with Jira publication tracked and retryable separately. The UI provides local sign-in, readiness/LLM state, issue/repository selection, launch with busy-Worker rejection, live monitoring, separate Git/Jira publication panels, configuration forms with non-displayed secrets, and ticket-grouped History. The repository contains the Phase 1–11 backend/frontend implementation plus documentation, the operations runbook, and the known-limitations register.

Do not assume any code path, file, or command exists. Inspect the tree before referencing one.

## What Code Factory is

An autonomous corporate software engineering platform. A user selects a Jira issue and a GitHub repository; the system analyzes the issue, plans the work, selects specialist agents, implements and tests changes, publishes one Git commit to the task branch, and reports back in Jira. Users interact through a web UI and Jira workflow, not a free-form chat agent.

Tech stack: Python/FastAPI backend, React + TypeScript + Vite frontend, filesystem/JSON persistence, a configurable OpenAI-compatible LLM endpoint (DeepSeek development default; self-hosted/corporate URL supported), Git CLI for local Git operations.

## Authoritative documents

`ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` is the **authoritative development bible** — it overrides generic preferences and all phase instructions. If an implementation instruction conflicts with it, **stop and ask**; never silently pick one.

Read in this order:
1. `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` — complete architecture and non-negotiable boundaries.
2. `ai-specs/PHASE_0_DECISIONS_AND_FINDINGS.md` — accepted findings and explicit user decisions.
3. `ai-specs/PHASE_<N>_*.md` — the current phase's instruction only.
4. `ai-specs/README_START_HERE.md` — package overview and transfer workflow.
5. `ai-specs/CLAUDE_GLOBAL_INSTRUCTIONS.md` — persistent engineering rules (referenced below).

## Development workflow (mandatory)

This project is delivered one phase at a time, each with explicit user/reviewer approval:

1. Inspect the repository and current Git status.
2. Read the master architecture, the current phase instruction, and the prior phase handover.
3. Present a concrete plan: proposed files/directories, dependencies, exact commands, external side effects, and test strategy.
4. **Wait for explicit user approval** before changing files or running anything with side effects.
5. Implement only the approved phase scope.
6. Run the relevant tests and report the exact commands and actual output. Never claim tests passed unless executed.
7. Produce the required handover (`PHASE_HANDOVER.md`, `PHASE_<N>_IMPLEMENTATION_REPORT.md`, test results, Git diff/stat, changed sources, known issues, and a portable ZIP).
8. **Stop.** Never start the next phase automatically.

Approval in one phase does not carry into the next.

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

Core logical modules (master architecture §6): FastAPI API layer; Worker with atomic global lock; Agent Runtime; Agent Registry; Tool Registry; Project Profile Manager; Workspace Manager; Configuration Manager; Execution History; integration adapters (identity/SSO, Atlassian Remote MCP, GitHub OAuth + REST/MCP metadata, LLM provider); filesystem/JSON persistence adapters.

MVP agent roles (§10): Analyst, Codebase Analyst, Planner, Developer, Tester (read-only to production code), Reviewer (read-only), E2E Tester (conditional). Docs and DevOps agents are excluded. Agents receive minimal context (profile, plan details, prior reports) — never full conversation history or private reasoning. Agent definitions use Claude Code's native format: Markdown with YAML frontmatter under `.claude/agents/`, loaded by the Agent Registry.

End-to-end target flow (§23): Jira ticket → fresh Workspace → INIT if needed → Analysis → Plan → Development → Testing → Review → Runtime commit → Git push → Jira comment/status update.

Per-execution flow details:
- **Launch gate:** before claiming the Worker or creating any record, Runtime reads the Jira issue as the signed-in user. A ticket in `In Review` or `Done` (configurable via `CODE_FACTORY_JIRA_NON_LAUNCHABLE_STATUSES`) is rejected with `jira_status_not_launchable`; an unreadable status fails closed (`jira_not_connected`/`jira_status_unavailable`). The task text always comes from the Jira ticket itself — summary, type/priority/status, and description are composed by the Runtime; the request's optional summary is ignored, and an issue with no text fails with `jira_issue_text_unavailable`.
- **Task branch selection:** discover the actual default branch from the remote (`git ls-remote --symref`), derive the task branch from the Jira key/title and existing branch conventions (documented default `feature/<JIRA-KEY>-<slug>`), reuse an existing branch containing the key, or create it from the default with a create-only push. A creation race re-queries and uses the branch that already exists; never merge/rebase a task branch. `source_branch` is an optional explicit override.
- **INIT** is separate but, when auto-triggered at launch, runs in the same new Workspace and hands it to the Ticket Execution. It fully regenerates root `CODE_FACTORY.md`; staleness is determined solely by the file's `Last Updated` date (>14 days); invalid/future dates are treated as stale. INIT has its own persisted status/result, validates the format, writes atomically, and does not commit. Failure fails the Execution (`init_failed`) and prevents the Ticket Execution.
- **Planner:** every API launch then generates a schema-v1 Execution Plan from the task, `CODE_FACTORY.md`, and the available-agent catalog. Runtime validates agents/tools, dependencies/cycles, handoffs, inputs/outputs and JSON schemas, gates, stop conditions, and retry policies. Invalid plans retry up to 5 attempts with 2/4/8/16-second delays; exhaustion fails the Execution (`plan_invalid`). Only the Planner edits a plan; an agent may request a revision with a reason, and Runtime validates it before replacement. The Phase 7 role ordering invariants (Analyst/Codebase Analyst before Developer, Developer before Tester/E2E/Reviewer, Tester before Reviewer, and the Reviewer→Developer handoff) are validated with the plan.
- **Engineering workflow:** Runtime executes the validated plan through the registered MVP roles (`ANALYST_AGENT`, `CODEBASE_ANALYST_AGENT`, `DEVELOPER_AGENT`, `TESTER_AGENT`, `REVIEWER_AGENT`, conditional `E2E_TESTER_AGENT`). Agents run sequentially in plan order with explicit artifacts only (no conversation history). The Reviewer is read-only; Tester/E2E Tester may write only conventional test files via `write_test_file`. The Review-Fix cycle allows five review/repair rounds total (initial review plus rechecks), with Developer fix, Tester retest, and E2E retest when planned between verdicts; a mandatory test failure reported by a completed Tester/E2E Tester returns to the Developer through the same cycle, and exhaustion fails with `review_attempts_exhausted`. Blocking quality gates must pass before completion. An agent can only request a plan revision; Runtime routes it to the Planner (at most two revisions), and the task block can never change. Reports/results persist in the Agent Run Store and the workflow store; `GET /api/executions/{id}/workflow` exposes the owner-authorized workflow record.
- **Configuration and secrets:** Developer/Tester/E2E may call `request_configuration`, which blocks while Runtime stores a metadata-only pending request and the Execution phase becomes `awaiting_configuration`. An authorized owner submits values through the configuration API; the Backend writes them atomically into an existing config file or a template-derived working file. Secret-bearing files must be untracked, are written `0600` on POSIX, added to `.git/info/exclude`, and never returned to the model. If no working file or template exists, the Execution fails with `configuration_unavailable`; no format is invented. Submitted secrets are added to the shared redactor. Live Jira On Hold publication is wired through a Phase 9 notifier hook.
- **Tool Calling** is split into Agent Tools (coarse-grained, per-agent allowlists, validated by Runtime) and System Operations (Runtime-only, inaccessible to agents). The LLM never executes operations directly.
- **Publication (Phase 9):** after all gates pass, Runtime inspects the Workspace, unstages/validates secret files and known secret values, creates one common commit (including `CODE_FACTORY.md`), and pushes it. No per-agent commits, PRs, merge, rebase, or force push. The final commit SHA, remote SHA, branch, attempts, and result are persisted in a separate Git publication record.
- **Push retries:** 5 attempts total, delays 2/4/8/16s, transient errors only. Auth failures and Git conflicts are not retried; before retries inspect the remote branch and reconcile an uncertain push by exact SHA or ancestry. Exhaustion fails the Execution while preserving the Workspace and local commit.
- **Jira publication** is separate from Git publication and retryable: comment as the authenticated user, discover transition tools/IDs semantically from advertised MCP schemas (never hardcode IDs/statuses), and never treat a write tool as a transition lister. The success path prefers **In Review**, then **Done**, then another review-completion status (QA/verification), and records `transition unavailable` when none fits; blockers attempt On Hold only, never Blocked. When the primary tool list has no transition lister, use the discover/executeRead operation path; the live server's object-shape transition contract is handled by a bounded `targetStatus`/`transition` fallback. Jira failure never rolls back Git; the Execution still reaches `Completed` with a separate Jira status and a safe retry (`POST /api/executions/{id}/publication/jira/retry`) that does not rerun development and may re-evaluate an unavailable transition.

## Integrations and PoCs

Reimplement integration behavior in Python; do not mechanically port the Java PoCs. Preserve verified protocol behavior:

- **Identity:** pluggable `IdentityProvider`. The open-source/self-hosted default is a configured local user (`CODE_FACTORY_LOCAL_USER_ID`, default `local-user`) with hardened server-side sessions. OIDC/Corporate SSO (server-side client authentication, configurable user-key claim such as `isid`) is an enterprise adapter deferred until implemented; never present local identity as SSO.
- **Atlassian/Jira:** per-user OAuth 2.1/PKCE (DCR and metadata discovery), Atlassian Remote MCP, token refresh, issue read and comment write; site URL and MCP endpoint share configuration. Comment listing and transitions only after confirming live tool contracts/scopes. Never hardcode tool or transition IDs.
- **GitHub:** per-user OAuth. Open-source default is a **GitHub OAuth App** with `read:user` + `public_repo`; private-repository users grant `repo`, and a GitHub App with selected repositories is an optional enterprise replacement. The GitHub PoC is **JGit + OAuth, not MCP** — do not describe it as MCP. Repository/default-branch metadata is read through a **backend-only GitHub REST adapter** by default; a self-hosted or hosted MCP adapter is optional (`CODE_FACTORY_GITHUB_METADATA_MODE`). Use Git CLI for local clone/branch/commit/push. Neither metadata adapter is exposed to agents as a Git interface. No PR creation in MVP.
- **LLM:** one configured OpenAI-compatible endpoint/model at a time. DeepSeek is the development default; base URL/model/credentials are configurable for a self-hosted or corporate endpoint. No unconfigured providers. Startup capability check must verify reachability and native Tool Calling without fabricating success.

## Commands

Verified Phase 1–6 commands (Windows/PowerShell; see `PHASE_HANDOVER.md`):

Backend:

```powershell
cd backend
uv sync
uv run uvicorn --factory code_factory.main:create_app --reload --reload-dir src --port 8000
uv run ruff check src tests scripts
uv run ruff format --check src tests
uv run pytest -o addopts="" --tb=short -q
uv run pytest -o addopts="" tests/test_agent_runtime.py tests/test_tool_registry.py -q
uv run pytest tests/test_phase5_integration.py
uv run pytest tests/test_branch_selection.py tests/test_project_profile.py
uv run pytest tests/test_plan_schema.py tests/test_planner_service.py tests/test_phase6_integration.py
uv run pytest tests/test_agent_roles.py tests/test_workflow_service.py tests/test_workflow_integration.py
uv run pytest tests/test_configuration_secrets.py tests/test_configuration_service.py tests/test_configuration_tools.py
uv run pytest tests/test_configuration_routes.py tests/test_configuration_canaries.py tests/test_configuration_integration.py
uv run pytest tests/test_publication_git.py tests/test_publication_git_integration.py
uv run pytest tests/test_publication_jira.py tests/test_publication_service.py tests/test_publication_routes.py
uv run pytest tests/test_phase10_ui_contracts.py
uv run pytest tests/test_phase11_e2e_release.py tests/test_phase11_hardening.py
uv run --with pip-audit pip-audit
uv run pytest tests/test_atlassian_adapter.py
uv run pytest tests/test_config.py::test_invalid_log_level_is_rejected
# Live capability probe (approved; fixed probe text only, never prints the key)
uv run python scripts/llm_capability_probe.py
```

Frontend:

```powershell
cd frontend
npm install
npm run dev
npm run lint
npm run typecheck
npm test -- --run
npm test -- --run src/App.test.tsx
npm test -- --run src/features/monitor/ConfigurationPanel.test.tsx
npm test -- --run src/features/monitor/PublicationPanel.test.tsx
npm test -- --run src/hooks/usePolling.test.tsx
npm run build
npm audit --audit-level=low
```

Phase 10 verified results (2026-12-08): backend `ruff check` and
`ruff format --check` clean; `tests/test_phase10_ui_contracts.py` 6 passed;
full backend suite 506 passed in 39.68 s; frontend `lint` and `typecheck`
clean; 4 test files / 12 tests passed in 1.79 s; production build succeeded
(31 modules; 273.59 kB JS, 81.52 kB gzip). No live LLM/Jira/GitHub/push call was
made. See `PHASE_10_IMPLEMENTATION_REPORT.md` and `docs/UI_AND_HISTORY.md`.

Phase 11 verified results (2026-12-09): backend `ruff check` and
`ruff format --check` clean; full backend suite **555 passed in 48.37 s**
(Phase 11 E2E, hardening, and live-pilot regression tests); `pip-audit` found
no known vulnerabilities; frontend `lint`, `typecheck`, 4 files / 12 tests, and
the production build all clean; `npm audit` found 0 vulnerabilities.

Live pilot (2026-12-09): Execution `a5719a49-8da2-4859-a4c8-1180b1c715aa`
completed on `CALC-4`; commit `6d47ef3b7e35a3fb66373acaa56a415d02b07b20`
published to `feature/CALC-4-initialize-calculator-web-application`; an
independent clone passed 73 tests; one Jira comment posted; the In Review
transition applied. Pilot settings: command allowlist `python;pytest;uv;pip`,
60 tool rounds, 120 s tool timeout, 5 LLM retries, `LLM_MAX_TOKENS=8192`.
See `PHASE_11_RELEASE_REPORT.md` §10, `docs/OPERATIONS_RUNBOOK.md`, and
`docs/KNOWN_LIMITATIONS.md`.

Update this section with the exact commands and results from each phase handover.

## Git conventions

- The repository's default/integration branch is `develop`; `main` also exists. Base new work on `develop` unless the user says otherwise.
- Remote: `origin` → `https://github.com/Garmoska/coding-factory.git`.
- Do not commit secrets, `.env` values, tokens, private keys, virtual environments, `node_modules`, caches, or build artifacts.

## Handover rules

Each phase ends with a portable handover suitable for transfer to a separate architecture-review machine: `PHASE_HANDOVER.md`, the phase implementation report, exact test/build/lint commands and actual results, Git diff/stat, relevant changed sources/config, known issues/risks/deviations, repository commit SHA, and current branch. Include a ZIP that excludes secrets, tokens, `.env` files, virtual environments, `node_modules`, caches, and build output. Do not claim files were transferred to another machine — provide the archive for the user to transfer.
