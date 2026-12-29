# Phase 5 — Stage 3 Multi-User Isolation and Concurrency

Date: 2026-12-29
Status: **PASSED**

## 1. User isolation (two independent users, both directions)

Implemented in `tests/test_phase5_multiuser.py`
(`test_cross_user_isolation_bidirectional_across_api_endpoints`) with real
local accounts, separate sessions, separate MCP OAuth token families, separate
encrypted provider tokens, and distinct Jira site/GitHub metadata.

Verified for Alice vs Bob and Bob vs Alice:

| Surface | Result |
|---|---|
| `GET /api/executions` | Each sees only own records |
| Execution by ID, history, init, plan, workflow, configuration, publication | Foreign ID → `404` |
| `POST /api/executions/{id}/cancel` | Foreign ID → `404` |
| `POST /api/executions/{id}/publication/jira/retry` | Foreign ID → `404` |
| `POST /api/executions/{id}/configuration/{request_id}` | Foreign ID → `404` |
| Web session listing/revocation | Only own sessions listed; foreign ref revoke → `404` |
| `GET /api/mcp/authorizations` | Only own families; no token values |
| `POST /api/mcp/authorizations/{family}/revoke` | Foreign family → `404` |
| `GET /api/integrations/overview` / status | Only caller's metadata; other user absent; no token values |
| Encrypted token store | Distinct per-user keys; stored ciphertext has no plaintext tokens |
| MCP Execution ownership | Existing E2E (`test_two_users_remote_mcp_oauth_isolated_executions`) confirms each user's Jira status/details and GitHub credential are used; results/History isolated |
| MCP credential resolution | Each user's own GitHub token reaches the Git CLI; no cross-user token in Git env |

Additional isolation evidence:

- Disabled user loses MCP access/refresh and existing Web sessions; the other
  user is unaffected (`test_disabled_user_revokes_mcp_tokens_and_existing_web_sessions`).
- Cross-provider mocked test confirms Alice's Jira token only hits Alice's
  selected site and Alice's GitHub installation; Bob cannot use Alice's
  installation repository (`test_phase5_providers.py`).
- Session store keys are SHA-256 hashes; session refs are truncated hashes,
  never cookie values.

## 2. Worker concurrency and cancellation ownership

The architecture (one global Worker, reject with `worker_busy`, no queue) was
preserved; no Worker redesign was made.

Verified:

- **Real API mutual exclusion**: Alice launches → `201 Running`; Bob's
  concurrent launch → `409 worker_busy` with `details: null` (no leak of
  Alice's ticket/execution); Bob's `/api/worker` shows `busy` without
  execution details; Bob cannot cancel Alice's Execution (`404`); Alice cancels
  (`200 Cancelled`) → Worker becomes `idle`; Bob's next launch succeeds; Alice
  cannot cancel Bob's Execution; Bob cancels his own.
- **Failed Execution releases Worker**: with a failing Git clone, two
  sequential MCP launches each create an independent `Failed` Execution (the
  second is not `worker_busy`), and the Worker returns `idle`.
- **Cancelled Execution releases Worker** (above) and releases the lock held by
  `WorkerGuard`.
- **Worker lock contention**: 8 threads racing `WorkerLock` never hold it
  simultaneously (max concurrent holders = 1).
- **Existing global concurrency test** (`test_concurrent_launches_admit_exactly_one`)
  remains green: 5 concurrent launches → exactly 1 admitted, 4 `worker_busy`.
- **Interrupted** behavior verified in restart recovery
  (`PHASE_5_5_DEPLOYMENT_VALIDATION.md`).

### Concurrency defect fixed

**MCP timeout/cancellation race (Medium):** cancelling the async launch task
while its worker thread was still creating the durable record could miss the
record, leaving an orphaned `Running` Execution holding the global Worker.
Fixed by:

- Polling for the resulting owned record for up to 2 s after cancellation in
  `McpTicketService._cancel_launch` and cancelling it when it appears.
- `ExecutionManager.launch` now honours a `Cancelled` record that raced with
  controller registration; `cancel()` on an already-cancelled record still
  signals any live cancellation controller.

Tested by `test_timeout_cancellation_polls_for_a_late_record`.

## 3. Idempotency

Verified (`test_concurrent_mcp_idempotency_is_scoped_per_user`):

- Two concurrent `create_from_ticket` calls for the same user/ticket/repository
  → exactly one launch call; both receive the same Execution ID; one has
  `idempotent_replay=true`, the other `false`.
- Per-user locking/idempotency key is `(user_key, ticket, repository)`:
  another user's active Execution never satisfies a replay and its execution ID
  is not returned (`worker_busy`, `execution_id=null`, `idempotent_replay=false`).
- Terminal states are not replayed: a `Completed` Execution is history; the
  next request creates a new Execution (consistent with retry-as-new-Execution
  semantics). Failed Executions behave the same way.
- Timeout cancellation cleans up the active Execution (no stale idempotency
  state; see the late-record test).

## 4. Token refresh concurrency

Verified (`test_token_refresh_concurrency_for_atlassian_and_github_app` plus
existing `test_token_refresh.py`, `test_jira_3lo.py`, `test_github_app.py`):

- 8 concurrent refreshes for Atlassian 3LO: exactly one token endpoint call,
  all callers receive the new access token, rotated refresh token persisted
  encrypted.
- 8 concurrent refreshes for GitHub App user tokens: same result.
- Existing tests verify:
  - single-flight within a coordinator;
  - cross-thread + OS file-lock serialization across two coordinators;
  - atomic encrypted persistence (no plaintext on disk);
  - reauth failure deletes tokens;
  - temporary outage preserves the stored bundle;
  - valid tokens do not refresh;
  - expired tokens without refresh require reauth.
- Persisted pair re-read after lock acquisition protects against a refresh
  completed by another process while waiting.
- Process restart: credentials remain decryptable; refresh lock files are not
  relied on for state (only advisory locks).

## 5. Storage consistency

`JsonFileStorage` review and hardening:

| Scenario | Behaviour after Phase 5 |
|---|---|
| Concurrent writes, different keys | All persisted atomically |
| Concurrent writes, same key | Serialized in-process with a re-entrant write lock; Windows `os.replace` `PermissionError` retried (10 × 10 ms); file remains valid JSON; no `.tmp` files left |
| Windows extended-length path race | `Path.resolve()` returning `\\?\C:\...` is normalized before the root-containment check, eliminating false `StoragePathError` |
| Interrupted/failed atomic replace | Previous value remains intact; temporary file removed |
| Corrupted JSON | Raises `StorageCorruptionError`; OAuth clients fail closed (`None`); user records raise `UserError`; execution listing skips corrupt records without deleting them |
| Migrations | Versioned schema doc; `run_migrations` idempotent; applied_at unchanged on restart; future schema rejected |
| Token rotation persistence | Encrypted bundle written atomically (temp + fsync + replace) |
| User disablement | Existing sessions invalidated on next use; MCP tokens rejected; tokens remain encrypted at rest |

**Deployment assumption:** single application process (one uvicorn worker,
consistent with the single global Worker). Locks in `JsonFileStorage`,
`McpOAuthStore`, and the Worker are in-process (plus OS advisory lock files for
the Worker and token refresh). Multi-process/horizontal scaling is **not**
claimed to be safe; the storage interface and migration contract allow a
database adapter later.

## 6. Gate 5.3

| Criterion | Status |
|---|---|
| User isolation verified both directions | PASSED |
| Worker mutual exclusion verified | PASSED |
| Cancellation ownership verified | PASSED |
| Idempotency verified | PASSED |
| Token refresh concurrency verified | PASSED |
| Storage consistency verified within supported deployment assumptions | PASSED |
| No Critical/High security defects remain | PASSED |

**Gate 5.3: PASSED**
