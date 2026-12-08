# Phase 5 Handover — Project Intelligence and INIT

**Phase:** 5 — Project Intelligence and INIT
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `bcde1cf` ("phase 4 completed")
**Phase 5 commit:** none (working tree uncommitted; no commit was explicitly
authorized)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` §8–§9 and
`ai-specs/PHASE_5_PROJECT_PROFILE_INIT.md`

## Status

Phase 5 is complete and locally verified. A launch now discovers the actual
default branch, selects or creates the task branch, provisions the fresh
Workspace on that branch, and runs INIT before the Ticket Execution handoff.
INIT has its own persisted status/result and never creates a commit. The
backend suite passes 315 tests, including 6 real isolated local-Git integration
tests. No live GitHub, Jira, GitHub API, or LLM call was made. Phase 6 has not
started.

Detailed design, decisions, and evidence are in
`PHASE_5_IMPLEMENTATION_REPORT.md`.

## Delivered

- **Default branch discovery:** `git ls-remote --symref`; `main`/`develop` are
  never assumed.
- **Branch convention and naming:** existing heads determine the prefix/key
  shape; documented default `feature/<JIRA-KEY>-<slug>`; existing key-bearing
  branches are reused; ambiguous cases fail instead of guessing.
- **Create-only task branch:** when absent, the default branch is cloned and the
  task branch is created with
  `git push --force-with-lease=refs/heads/<task>: ...`. A race re-queries the
  remote, fetches, and checks out the branch that already exists. Existing
  branches are never moved, merged, or rebased.
- **INIT:** root `CODE_FACTORY.md`; freshness only from `Last Updated` (>14
  calendar days stale; 14 fresh); missing/invalid/future dates regenerate; full
  regeneration; format validation; atomic write; no commit.
- **Separate INIT operation:** `not_required` / `running` / `completed` /
  `failed` / `cancelled`, persisted under
  `storage/init/<owner_hash>/<execution_id>.json` and exposed at
  `GET /api/executions/{id}/init`.
- **Failure behavior:** INIT failure fails the Execution with `init_failed`,
  releases the Worker, preserves the Workspace and diagnostics, and does not
  start the Ticket Execution. Retry is a new Execution with a fresh clone.
- **Handoff:** the same Workspace path and task branch proceed to
  `ticket_execution_ready`; Phase 6 continues from there.
- **API:** `source_branch` is now optional (explicit override);
  `jira_issue_summary` supplies the slug. Execution responses add
  `default_branch`, `task_branch`, `base_branch`, `branch_created`, `init_id`,
  and `init_status`.
- **Windows long paths:** `-c core.longpaths=true` is applied to every Git
  invocation, not only clone.

## Exact commands and actual results

```powershell
cd backend
uv run ruff check src tests scripts
# All checks passed!

uv run ruff format --check src tests
# 113 files already formatted

uv run pytest -o addopts="" --tb=short -q tests/test_branch_selection.py tests/test_project_profile.py tests/test_phase5_integration.py
# 53 passed in 7.61s

uv run pytest -o addopts="" --tb=short -q
# 315 passed in 24.86s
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

Tracked changes against base `bcde1cf`: **15 files changed, 1041 insertions, 99
deletions**. New untracked files: **11** (5 source modules, 3 test files, 2
format/decision docs, plus this handover and the implementation report in the
package).

New backend modules:

```text
backend/src/code_factory/project_profile/{__init__,analyzer,profile,service,store}.py
backend/src/code_factory/workspace/branches.py
```

New tests:

```text
backend/tests/test_branch_selection.py
backend/tests/test_project_profile.py
backend/tests/test_phase5_integration.py
```

New documents:

```text
docs/BRANCH_SELECTION.md
docs/PROJECT_PROFILE_FORMAT.md
PHASE_5_IMPLEMENTATION_REPORT.md
```

Modified: `CLAUDE.md`, `README.md`, `backend/README.md`,
`api/routes/executions.py`, `execution/{models,naming,service}.py`, `main.py`,
`workspace/{__init__,git,manager}.py`, and the affected
`backend/tests/{fakes,test_execution_routes,test_execution_service,test_workspace_manager}.py`.

## Dependency and configuration inventory

No new dependencies and no new configuration keys. New storage:
`storage/init/<owner_hash>/<execution_id>.json` behind the `InitStore`
interface.

## Security notes

- Git credentials stay in the Git configuration environment; never in command
  arguments, records, diagnostics, logs, or History.
- Git diagnostics are sanitized before persistence.
- INIT reads file/directory names and well-known manifests only; no file
  contents enter the profile.
- The INIT endpoint enforces Execution ownership.
- The create-only task push introduces no task changes and cannot move an
  existing branch. Final task publication remains Phase 9.

## External verification still required

1. Live GitHub branch discovery/creation/reuse (local bare-repository fixtures
   only in this phase).
2. Live Jira title lookup (the caller supplies `jira_issue_summary` in Phase 5).
3. Planner and agent workflow (Phase 6+; launch stops at
   `ticket_execution_ready`).
4. Protected-branch push policy behavior.
5. Crash recovery of an in-flight INIT record (Execution becomes `Interrupted`;
   the INIT record may remain `running`).

## Decisions and known issues

1. **Single-clone branch creation:** approved; clone the default branch and
   create the task branch in the same Workspace.
2. **Deterministic profile analysis:** approved; structural, not LLM semantic.
3. **Invalid/future `Last Updated` is stale:** approved.
4. **`source_branch` optional:** explicit operator override; normal clients
   derive the branch.
5. **Ambiguous key-bearing branches fail** rather than guessing.
6. **No INIT commit:** profile remains uncommitted for the eventual common task
   commit.
7. **No live Git/Jira/GitHub/LLM verification.**
8. **INIT record may remain `running` after a crash;** the Execution becomes
   `Interrupted`, and retry creates a new INIT record.

## Acceptance criteria

| Criterion | Result |
|---|---|
| Default branch discovered; conventions inspected | Yes |
| Existing task branch reused; absent branch created from default | Yes |
| Branch creation race handled; no merge/rebase | Yes |
| INIT runs in the same fresh Workspace/task branch | Yes |
| Freshness only from `Last Updated`; >14 days stale | Yes; 14 fresh, 15 stale |
| Full regeneration and format validation | Yes |
| Separate INIT status/result; no commit | Yes |
| INIT failure prevents Ticket Execution | Yes |
| Same Workspace handoff | Yes |
| Isolated local Git fixtures and deterministic tests | Yes |

## Handover package

`PHASE_5_HANDOVER.zip` contains this handover, the implementation report,
`docs/`, the updated root/backend documentation and `CLAUDE.md`, the
`backend/` source/tests/scripts/config (including `uv.lock` and
`.env.example`), the unchanged `frontend/` source/config, `.github/`, and
`ai-specs/`. It excludes `.git`, `.idea`, `.venv`, `.env`, `node_modules`,
`dist`, `var`, caches, bytecode, logs, and all ZIP archives. No secrets or live
credentials are included.

**Stop here. Phase 6 must not begin until this handover is reviewed and
approved.**
