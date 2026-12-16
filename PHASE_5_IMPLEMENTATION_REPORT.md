# Phase 5 Implementation Report — Project Intelligence and INIT

**Phase:** 5 — Project Intelligence and INIT
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `bcde1cf` ("phase 4 completed")
**Phase 5 commit:** none (working tree uncommitted; no commit was explicitly
authorized)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` §8–§9 and
`ai-specs/PHASE_5_PROJECT_PROFILE_INIT.md`

## Status

Phase 5 is implemented and locally verified. The task branch is discovered and
selected from the remote, created only when absent, and INIT regenerates the
root `CODE_FACTORY.md` in the same fresh Workspace before the Ticket Execution
handoff. INIT has its own persisted status/result and does not commit. The
backend suite passes 315 tests, including 54 new tests; 6 of them use real,
isolated local Git fixtures. No live GitHub/Jira/GitHub API/LLM call was made.
Phase 6 has not started.

## Scope delivered

- Remote default-branch discovery from `git ls-remote --symref`; no `main` or
  `develop` assumption.
- Branch-convention detection from existing remote heads and deterministic task
  branch derivation from the Jira key/title.
- Existing task-branch reuse, including a unique key-bearing branch that differs
  from the derived name.
- Create-only task-branch creation from the discovered default branch, with
  race recovery by re-querying the remote and checking out the branch that
  already exists.
- No automatic merge or rebase of a task branch.
- Root `CODE_FACTORY.md` detection, date-only freshness (`Last Updated` > 14
  calendar days is stale), invalid/future date handling, full regeneration, and
  basic format validation.
- Separate INIT operation with persisted `not_required` / `running` /
  `completed` / `failed` / `cancelled` states and its own result endpoint.
- Same-Workspace handoff on success; INIT failure fails the Execution with
  `init_failed` and prevents the Ticket Execution from starting.
- No INIT commit; the regenerated profile remains a working-tree change for the
  eventual common task commit.
- API launch input now derives the branch by default; `source_branch` remains an
  optional explicit operator override, and `jira_issue_summary` supplies the slug.

## Architecture and data flow

```text
POST /api/executions
  -> GitHub credential check
  -> LLM readiness gate
  -> Worker claim + durable Execution record
  -> git ls-remote --symref <clone-url>
       -> default branch + remote heads
       -> existing task branch?  -> clone it
       -> otherwise derive       -> clone default, create-only task push,
                                    re-query on race, fetch + checkout
  -> verify selected task branch
  -> INIT decision on <workspace>/CODE_FACTORY.md
       -> fresh            -> not_required
       -> missing/stale/   -> scan filenames/manifests, render, validate,
          invalid/future      atomic write
  -> same Workspace/branch handed to the Ticket Execution boundary
     (phase `ticket_execution_ready`)
```

## Branch selection decisions

Full record: `docs/BRANCH_SELECTION.md`.

- **Default branch:** `git ls-remote --symref <url>`; the `ref: refs/heads/X`
  line targeting `HEAD`. A missing symbolic HEAD fails with
  `default_branch_not_found`.
- **Conventions:** known prefixes `feature/`, `bugfix/`, `hotfix/`, `fix/`,
  `task/`, `issue/`, `chore/`; the most common key-bearing shape wins. The
  documented fallback is `feature/<JIRA-KEY>-<slug>`; without a summary,
  `feature/<JIRA-KEY>`.
- **Existing branch:** exact derived name first, then the single remote head
  containing the Jira key. Multiple unmatched key-bearing heads fail with
  `ambiguous_task_branch`.
- **Creation:** clone the default branch, then
  `git push --force-with-lease=refs/heads/<task>:` from `HEAD`. Empty expected
  lease means create-only semantics: an absent ref is created, an existing ref
  at the same commit is a no-op, and an existing ref at a different commit is
  rejected as stale. An existing branch is never moved.
- **Race:** a rejected create-only push causes a remote re-query. If the branch
  now exists, it is fetched and checked out and `branch_created = false`.
- **No merge/rebase:** the task branch is cloned as-is; the default branch is
  never merged or rebased into it.
- **Explicit override:** `source_branch` is optional and still validated; it
  must differ from the default branch.

**Approved interpretation:** when the task branch is absent, the Workspace is a
fresh clone of the discovered default branch and the task branch is created in
that same Workspace. A clone of the remote task branch is impossible before the
branch exists. After creation the Workspace is verified to be on the task branch
and INIT runs there. No old Workspace is reused and no `git worktree` is used.

## Profile format and freshness

Full format example: `docs/PROJECT_PROFILE_FORMAT.md`.

Required basics:

```markdown
# Code Factory Repository Profile

Last Updated: 2026-12-08

## Repository
...
## Languages
...
## Structure
...
## Build and Test
...
## Branch Conventions
...
```

- Freshness depends only on the single `Last Updated: YYYY-MM-DD` line.
- Exactly 14 calendar days is fresh; 15 or more is stale.
- Missing, unreadable, unparseable, or future-dated profiles are regenerated.
- Git history and repository contents are never inspected to decide freshness.
- Generated content is validated (title, one valid date, required sections,
  newline, 64 KiB cap) before an atomic write. A failed validation/write leaves
  the old file and its date untouched.
- The analyzer reads file/directory names and well-known manifests only. It
  excludes `.git`, dependencies, virtual environments, caches, and build
  output, does not follow symlinks, and never copies file contents.

## INIT lifecycle and failure behavior

- INIT is a separate operation, keyed by owner and Execution at
  `storage/init/<owner_hash>/<execution_id>.json`.
- It returns one of `not_required`, `running`, `completed`, `failed`, or
  `cancelled`. The Execution record also exposes a convenience `init_status`.
- The running record is persisted before analysis; `Last Updated` is part of the
  validated content and is not written on a failed validation.
- INIT does not create a commit. The profile is an uncommitted working-tree
  change for the later common task commit.
- On success, the exact same Workspace path and task branch proceed to the
  Ticket Execution boundary (`ticket_execution_ready`).
- On failure, the Execution is `Failed` with `init_failed`, the Worker is
  released, the Workspace and diagnostics are preserved, and the retry path is a
  new Execution with a fresh clone. The Ticket Execution never starts.
- Cancellation during analysis or before the write marks INIT `cancelled` and the
  Execution `Cancelled`.

## API changes

`POST /api/executions`:

```json
{
  "jira_issue_key": "ABC-123",
  "repository": {"owner": "org", "name": "repo"},
  "jira_issue_summary": "Fix login",
  "source_branch": null
}
```

- `source_branch` is optional (explicit override).
- `jira_issue_summary` is optional and supplies the slug.
- The response adds `default_branch`, `task_branch`, `base_branch`,
  `branch_created`, `init_id`, and `init_status`.

`GET /api/executions/{execution_id}/init` returns the separate INIT result with
ownership enforced server-side.

## Tests

New files:

- `tests/test_branch_selection.py` — default-branch parsing, convention
  detection, slug/derivation, existing/unique/ambiguous selection, explicit
  override, remote credential use, sanitized Git failures.
- `tests/test_project_profile.py` — missing/fresh/stale, 14/15-day boundary,
  invalid/future dates, multiple date lines, format validation, full
  regeneration, validation/write/analyzer failures, cancellation before and
  after analysis, secret exclusion, separate INIT store.
- `tests/test_phase5_integration.py` — real isolated local Git fixtures:
  non-`main`/`develop` default discovery, new branch from default, existing
  branch reuse without moving default, branch-creation race, fresh profile
  `not_required`, stale regeneration, INIT failure prevents Ticket Execution,
  no INIT commit, same Workspace identity.

Updated tests: execution phase assertions, history event expectations, fake
Git/INIT/branch seams, partial-provisioning signatures, cross-user INIT access,
and a branch-selection failure test.

Exact commands and actual results:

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
deletions**. New untracked files: **11**.

New source modules:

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
PHASE_HANDOVER.md
```

Modified:

```text
CLAUDE.md
README.md
backend/README.md
backend/src/code_factory/api/routes/executions.py
backend/src/code_factory/execution/models.py
backend/src/code_factory/execution/naming.py
backend/src/code_factory/execution/service.py
backend/src/code_factory/main.py
backend/src/code_factory/workspace/__init__.py
backend/src/code_factory/workspace/git.py
backend/src/code_factory/workspace/manager.py
backend/tests/fakes.py
backend/tests/test_execution_routes.py
backend/tests/test_execution_service.py
backend/tests/test_workspace_manager.py
```

## Dependency and configuration inventory

- No new dependencies.
- No new configuration keys. The 14-day threshold, profile filename, and
  documented default branch rule are architecture-fixed values.
- New storage layout: `storage/init/<owner_hash>/<execution_id>.json`, behind
  the `InitStore` interface.

## Security review

- Git credentials continue to travel only in the Git configuration environment;
  they are never command arguments, records, diagnostics, logs, or History.
- Remote branch failures use the sanitized Git stderr.
- INIT reads names/manifests only, never file contents; the committed profile
  cannot contain a secret value.
- INIT records contain status, timestamps, profile hashes/sizes, the Workspace
  profile path, and sanitized diagnostics only.
- `GET /api/executions/{id}/init` enforces Execution ownership and returns `404`
  for another user.
- The create-only task push introduces no task changes and cannot move an
  existing branch; it is branch preparation, not publication of task changes.
  The Phase 9 publication boundary remains the final push after quality gates.

## External verification still required

1. **Live GitHub branch discovery/creation/reuse:** not performed; only isolated
   local bare-repository fixtures were used.
2. **Live Jira title lookup:** Phase 5 accepts `jira_issue_summary` from the
   caller; it does not fetch the title during launch.
3. **Planner and agent workflow:** not implemented; Phase 6 continues from
   `ticket_execution_ready`.
4. **Protected branches:** branch creation may be rejected by server policy; the
   failure is explicit.
5. **Crash recovery of an in-flight INIT record:** the Execution becomes
   `Interrupted`; the INIT record may remain `running` until a later INIT for a
   new Execution replaces it.

## Decisions and known issues

1. **Single-clone branch creation.** Approved: clone the default branch and
   create the task branch in that Workspace rather than using a throwaway clone.
2. **Deterministic profile analysis.** Approved: structural repository
   understanding from names/manifests, not LLM-generated semantics.
3. **Invalid/future dates are stale.** Approved: regenerate rather than trust a
   malformed date.
4. **`source_branch` remains optional.** It is an explicit operator override for
   backward compatibility; normal launch derives the branch.
5. **Convention heuristics can misfire.** Ambiguous key-bearing branches fail
   instead of guessing; an explicit override is available.
6. **No INIT commit.** The profile remains uncommitted for the eventual common
   task commit, matching the architecture.
7. **Long Windows paths.** Every Git invocation now applies
   `-c core.longpaths=true`, not only clone/ls-remote; this was required by the
   isolated real-Git fixtures and also protects long Workspace paths.
8. **No live Git/Jira/GitHub/LLM verification** in this phase.

## Acceptance criteria

| Criterion | Result |
|---|---|
| Repository understanding is a separate INIT operation | Yes — `InitService` with its own store/status/endpoint |
| Actual default branch discovered, never hardcoded | Yes — `ls-remote --symref`; `trunk` fixture |
| Branch convention inspected and task branch derived from key/title | Yes |
| Existing task branch reused | Yes |
| Absent task branch created from the default | Yes |
| Branch-creation race re-queried and existing branch used | Yes |
| No automatic merge/rebase | Yes |
| INIT runs in the same fresh Workspace/task branch | Yes |
| Freshness only from `Last Updated`; >14 days stale | Yes; 14 fresh, 15 stale |
| Full regeneration, no manual-edit preservation | Yes |
| Basic format validation before write | Yes |
| Separate INIT status/result | Yes |
| No INIT commit | Yes — HEAD unchanged; profile uncommitted |
| INIT failure prevents Ticket Execution | Yes — Execution `Failed`, error `init_failed` |
| Same Workspace passed to the Ticket Execution boundary | Yes — verified profile path and unchanged HEAD |
| Isolated local Git fixtures and deterministic tests | Yes — 6 real-Git integration tests |
| No real repository push or Jira mutation required | Yes |

## Handover package

`PHASE_5_HANDOVER.zip` contains this report, `PHASE_HANDOVER.md`, the docs, the
updated root/backend documentation and `CLAUDE.md`, the `backend/` source, tests,
scripts, configuration, and lockfile, the unchanged `frontend/` source and
configuration, `.github/`, and `ai-specs/`. It excludes `.git`, `.idea`, `.venv`,
`.env`, `node_modules`, `dist`, `var`, caches, bytecode, logs, and all ZIP
archives. No secrets or live credentials are included.
