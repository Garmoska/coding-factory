# Code Factory — Operations Runbook

**Scope:** MVP deployment, configuration, startup, health, backup/restore,
restart recovery, retention, publication operations, and incident actions.
Commands are shown for Windows/PowerShell; the same commands work on POSIX with
the shell equivalents.

## 1. Prerequisites

- Python **3.13+** and [`uv`](https://docs.astral.sh/uv/).
- Node.js with npm (for the frontend build).
- Git CLI on `PATH` (local clone/branch/commit/push).
- Network access to the configured LLM endpoint, Atlassian Remote MCP, and
  GitHub API, as applicable.
- A writable directory for persisted state and Workspaces.

The repository has two applications:

```text
backend/    FastAPI modular monolith (authoritative state)
frontend/   React + TypeScript + Vite UI (calls the backend API)
```

## 2. Configuration

Copy `backend/.env.example` to `backend/.env` and set only the values this
deployment needs. Never commit `.env`.

Required for a usable instance:

| Setting | Purpose |
|---|---|
| `CODE_FACTORY_SECRET_KEY` | Session/CSRF secret. Use a long random value. |
| `CODE_FACTORY_TOKEN_ENCRYPTION_KEY` | Encrypts per-user OAuth tokens at rest. Generate once; changing it makes existing tokens unreadable. |
| `CODE_FACTORY_LLM_BASE_URL`, `CODE_FACTORY_LLM_MODEL`, `CODE_FACTORY_LLM_API_KEY` | The single configured OpenAI-compatible endpoint. |
| `CODE_FACTORY_ATLASSIAN_SITE_URL` + OAuth settings or a pre-registered client | Jira issue read/comment/transition. |
| `CODE_FACTORY_GITHUB_CLIENT_ID`, `CODE_FACTORY_GITHUB_CLIENT_SECRET` | Per-user GitHub OAuth. |

Generate the token-encryption key once:

```powershell
cd backend
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Important defaults:

- `CODE_FACTORY_APP_ENV=development` enables local authentication. In
  `production`, local auth is off unless `CODE_FACTORY_LOCAL_AUTH_ENABLED=true`.
- **Local identity is not SSO.** If the instance is reachable beyond a trusted
  network, put it behind an authenticating reverse proxy or implement the
  enterprise OIDC/SSO adapter first.
- `CODE_FACTORY_STORAGE_ROOT=var/storage` and
  `CODE_FACTORY_WORKSPACE_ROOT=var/workspaces` are relative to the backend
  working directory.
- `CODE_FACTORY_TOOL_COMMAND_ALLOWLIST` is empty by default. Agents cannot run
  tests/builds until an operator configures exact argv prefixes (for example
  `pytest;ruff check;npm test;npm run build`). The live pilot used
  `python;pytest;uv;pip` with `CODE_FACTORY_AGENT_RUNTIME_MAX_TOOL_ROUNDS=100`
  and `CODE_FACTORY_AGENT_TOOL_TIMEOUT_SECONDS=120` for a multi-file scaffold.
  Independently of the round limit, each agent invocation has a hard budget of
  `CODE_FACTORY_AGENT_RUNTIME_MAX_TOOL_CALLS` (default 96) executed tool calls
  and `CODE_FACTORY_AGENT_RUNTIME_MAX_TOOL_CALLS_PER_ROUND` (default 8) calls
  per model response, so a model cannot batch dozens of searches/reads in one
  turn. When half of the tool-call budget is spent without a single file write,
  the Runtime nudges the agent once to stop investigating and make the required
  edits. After the total budget is exhausted, only `delete_file` cleanup calls
  are allowed so scratch files can still be removed. Invalid agent envelopes
  are retried with the gathered tool results kept in context instead of
  restarting exploration. When a workspace has no pytest configuration of its
  own, `run_command` passes an empty `-c` config and the workspace as
  `--rootdir`, so pytest's rootdir discovery never walks out of the sandbox
  into the host checkout (a repository's own pytest configuration is used
  untouched). A Tester/E2E Tester that returns `tests_passed: false`
  (including with envelope status `failed`) is routed back to the Developer
  through the Review-Fix cycle instead of aborting the Execution.
  Commands are executed with the backend virtualenv's `Scripts` (`bin` on POSIX)
  prepended to `PATH`, so `pytest` and friends resolve even when the server was
  started through a launcher rather than an activated shell.
- `CODE_FACTORY_LLM_MAX_RETRIES=5` and `CODE_FACTORY_LLM_MAX_TOKENS=8192` are
  recommended: the latter prevents long agent envelopes from being truncated
  mid-JSON. A truncated response is reported as `llm_output_truncated`.
- `CODE_FACTORY_GITHUB_METADATA_MODE=rest` is the default; `mcp` is optional.
- One LLM endpoint/model is used for all agents. Do not configure multiple
  providers.
- `CODE_FACTORY_JIRA_NON_LAUNCHABLE_STATUSES` (default `In Review;Done`) lists
  the Jira statuses that reject a new launch. Launches are blocked when the
  ticket status cannot be read at all.

### Logging and correlation

- Logs are single-line JSON written to **stderr** and, by default, to
  `<storage_root>/logs/code-factory.log` with size-based rotation
  (`CODE_FACTORY_LOG_FILE_MAX_BYTES`, default 10 MB;
  `CODE_FACTORY_LOG_FILE_BACKUP_COUNT`, default 5). Set
  `CODE_FACTORY_LOG_FILE` for a different path or
  `CODE_FACTORY_LOG_FILE_ENABLED=false` to keep stderr only.
  `CODE_FACTORY_LOG_LEVEL` defaults to `INFO`.
- Uvicorn's own `uvicorn`/`uvicorn.access`/`uvicorn.error` loggers are routed
  through the same JSON handler, so access logs and `/mcp` requests share the
  format and redaction.
- Every record has `timestamp`, `level`, `logger`, `message`, optional
  `request_id`, `context`, and `exception`. Secret values and sensitive keys
  (`password`, `secret`, `token`, `authorization`, `api_key`, ...) are replaced
  with `***REDACTED***`; tool arguments, prompts, reports, and configuration
  values are never logged.
- The HTTP middleware accepts an incoming `X-Request-ID` matching
  `[A-Za-z0-9._-]{8,64}`, otherwise generates a 32-hex id, echoes it in the
  response, and attaches it to every log line emitted while handling the
  request (including `tool_executed` lines from the agent workflow). MCP STDIO
  has no HTTP request, so each `create_from_ticket` invocation binds its own
  `request_id`. Use `request_id` or `execution_id` to follow one ticket through
  the log file.
- The log file is an operational artifact, not a source of truth; History and
  the persisted Execution/Workflow records remain authoritative and survive log
  rotation.

Representative events:

| Area | Events |
|---|---|
| HTTP | `http_request_completed` |
| MCP transport | `mcp_stdio_started`, `mcp_stdio_stopped`, `mcp_http_enabled`, `mcp_http_disabled`, `mcp_oauth_*` |
| MCP tool | `mcp_tool_invocation_started`, `mcp_tool_phase_changed` (execution phase and, inside `agent_workflow`, the active agent `stage`), `mcp_tool_invocation_completed`, `mcp_tool_invocation_failed`, `mcp_tool_idempotent_replay`, `mcp_tool_validation_rejected`, `mcp_tool_rejected`, `mcp_tool_cancelled`, `mcp_tool_timeout`, `mcp_tool_unexpected_error`, `mcp_tool_cancellation_failed`, `mcp_tool_arguments_rejected`, `mcp_tool_authentication_failed` |
| Execution | `execution_launch_accepted`, `execution_launch_rejected`, `execution_phase_changed`, `execution_finished`, `git_publication_finished`, `jira_publication_finished` |
| Planner | `planner_attempt_rejected`, `planner_succeeded` |
| Workflow | `workflow_started`, `workflow_stage_started`, `workflow_stage_completed`, `workflow_finished`, `workflow_finalized_incomplete` |
| Agent Runtime / tools | `agent_run_started`, `agent_run_finished`, `tool_executed` |

`execution_finished`, `workflow_stage_completed`, `agent_run_finished`, and the
MCP tool events include `duration_ms`; failures include a safe `error_code` or
`errors` list.

## 3. Install and start

Backend (development):

```powershell
cd backend
uv sync
uv run uvicorn --factory code_factory.main:create_app --reload --reload-dir src --port 8000
```

> Keep `--reload-dir src` on the development command. Without it, uvicorn watches
> the whole `backend/` directory, including `var/workspaces`; the agent's
> `git clone` and test-file writes trigger a reload that closes the HTTP listener
> while the launch request and workflow are still running, so the UI appears
> frozen until the Execution finishes.

Backend (production-style, single process):

```powershell
cd backend
uv sync --frozen
uv run uvicorn --factory code_factory.main:create_app --host 127.0.0.1 --port 8000
```

Frontend (development):

```powershell
cd frontend
npm install
npm run dev
```

Frontend (static build served by an operator's web server):

```powershell
cd frontend
npm ci
npm run build
# serve frontend/dist and proxy /api to the backend
```

The API prefix defaults to `/api`. CORS is controlled by
`CODE_FACTORY_CORS_ORIGINS`.

## 4. Health and readiness

| Endpoint | Meaning |
|---|---|
| `GET /api/health` | Process/storage liveness. |
| `GET /api/readiness` | Overall readiness, including LLM and identity state. |
| `GET /api/integrations/llm/readiness` | LLM reachability and native Tool Calling (authenticated). |

When the LLM is unavailable the server still starts: the UI, Settings, and
History remain usable, and **new launches are rejected** with `llm_unavailable`.
Readiness refreshes periodically. A launch is never accepted on an unverified
capability result.

## 5. Persisted state and Workspaces

```text
var/storage/
  executions/                  Execution records (the canonical state)
  history/<owner>/<issue>/     Immutable History events
  init/ plans/ workflows/      Per-Execution INIT, plan, workflow records
  configurations/              Metadata-only configuration requests
  publications/git|jira/       Separate publication records
  sessions/ integrations/      Sessions and encrypted OAuth tokens
  locks/worker.lock            Global Worker lock
  logs/code-factory.log        Rotating JSON log file (operational, not state)

var/workspaces/<owner-hash>/<execution-id>/repo/
                               One ordinary Git clone per Execution
```

- JSON writes are atomic (temporary file + `os.replace`).
- **History is the durable record.** It survives Workspace deletion.
- Secret-bearing configuration files exist only inside the Execution Workspace
  and are excluded from Git; they disappear with the Workspace.
- OAuth tokens are encrypted with `CODE_FACTORY_TOKEN_ENCRYPTION_KEY`.

## 6. Backup and restore

Backup the **storage root** (not the Workspaces, which are disposable) and
protect the encryption key separately.

1. Prefer a consistent snapshot: stop the backend, or snapshot the filesystem
   while writes are paused.
2. Copy `CODE_FACTORY_STORAGE_ROOT` to the backup location.
3. Store `CODE_FACTORY_TOKEN_ENCRYPTION_KEY` in a separate secret store. Without
   it, restored OAuth tokens cannot be decrypted and users must reconnect.
4. Do **not** archive `.env` or credential files into shared or unencrypted
   locations.

Restore:

1. Stop the backend.
2. Restore the storage directory to the configured root and file permissions.
3. Restore the same encryption key value.
4. Start the backend. Startup recovery marks any record that was `Running` as
   `Interrupted`; nothing resumes automatically.
5. Verify `/api/health`, sign in, and confirm History is present.

Workspaces may be restored as well if an operator wants to inspect local
uncommitted changes, but they are not required for History or correctness.

## 7. Restart and recovery behavior

- At startup, every previously `Running` Execution is marked `Interrupted`.
  Agent execution is **never** resumed automatically.
- The Worker lock is recovered atomically; if another process holds it, this
  instance reports the Worker unavailable and does not process executions.
- Workspace cleanup for inactive Workspaces runs at startup and through the
  service method. There is no separate background cleanup scheduler.
- Pending configuration requests are expired on recovery.
- A retry is a **new Execution** with a new ID and a fresh clone. Cancelled and
  Interrupted Executions cannot resume.
- If the process stops mid-operation, durable records and publication state make
  the outcome deterministic on the next start. A Git push that may have
  succeeded is reconciled by exact SHA or ancestry before any retry.

## 8. Retention and cleanup

- Inactive Workspaces are eligible after **14 days** since last use
  (`CODE_FACTORY_WORKSPACE_RETENTION_DAYS`).
- Active and pending Workspaces are never deleted.
- Deleting a Workspace never deletes History, plans, workflow results,
  publication records, or configuration metadata.
- History retention is bounded only by operator storage policy; Code Factory
  does not delete History in the MVP.

## 9. Execution operations

**Launch** requires a signed-in user, a connected GitHub OAuth token, a
connected Atlassian account, an available LLM, and a **launchable Jira status**.
Before claiming the Worker or creating a record, Runtime reads the ticket status
for the signed-in user and rejects the launch when the status is `In Review` or
`Done` (configurable through `CODE_FACTORY_JIRA_NON_LAUNCHABLE_STATUSES`,
semicolon-separated, case-insensitive). The rejections are
`jira_status_not_launchable` (409, with the actual status), `jira_not_connected`
(409), and `jira_status_unavailable` (503, when the status cannot be read —
launches fail closed). The task text always comes from the Jira ticket: Runtime
composes the issue summary, type/priority/status, and description (bounded to
16000 characters; a longer ticket is cut at a paragraph boundary and ends with
an explicit truncation marker instead of a bare character slice); the request's
optional summary is not used, and an issue with no text fails with
`jira_issue_text_unavailable`. The global Worker admits one Execution at a time; a
second launch is rejected with `worker_busy`/`duplicate_execution` and no queued
record is created.

**Cancellation** stops further agent actions, terminates registered child
processes, marks the Execution `Cancelled`, and leaves local uncommitted changes
in the Workspace. It never rolls back a published commit. Cancellation is
refused with `cancellation_unavailable` while publication is in progress
(`publishing_git`, `git_published`, `publishing_jira`); an MCP cancellation in
that window is ignored rather than interrupting the push or the Jira update.
An in-flight configuration wait is finalized as `cancelled`, and the workflow
and active agent-run records are written as `cancelled` even when the task is
hard-stopped (for example an MCP client stopping the tool call). A pending LLM
HTTP call during planning or an agent run is abandoned promptly when
cancellation is requested instead of waiting for its timeout.

Durable JSON writes retry transient `OSError`s (for example Windows sharing
violations) a bounded number of times before reporting a storage error, so a
temporary filesystem hiccup does not lose a state transition.

**Recovery** marks `Running` Executions `Interrupted` on startup and closes any
workflow record still marked `running` (`workflow_finalized_incomplete`), using
`execution_interrupted`, `cancelled`, or the Execution's failure code. If the
Worker lock is held by another process (for example an MCP STDIO server sharing
the storage root) when the server starts, recovery is retried lazily — at most
once every 5 seconds — when the Worker state or a launch is checked, so the
server does not stay `worker_unavailable` after the other process releases the
lock.

**Publication** is Runtime-owned:

- One common commit is created after all blocking gates pass.
- A successful Push is the irreversible publication boundary.
- Jira publication (comment + review/On Hold transition) is independent and
  retryable: `POST /api/executions/{id}/publication/jira/retry`. The success
  path prefers In Review → Done → another review-completion status; blockers
  attempt On Hold only. When the live MCP tool rejects its advertised string
  transition inputs, Runtime tries the object-shaped
  `targetStatus`/`transition` fallback.
- A Jira failure never reopens development and never undoes Git.
- No PR creation, merge, rebase, or force push occurs.

## 10. Security operations

- All protected routes require a server-side session; state-changing routes
  require CSRF and same-origin checks.
- Ownership is enforced on every execution, report, plan, workflow,
  configuration, publication, cancellation, and History request.
- Secrets never enter LLM context, agent reports, logs, History, or Git.
  Submitted secret values are added to the process redactor.
- Secret-bearing configuration targets must be untracked; the Backend writes
  them atomically and `0600` on POSIX, and excludes them in
  `.git/info/exclude`.
- OAuth tokens are encrypted at rest. Disconnect removes the stored token.
- Dependency audits: `uv run --with pip-audit pip-audit` and
  `npm audit --audit-level=low`.

## 11. Incident actions

| Symptom / code | Operator action |
|---|---|
| `llm_unavailable` | Check `/api/readiness` and the configured endpoint/key/model; verify native Tool Calling. Launches stay disabled until ready. |
| `llm_output_truncated` | Raise `CODE_FACTORY_LLM_MAX_TOKENS` (default 8192) or make the agent output more concise; the runtime retries within the plan. |
| `worker_busy` | One Execution is already running. Inspect `/api/worker`; cancel it if appropriate. There is no queue. |
| `init_failed` | Inspect the Execution diagnostics and Workspace; INIT failure prevents the ticket run. Retry is a new Execution. |
| `plan_invalid` | The Planner exhausted five attempts. Inspect plan diagnostics; correct the agent catalog/task or retry. |
| `configuration_unavailable` | No working config file/template exists. Add one to the repository; Code Factory will not invent a format. |
| `review_attempts_exhausted` | Five review/repair rounds failed. Inspect persisted blocking findings; fix the requirement/implementation and retry. |
| Git auth failure / conflict | Not retried automatically. Re-authenticate or resolve the branch state; retry with a new Execution. |
| Jira publication `failed`/`partial` | Git is already published. Use the safe Jira retry endpoint; do not rerun development. |
| Jira transition `jira_upstream_error` / object validation | Runtime tries the bounded object-shape `targetStatus`/`transition` fallback. If it still fails, Git remains published and Jira is retryable; inspect the live MCP tool contract and transition the issue manually if needed. |
| Server restarted | Running Executions are `Interrupted`; inspect History and start a new Execution if needed. |

## 12. Upgrade / release procedure

1. Review `PHASE_11_RELEASE_REPORT.md` and any dependency findings.
2. Back up the storage root and encryption key.
3. Deploy the new build with `uv sync --frozen` and `npm ci && npm run build`.
4. Start the backend and confirm `/api/health` and `/api/readiness`.
5. Confirm History and integrations still load.
6. Run the release verification commands in the release report.

No tag, production deployment, or external release is performed by Code Factory
itself; those remain operator decisions.
