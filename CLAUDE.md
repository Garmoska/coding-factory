# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Repository state

Code Factory is currently **greenfield**. The repository contains only documentation (`README.md`, `ai-specs/`) plus `.gitignore` and IntelliJ metadata — there is no application code, build tooling, or test suite yet. Phase 0 is complete and accepted; Phase 1 (application foundation) is the next step and has not begun.

Do not assume any code path, file, or command exists. Inspect the tree before referencing one.

## What Code Factory is

An autonomous corporate software engineering platform. A user selects a Jira issue and a GitHub repository; the system analyzes the issue, plans the work, selects specialist agents, implements and tests changes, publishes one Git commit to the task branch, and reports back in Jira. Users interact through a web UI and Jira workflow, not a free-form chat agent.

Tech stack: Python/FastAPI backend, React + TypeScript + Vite frontend, filesystem/JSON persistence, one internal corporate LLM endpoint, Git CLI for local Git operations.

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
- **ISID is the stable user key** (from Corporate SSO userinfo) for ownership, workspace hierarchy, history authorization, and execution access control.
- **Dynamic agent selection:** Planner chooses agents from the Agent Registry per ticket; the plan is validated by Runtime before execution (max 5 attempts). Agents cannot add agents or change requirements.
- **Authorization enforced server-side** on every API touching executions, reports, artifacts, configuration, cancellation, or history — never rely on hidden UI controls.
- **Honest readiness:** the server runs with the LLM unavailable (UI/history usable, new launches disabled); no placeholder endpoint may claim an unimplemented feature works.

## System shape

Core logical modules (master architecture §6): FastAPI API layer; Worker with atomic global lock; Agent Runtime; Agent Registry; Tool Registry; Project Profile Manager; Workspace Manager; Configuration Manager; Execution History; integration adapters (SSO, Jira/Atlassian, GitHub, corporate LLM); filesystem/JSON persistence adapters.

MVP agent roles (§10): Analyst, Codebase Analyst, Planner, Developer, Tester (read-only to production code), Reviewer (read-only), E2E Tester (conditional). Docs and DevOps agents are excluded. Agents receive minimal context (profile, plan details, prior reports) — never full conversation history or private reasoning. Agent definitions use Claude Code's native format: Markdown with YAML frontmatter under `.claude/agents/`, loaded by the Agent Registry.

End-to-end target flow (§23): Jira ticket → fresh Workspace → INIT if needed → Analysis → Plan → Development → Testing → Review → Runtime commit → Git push → Jira comment/status update.

Per-execution flow details:
- **INIT** is separate but, when auto-triggered at launch, runs in the same new Workspace and hands it to the Ticket Execution. It fully regenerates root `CODE_FACTORY.md`; staleness is determined solely by the file's `Last Updated` date (>14 days). INIT does not commit.
- **Tool Calling** is split into Agent Tools (coarse-grained, per-agent allowlists, validated by Runtime) and System Operations (Runtime-only, inaccessible to agents). The LLM never executes operations directly.
- **Push retries:** 5 attempts total, delays 2/4/8/16s, transient errors only. Auth failures and Git conflicts are not retried; reconcile uncertain pushes by remote SHA.
- **Jira publication** is separate from Git publication and retryable: comment as the authenticated user, discover transitions semantically (never hardcode IDs), transition to Review/On Hold where available. Jira failure never rolls back Git.

## Integrations and PoCs

Reimplement integration behavior in Python; do not mechanically port the Java PoCs. Preserve verified protocol behavior:

- **Corporate SSO:** OAuth2 Authorization Code, server-side client authentication, `isid` from userinfo, hardened server-side sessions/cookies (the PoC's in-memory sessions and cookie defaults are unsafe).
- **Atlassian/Jira:** per-user OAuth 2.1/PKCE, token refresh, issue read and comment write; comment listing and transitions only after confirming API contracts/scopes. Never hardcode transition IDs.
- **GitHub:** per-user OAuth with least-privilege scopes. The PoC is **JGit + OAuth, not MCP** — do not describe it as MCP. Use GitHub API for repository/default-branch metadata; use Git CLI for local clone/branch/commit/push. No PR creation in MVP.
- **LLM:** one configured internal corporate endpoint only; no external vendor models. Startup capability check must verify reachability and native Tool Calling without fabricating success.

## Commands

There is no build, lint, test, or run tooling committed yet, so there are no project commands to document. Phase 1 establishes the FastAPI backend, React/Vite frontend, configuration loading, logging, health endpoints, and unit-test infrastructure.

When Phase 1 lands — and at every later phase — replace this section with the verified commands actually used: install/setup, backend run, frontend dev server, full test suites, a single backend test, a single frontend test, lint, and type checks. Use the exact commands from the phase handover; do not invent them.

## Git conventions

- The repository's default/integration branch is `develop`; `main` also exists. Base new work on `develop` unless the user says otherwise.
- Remote: `origin` → `https://github.com/Garmoska/coding-factory.git`.
- Do not commit secrets, `.env` values, tokens, private keys, virtual environments, `node_modules`, caches, or build artifacts.

## Handover rules

Each phase ends with a portable handover suitable for transfer to a separate architecture-review machine: `PHASE_HANDOVER.md`, the phase implementation report, exact test/build/lint commands and actual results, Git diff/stat, relevant changed sources/config, known issues/risks/deviations, repository commit SHA, and current branch. Include a ZIP that excludes secrets, tokens, `.env` files, virtual environments, `node_modules`, caches, and build output. Do not claim files were transferred to another machine — provide the archive for the user to transfer.
