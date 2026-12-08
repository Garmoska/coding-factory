# Phase 3 Handover — Execution Infrastructure and Persistence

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

The detailed design, decisions, and evidence are in
`PHASE_3_IMPLEMENTATION_REPORT.md`.

## Delivered

- Durable Execution records (`schema_version: 1`) with exactly five states:
  `Running`, `Completed`, `Failed`, `Cancelled`, `Interrupted`. No `Queued`.
- Atomic cross-process global Worker lock (`msvcrt.locking` / `fcntl.flock`) with
  durable claim metadata and automatic OS release on crash.
- Atomic launch: busy/duplicate/invalid launches create no Execution record.
- Busy response with the caller's Jira issue key and phase; other users' details
  are not disclosed.
- Duplicate active Jira issue + repository classification.
- Validated state transitions; new attempts get new IDs and fresh Workspaces.
- Cancellation signalling with terminate→wait→kill child-process handling;
  cancellation is idempotent.
- Startup recovery: `Running` → `Interrupted`; no auto-resume.
- Isolated Workspace per stable user key + Execution ID; fresh ordinary
  `git clone` (never `git worktree`); source branch and base commit SHA recorded.
- Append-only History independent of Workspaces; 14-day cleanup eligibility that
  never deletes active or pending Workspaces.
- Server-side ownership authorization on every new execution/history route.
- 69 new backend tests (192 total, all passing).

## State transition table

| From | To | Trigger |
|---|---|---|
| — | `Running` | Launch after global lock claim and durable record creation |
| `Running` | `Completed` | Runtime quality gates (Phase 4+; unreachable here) |
| `Running` | `Failed` | Clone or unexpected provisioning failure |
| `Running` | `Cancelled` | Owner cancel; repeated cancel is idempotent |
| `Running` | `Interrupted` | Startup recovery only |
| terminal | any | Rejected (`invalid_transition`) |

## Storage layout

```
<storage_root>/
  executions/<execution_id>.json                 # canonical current state
  history/<owner_hash_24>/<issue_hash_16>/<event_id>.json
                                                 # immutable History events
  workspaces/<execution_id>.json                 # workspace metadata
  worker/current.json                            # active claim metadata
  locks/worker.lock                              # OS-locked, never deleted

<workspace_root>/
  <owner_hash>/<execution_id>/repo/              # fresh ordinary clone
```

`owner_hash` is SHA-256 of the stable user key (local user ID in open-source
mode; ISID with enterprise SSO). History uses short stable hashes to stay below
Windows' legacy path limit; event payloads retain full identifiers. Business
logic uses `ExecutionStore`/`ExecutionHistory` interfaces, not the JSON layout.
History and Execution records are outside `workspace_root`, so Workspace
deletion cannot remove History.

## Lock and recovery explanation

- The OS lock is held for the life of one claimed Execution and is released
  automatically by the OS on process death. The lock file is never deleted.
- Claim metadata is written while the lock is held and cleared before release,
  preventing a new owner from being overwritten.
- Launch order: validate → acquire lock (fail ⇒ 409, no record) → claim + durable
  record → fresh clone → `workspace_ready`; the lock stays held.
- Startup: if the lock is held by another live instance, recovery is skipped and
  launches are disabled (fail-safe). Otherwise every `Running` record becomes
  `Interrupted` with reason `server_restart`, History is appended, stale claim is
  cleared, cleanup runs, and the lock is released before serving.
- Corrupt records are logged and skipped, never deleted, and never block healthy
  recovery.

## API contract (new)

- `GET /api/worker` → `idle` / `busy` (own issue + phase) / `unavailable`.
- `POST /api/executions` → `201` `Running`, or `409` `worker_busy`,
  `duplicate_execution`, `github_not_connected`; `422` invalid input. Rejections
  create no record.
- `GET /api/executions`, `GET /api/executions/{id}`,
  `GET /api/executions/{id}/history`, `POST /api/executions/{id}/cancel`.

Launch requires CSRF and a connected GitHub account. Cross-user access returns
`404`. No response contains a token, secret, or authorization value. A launched
Execution remains `Running` at `workspace_ready` until cancelled or recovered as
`Interrupted`, because Phase 3 has no agent Runtime.

## Exact commands and actual results

```powershell
cd backend
uv run ruff check src tests
# All checks passed!

uv run ruff format --check src tests
# 81 files already formatted

uv run pytest -o addopts="" --tb=short -q
# 192 passed in 21.80s

uv run pytest -o addopts="" tests/test_worker_lock.py tests/test_execution_service.py tests/test_execution_routes.py -q
# 29 passed in 12.54s
```

### In-process smoke test (real wiring, no external calls)

```text
HEALTH     {'status': 'ok', 'service': 'code-factory-backend', 'version': '0.1.0', 'environment': 'test'}
READINESS  200 {'status': 'ready', 'checks': {'storage': {'status': 'ok'}}, 'identity': {'mode': 'local', 'status': 'ok'}, 'integrations': {'atlassian': {'status': 'configured'}, 'github': {'status': 'not_configured'}, 'llm': {'status': 'configured'}}}
LOGIN      200 {'user_key': 'local-user', 'display_name': None, 'provider': 'local'}
WORKER     {'status': 'idle'}
LAUNCH     409 github_not_connected
EXECUTIONS {'executions': []}
LOCKFILE   True
```

This confirms startup recovery, idle Worker reporting, and honest launch
rejection without creating an Execution.

## Git diff and changed files

Tracked changes (base `106eece`):

```text
 CLAUDE.md                                          |   5 +-
 README.md                                          |  37 +++-
 backend/.env.example                               |  11 ++
 backend/README.md                                  |  23 ++-
 backend/src/code_factory/core/config.py            |  22 +++
 backend/src/code_factory/integrations/github/base.py | 8 +
 backend/src/code_factory/main.py                   |  51 +++++-
 backend/tests/fakes.py                             | 203 ++++++++++++++++++++-
 9 files changed, 346 insertions(+), 17 deletions(-)
```

New files:

```text
backend/src/code_factory/execution/{__init__,models,naming,store,history,
  worker_lock,cancellation,service}.py
backend/src/code_factory/workspace/{__init__,git,manager,credentials}.py
backend/src/code_factory/api/routes/executions.py
backend/tests/{test_cancellation,test_execution_models,test_execution_routes,
  test_execution_service,test_git_cli,test_worker_lock,test_workspace_manager}.py
PHASE_3_IMPLEMENTATION_REPORT.md
PHASE_HANDOVER.md
```

`ai-specs/` is gitignored; the included specification files are unchanged and
are present only in the ZIP. `.idea/` metadata is not part of Phase 3 and is
excluded.

## Dependency inventory

No new runtime or development dependencies. Phase 3 uses Python 3.13 standard
library facilities: `subprocess`, `threading`, `uuid`, `hashlib`, `shutil`,
`msvcrt`/`fcntl`, `base64`, and existing FastAPI/Pydantic/storage modules.
Frontend dependencies and source are unchanged.

## Configuration keys added (names only)

`CODE_FACTORY_WORKSPACE_ROOT`, `CODE_FACTORY_WORKSPACE_RETENTION_DAYS`,
`CODE_FACTORY_GIT_EXECUTABLE`, `CODE_FACTORY_GIT_CLONE_TIMEOUT_SECONDS`,
`CODE_FACTORY_GITHUB_CLONE_BASE_URL`. Full comments are in
`backend/.env.example`.

## Security notes

- Git credentials are passed only through `GIT_CONFIG_*` environment overrides,
  never argv, records, diagnostics, or logs. The Git child environment is an
  allowlist that excludes application secrets.
- Git stderr/messages are sanitized: URL credentials and `Authorization`
  headers are redacted and diagnostics are bounded.
- Execution records and History contain no tokens. Tests scan persisted JSON and
  logs for a launch token.
- Cross-user execution/history/cancel access is denied with `404`; ownership is
  enforced server-side from the session's stable user key.
- Workspace paths use hashed owner keys and validated UUIDs; deletion is
  confined to `workspace_root`. Metadata `path` is not trusted for deletion.
- No secret is written to History, logs, or the handover.

## External verification still required

1. **Live Git clone:** requires a connected GitHub OAuth account with repository
   access. Unit tests mock the Git process; live clone success is not claimed.
2. **Enterprise GitHub:** set `CODE_FACTORY_GITHUB_CLONE_BASE_URL` for a GitHub
   Enterprise host.
3. **Branch conventions:** Phase 3 accepts an explicit existing source branch.
   Task-branch discovery/creation is Phase 5/9.
4. **Frontend:** Worker/Execution/History UI is Phase 10.

## Decisions and known issues

1. **Launched Executions remain `Running`** until cancel/restart; there is no
   Runtime yet. Approved during phase planning; no placeholder completion.
2. **Synchronous launch** performs the clone inline (timeout configurable,
   default 300 s). Phase 4 should move execution to a background Worker task.
3. **Startup lock contention is fail-safe:** if another instance holds the lock,
   recovery is skipped and launches stay disabled until restart.
4. **No periodic cleanup scheduler:** cleanup runs at startup and via the service
   method.
5. **Local filesystem assumption:** OS locks may not be honored on network
   filesystems.
6. **Corrupt records are skipped, not repaired.** History write failures are
   logged but do not fail the Execution; the canonical record wins.
7. **No live external verification** was performed.
8. **No Phase 3 commit.** The working tree is uncommitted; no commit was
   authorized for this phase.

## Acceptance criteria

| Criterion | Result |
|---|---|
| At most one global active Ticket Execution | Yes |
| Busy launch rejected atomically | Yes — no record created |
| State transitions validated | Yes |
| Running records recover as Interrupted | Yes — no auto-resume |
| New attempts get new IDs and fresh Workspace paths | Yes |
| History survives Workspace deletion | Yes |
| No queue or `Queued` state exists | Yes |
| No secrets written to logs or History | Yes |

## Handover package

`PHASE_3_HANDOVER.zip` contains this handover, the Phase 3 report, the updated
root/backend documentation and `CLAUDE.md`, `backend/` source/tests/config, the
unchanged `frontend/` source/config, and `ai-specs/`. It excludes `.git`,
`.idea`, `.venv`, `node_modules`, `dist`, `var`, `.env`, caches, bytecode, logs,
and other ZIP archives. No secrets or live tokens are included.

**Stop here. Phase 4 must not begin until this handover is reviewed and
approved.**
