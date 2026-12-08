# Phase 3 Implementation Report — Execution Infrastructure and Persistence

**Phase:** 3 — Execution Infrastructure and Persistence
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `106eece` ("phase 2 completed")
**Phase 3 commit:** none (working tree uncommitted; no Phase 3 commit was authorized)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` and
`ai-specs/PHASE_3_EXECUTION_PERSISTENCE.md`

## Status

Phase 3 backend implementation is complete and locally verified. No live Git
clone, GitHub, Atlassian, or LLM call was made. No agent Runtime, INIT, or LLM
orchestration was introduced. Phase 4 has not been started.

## Scope delivered

- Durable Execution records with schema version 1 and exactly five states.
- Atomic, cross-process global Worker lock and durable claim metadata.
- Atomic launch: a busy Worker rejects the launch before any record is created.
- Duplicate active Jira-issue + repository classification.
- Validated state transitions and an append-only History.
- Cancellation signalling and child-process termination interface.
- Startup recovery: previously `Running` becomes `Interrupted`; no auto-resume.
- Workspace Manager with an isolated directory per stable user key + Execution
  ID, fresh ordinary Git clone, and recorded source branch + base commit SHA.
- History storage independent of Workspace; 14-day cleanup eligibility that
  never deletes active or pending Workspaces.
- Server-side ownership authorization on every new execution/history route.

## State model

Only these five states exist. There is no `Queued` state and no queue component.

| From | To | Trigger |
|---|---|---|
| — | `Running` | Launch: global lock claimed, no duplicate, durable record created |
| `Running` | `Completed` | Runtime quality gates (Phase 4+; unreachable in Phase 3) |
| `Running` | `Failed` | Clone or unexpected provisioning failure |
| `Running` | `Cancelled` | Owner cancel; repeated cancel is idempotent |
| `Running` | `Interrupted` | Startup recovery only |
| terminal | any | Rejected with `invalid_transition` (except cancel-on-Cancelled) |

Terminal states are `Completed`, `Failed`, `Cancelled`, and `Interrupted`.
`phase` is separate from status. Phase 3 uses `provisioning` and
`workspace_ready`; later phases extend the phase vocabulary.

## Storage layout

```
<storage_root>/
  sessions/…                                     # Phase 2
  integrations/…                                 # Phase 2
  executions/<execution_id>.json                 # canonical current state
  history/<owner_hash_24>/<issue_hash_16>/<event_id>.json
                                                 # immutable History events
  workspaces/<execution_id>.json                 # workspace metadata
  worker/current.json                            # active claim metadata
  locks/worker.lock                              # OS-locked, never deleted

<workspace_root>/
  <owner_hash>/<execution_id>/repo/              # fresh ordinary clone
```

- `owner_hash` is SHA-256 of the stable user key (configured local user ID in
  open-source mode; ISID with enterprise SSO).
- History uses shorter stable hashes so atomic temporary files stay below
  Windows' legacy 260-character path limit. The event payload carries the full
  owner, Jira issue key, Execution ID, status, and phase.
- Business logic depends on `ExecutionStore` and `ExecutionHistory` interfaces,
  never on this JSON layout. `JsonFileStorage` provides atomic writes.
- Execution records and History are outside `workspace_root`, so deleting a
  Workspace cannot delete History.

## Atomicity, locking, and crash recovery

### Global Worker lock

- `WorkerLock` uses an OS advisory exclusive lock: `msvcrt.locking` on Windows,
  `fcntl.flock` on POSIX. Acquisition is non-blocking.
- The OS releases the lock when the process dies, so a crash never leaves a
  permanent stale lock. The lock file is never deleted, because deleting and
  recreating it is racy.
- A process-wide `threading.Lock` serializes threads; the OS lock serializes
  processes.
- Claim metadata (`worker/current.json`) is written while the lock is held and
  cleared before the lock is released, so a new owner is not overwritten.
- If the claim file cannot be read, busy reporting degrades safely; the
  Execution record remains canonical.

### Launch sequence

1. Validate ownership, input, and GitHub credential presence.
2. Attempt the OS lock. Failure returns `409 worker_busy` or
   `409 duplicate_execution` and creates **no** Execution record.
3. Write the claim metadata, then create the durable `Running` record.
4. Create the isolated Workspace and perform a fresh ordinary clone.
5. Record `base_commit_sha`, move to `workspace_ready`, and keep the lock.
6. Release the lock only on a terminal transition or process exit.

Crash windows:

- Lock claimed, record write fails → claim released; no orphan record.
- Record written, process crashes → OS lock released; next startup marks the
  record `Interrupted`.
- Cancellation during clone → the registered Git child is terminated; the
  failure handler observes the cancellation and marks `Cancelled` instead of
  `Failed`.

### Startup recovery

1. Try to acquire the Worker lock.
2. If another live instance holds it: skip recovery, report Worker
   `unavailable`, and disable launches. This prevents one instance from
   corrupting another's active state.
3. If acquired: read all Execution records; every `Running` record becomes
   `Interrupted` with error code `server_restart`, and a History event is
   appended. No agent execution is resumed.
4. Run 14-day Workspace cleanup, passing every still-`Running` record as active.
5. Clear stale claim metadata, release the lock, and start serving.

Corrupt Execution records are logged and skipped, never silently deleted. A
corrupt record does not block recovery of healthy records.

## Workspace and Git

- Every attempt gets a new UUID and a new directory under
  `<workspace_root>/<owner_hash>/<execution_id>/repo`. Directories are never
  reused. `git worktree` is not used.
- Clone command: `git clone --branch <source_branch> --single-branch <url> <dir>`.
  On Windows, `-c core.longpaths=true` is added.
- `git rev-parse HEAD` records the base commit SHA.
- Credentials are injected through `GIT_CONFIG_*` (`http.extraheader` with
  Basic `x-access-token:<token>`), never through argv, records, diagnostics, or
  logs. The Git child environment is an allowlist that excludes application
  secrets.
- Git output is sanitized: URL credentials and `Authorization` headers are
  redacted and diagnostics are bounded.
- On clone failure: the partial execution directory is removed, the Workspace
  metadata is marked `failed`, sanitized diagnostics are retained, and the
  Execution becomes `Failed`.
- Phase 3 accepts an explicit existing `source_branch`. Branch discovery and
  task-branch creation are deferred to Phase 5/9; a missing branch fails the
  clone with diagnostics.

## Cancellation

`CancellationController` provides an idempotent cancellation event plus
terminate→wait→kill handling for explicitly registered child processes. The Git
clone is registered; later phases register agent subprocesses through the same
interface. Unregistered processes are never touched. Cancellation preserves the
Workspace and never rolls back a published Git change.

## History and cleanup

- History events are immutable files written once per event. No read-modify-
  write race exists.
- Events include creation, status changes, Workspace provisioning, and recovery.
- Cleanup eligibility: `now − Workspace.last_used_at ≥ 14 days`, state not
  `deleted`, `pending == false`, and Execution ID not currently `Running`.
- Cancellation and restart recovery update Workspace `last_used_at`.
- Cleanup deletes only the workspace tree and marks metadata `deleted`.
  Execution records and History remain readable.
- Cleanup runs during startup recovery and is available through the execution
  service. There is no periodic scheduler in Phase 3.

## API contract (new in Phase 3)

All routes resolve the stable user key from the authenticated session. State-
changing routes require `X-CSRF-Token` and an allowed origin. Cross-user access
returns `404` so Execution existence is not disclosed.

- `GET /api/worker` → `{status: idle|busy|unavailable}`. For the caller's own
  active Execution, `execution` includes Execution ID, Jira issue key, phase,
  and start time. Another user's details are not disclosed.
- `POST /api/executions` → `201` with the `Running` Execution, or `409` with
  `worker_busy`, `duplicate_execution`, or `github_not_connected`. Rejections
  create no record. Invalid input returns `422 invalid_launch_request`.
- `GET /api/executions` → the caller's Executions, newest first.
- `GET /api/executions/{id}` → owner-only Execution.
- `GET /api/executions/{id}/history` → `{execution, events}`.
- `POST /api/executions/{id}/cancel` → owner-only, CSRF-protected, idempotent.

Launch body:

```json
{
  "jira_issue_key": "ABC-123",
  "repository": {"owner": "org", "name": "repo"},
  "source_branch": "feature/ABC-123"
}
```

No response contains a token, secret, or authorization value.

## Files delivered

New backend source:

```
backend/src/code_factory/execution/{__init__,models,naming,store,history,
  worker_lock,cancellation,service}.py
backend/src/code_factory/workspace/{__init__,git,manager,credentials}.py
backend/src/code_factory/api/routes/executions.py
```

Updated backend source:

```
backend/src/code_factory/core/config.py
backend/src/code_factory/integrations/github/base.py   # public access_token()
backend/src/code_factory/main.py                        # wiring, lifespan recovery
```

New tests:

```
backend/tests/{test_cancellation,test_execution_models,test_execution_routes,
  test_execution_service,test_git_cli,test_worker_lock,test_workspace_manager}.py
```

Updated tests/docs/config:

```
backend/tests/fakes.py
backend/.env.example
backend/README.md
README.md
CLAUDE.md
```

No new runtime or development dependencies were added. The implementation uses
Python 3.13 standard library facilities (`subprocess`, `threading`, `uuid`,
`hashlib`, `shutil`, `msvcrt`/`fcntl`).

## Tests and actual results

Run from `C:\Leonov\coding-factory\backend`:

```powershell
uv run ruff check src tests
# All checks passed!

uv run ruff format --check src tests
# 81 files already formatted

uv run pytest -o addopts="" --tb=short -q
# 192 passed in 21.80s

uv run pytest -o addopts="" tests/test_worker_lock.py tests/test_execution_service.py tests/test_execution_routes.py -q
# 29 passed in 12.54s
```

New coverage (69 tests):

- Concurrent cross-process lock acquisition (8 subprocesses) and OS lock release
  on holder crash.
- 16-thread claim race: exactly one winner.
- Busy, duplicate, invalid, no-token, and other-user launch rejection with no
  Execution record.
- State-transition validation, schema rejection, and idempotent cancellation.
- Cancellation during provisioning and a five-state transition table.
- Startup recovery of `Running` → `Interrupted`, corrupt-record skipping, and
  lock-held recovery refusal.
- Workspace isolation by owner/Execution, clone success/failure with mocked Git,
  base SHA recording, partial-directory cleanup, and sanitized diagnostics.
- 13/14-day cleanup boundary, pending/active preservation, and History survival.
- Auth/CSRF/ownership route checks, busy disclosure, and no token leakage.
- Git command construction (ordinary clone, no worktree), credential env,
  environment allowlist, and output sanitization.

### In-process smoke test (real wiring, mocked nothing)

A temporary storage/workspace root was used. No network calls were made. Git was
never invoked because GitHub is unconnected.

```text
HEALTH     {'status': 'ok', 'service': 'code-factory-backend', 'version': '0.1.0', 'environment': 'test'}
READINESS  200 {'status': 'ready', 'checks': {'storage': {'status': 'ok'}}, 'identity': {'mode': 'local', 'status': 'ok'}, 'integrations': {'atlassian': {'status': 'configured'}, 'github': {'status': 'not_configured'}, 'llm': {'status': 'configured'}}}
LOGIN      200 {'user_key': 'local-user', 'display_name': None, 'provider': 'local'}
WORKER     {'status': 'idle'}
LAUNCH     409 github_not_connected
EXECUTIONS {'executions': []}
LOCKFILE   True
```

This confirms startup recovery ran, the Worker reported idle, and an
unsupported launch was rejected without creating an Execution.

## Acceptance criteria

| Criterion | Result |
|---|---|
| At most one global active Ticket Execution | Yes — cross-process OS lock |
| Busy launch rejected atomically | Yes — 409 and no record |
| State transitions validated | Yes — five-state machine |
| Running records recover as Interrupted | Yes — startup recovery, no auto-resume |
| New attempts get new IDs and fresh Workspace paths | Yes — tested |
| History survives Workspace deletion | Yes — separate append-only store |
| No queue or `Queued` state exists | Yes — tested |
| No secrets written to logs or History | Yes — sanitized Git output, token scan tests |

## Decisions and deviations for reviewer attention

1. **Launched Executions remain `Running`.** Phase 3 has no agent Runtime, so a
   successful launch stops at phase `workspace_ready` and holds the Worker until
   cancellation or restart. This was explicitly chosen during approval; no
   placeholder completion is fabricated.
2. **Explicit `source_branch` input.** Branch convention discovery and task
   branch creation are deferred to Phase 5/9. Phase 3 records the branch and base
   SHA it actually cloned.
3. **GitHub token required.** Launch resolves the per-user GitHub token through
   the Phase 2 token store. If GitHub is unconfigured or unconnected, launch
   returns 409 and creates nothing. Cross-user token access remains denied.
4. **History layout is hashed and append-only.** Execution records are canonical
   current state; History is an immutable event stream grouped by stable owner
   and Jira ticket hashes. Short hashes avoid Windows path-length failures.
5. **Startup lock contention is fail-safe.** If another instance holds the
   Worker lock, recovery is skipped and launches are disabled until restart;
   the server does not assume the other instance's state is stale.
6. **No Phase 3 commit.** The working tree is uncommitted; no commit was
   authorized for this phase.

## Known issues, risks, and limitations

- **No live clone verification.** Credentials and repository access were not
  available. Clone behavior is covered by a mocked Git process only.
- **Synchronous launch.** The HTTP launch call performs the clone inline and can
  block up to `CODE_FACTORY_GIT_CLONE_TIMEOUT_SECONDS` (default 300 s). Phase 4
  should move execution to a background Worker task.
- **Worker busy until cancel/restart.** Intended for Phase 3; Phase 4 attaches
  the Runtime.
- **No periodic cleanup scheduler.** Cleanup runs at startup and via the service
  method. A scheduled sweep can be added later without changing the eligibility
  rules.
- **Local filesystem assumption.** `msvcrt`/`fcntl` locks require a filesystem
  that honors OS locks; network filesystems may not.
- **Corrupt records are not repaired.** They are logged and skipped; a corrupt
  record cannot transition and may retain its Workspace until retention expiry.
- **History write failures are non-fatal.** The canonical Execution record wins;
  a missing history event is possible under storage failure.
- **Git child environment.** The token is passed to Git by design; the child
  process environment is not readable by agents and is not logged.
- **No frontend UI.** Phase 10 owns the Worker/Execution/History UI; this phase
  provides the API.

## Reproduction

```powershell
cd backend
uv sync
uv run uvicorn --factory code_factory.main:create_app --reload --port 8000
```

Log in with `POST /api/auth/local-login`, then use the returned `csrf_token` as
`X-CSRF-Token`. `GET /api/worker` reports idle. A launch requires a connected
GitHub account and a real branch; without them it is rejected with
`github_not_connected`, and no Execution is created.

## Next step

Review this report and `PHASE_HANDOVER.md`. On approval, Phase 4 (LLM and tool
runtime) may begin. Do not start Phase 4 before review.
