# Troubleshooting

## MCP client gets 404 on `/mcp`

- Check `CODE_FACTORY_MCP_ENABLED=true`.
- In production, set `CODE_FACTORY_MCP_PUBLIC_BASE_URL=https://<host>`; without
  it readiness reports `mcp.http.status = not_configured` and `/mcp` is not
  mounted (fail-closed).
- In development, `/mcp` is available in local mode; request it via
  `http://127.0.0.1:8000/mcp` (loopback Host required).

## MCP client gets 401 / `WWW-Authenticate`

- Remote mode requires OAuth. Follow the `resource_metadata` URL, register (or
  use registered client), sign in, approve, and send `Authorization: Bearer ...`.
- Expired, revoked, family-revoked, or wrong-resource tokens are rejected.
  Re-authorize; refresh tokens rotate.
- Confirm `CODE_FACTORY_MCP_PUBLIC_BASE_URL` matches the URL used by the harness
  (scheme/host/port) so the audience binding matches.

## OAuth authorize page says "Authorization request expired"

Pending authorization requests are short-lived (15 minutes by default) and
single-use. Restart the flow from the harness. Check server clock skew.

## Login page says local account sign-in is not enabled

Set `CODE_FACTORY_LOCAL_ACCOUNTS_ENABLED=true` and create a user:

```powershell
cd backend
uv run python -m code_factory.identity.cli create-user alice --display-name Alice
```

Ensure `CODE_FACTORY_LOCAL_AUTH_ENABLED` is not `false` in production.

## `local_login_disabled` on `POST /api/auth/local-login`

Local accounts are enabled and one-click login is intentionally disabled. Set
`CODE_FACTORY_LOCAL_LOGIN_ONE_CLICK_ENABLED=true` only on trusted single-user
machines, or use `/api/auth/account-login`.

## STDIO server produces no response or protocol errors

- Ensure stdout is not polluted: the entry point logs to stderr only. Do not
  wrap the command in a script that prints to stdout.
- Run `uv run python -m code_factory.mcp_server.stdio` inside `backend/` (or
  install the package) so imports resolve.
- Check stderr for startup errors (e.g. invalid `.env`, missing encryption key).

## Tool returns `Rejected: The LLM endpoint is not available`

`ExecutionLaunchService` requires verified LLM readiness. Configure
`CODE_FACTORY_LLM_BASE_URL`, `CODE_FACTORY_LLM_MODEL`, `CODE_FACTORY_LLM_API_KEY`
and check `GET /api/integrations/llm/readiness`.

## Tool returns `github_not_connected` / `github_repository_not_accessible`

- Connect GitHub for the authenticated user in Settings → Integrations.
- GitHub App: install the App on the account/organization and ensure the
  repository is selected in the installation. Repository access is validated
  against the user's own installations before launch.
- OAuth App: reconnect if the token was revoked/expired.

## Jira: `jira_not_connected` or `atlassian_site_selection_required`

- 3LO mode requires `CODE_FACTORY_ATLASSIAN_3LO_CLIENT_ID`/`SECRET`, a
  registered callback URL (`.../api/integrations/atlassian/callback`), and an
  active Atlassian 3LO connection.
- With multiple accessible sites, open Settings → Integrations → Jira site and
  choose the site (or call `POST /api/integrations/atlassian/sites/select`).
- `invalid_grant` refresh failures delete stored tokens; reconnect Atlassian.

## Jira/GitHub token refresh keeps failing

Refresh is serialized per user with a lock file under
`var/storage/locks/tokens/`. Ensure the storage directory is writable and
persistent across restarts. Temporary upstream errors preserve the stored token
bundle; reconnection errors (`invalid_grant`) require reconnecting.

## Docker Compose: frontend cannot reach backend

- Check `docker compose ps` and backend health (`GET /api/health` through the
  backend container).
- Verify `.env` contains valid values (Compose passes it to the backend). The
  frontend nginx proxies `/api`, `/mcp`, `/oauth/`, `/authorize`, `/token`,
  `/register`, `/revoke`, `/.well-known/` to `backend:8000`.
- Long MCP tool calls need the long proxy read timeout configured in
  `frontend/nginx.conf` and your TLS proxy.

## Storage migration error

- `Unsupported / newer storage schema` means the data directory was written by a
  newer Code Factory build. Do not downgrade against newer storage; restore a
  backup.
- Run `python -m code_factory.storage.migrations --root <storage>` to inspect.

## Tool timeout

`create_from_ticket` waits for the Execution up to
`CODE_FACTORY_MCP_TOOL_TIMEOUT_SECONDS` (default 3600s). On timeout the tool
cancels the Execution it started and returns `mcp_tool_timeout`. A cancelled
`Cancelled` Execution cannot be resumed; retry creates a new Execution.

## The tool call seems stuck while the Execution is running

While the engineering workflow runs, the execution phase stays `agent_workflow`.
Progress notifications now include the active workflow stage (for example
"Engineering workflow: DEVELOPER_AGENT is running (review round 2)") and the
progress value advances from 65 toward 79 as stages complete. Between stages,
and before the first stage starts, the message is "Engineering workflow
running". A long pause on one agent is usually a slow LLM call or a long tool
command, not a hang.

To confirm liveness and follow progress:

1. Look at the JSON log (stderr of the STDIO process, or
   `<storage_root>/logs/code-factory.log`) and filter by the tool call's
   `request_id`, `execution_id`, or `ticket`. Expect
   `mcp_tool_invocation_started`, `mcp_tool_phase_changed` (with `agent_id`,
   `order`, `review_round` for stages), `tool_executed` lines per agent tool
   call, and `workflow_stage_started` / `workflow_stage_completed` /
   `agent_run_finished` (with `duration_ms`) for each stage.
2. `GET /api/executions/{id}/workflow` (or the Web UI monitor) shows completed
   stages plus the currently running agent; the workflow record is rewritten
   at every stage boundary.
3. `workflow_stage_completed` with a `review_verdict` or `tests_passed` marks
   the end of a Reviewer/Tester stage.

`execution_phase_changed` and `execution_finished` show top-level lifecycle
transitions. The same Execution is visible in the Web UI History under the
user that launched it; it is not tied to the MCP session.

## The MCP client moved the call to the background or stopped it

A harness may move a long `create_from_ticket` call to the background after a
timeout; the call keeps running and its final result is still delivered as a
completion notification when the Execution ends. Use the returned
`execution_id` (or the log `execution_id`/`request_id`) to follow it; a Jira
comment may also come from a different earlier Execution for the same ticket
and a different repository, so check the repository/execution id before
assuming the pending call failed.

A result for an Execution that failed after launch is record-backed:
`ok=false`, `execution_id` set, `status` is the real Execution state
(`Failed`/`Cancelled`/...), and `phase`, `branch`, `jira`, `error` come from
the durable Execution record. `status: "Rejected"` with `execution_id: null`
means the launch was refused before any Execution was created.

Stopping a background MCP task sends `notifications/cancelled`; MCP
cancellations are fire-and-forget (no response is sent). Code Factory requests
cancellation of the owned Execution, giving the workflow a short grace period
to unwind and durably finalize its workflow and agent-run records as
`cancelled`, then hard-cancels the task if necessary. In-flight LLM calls are
abandoned promptly when cancellation is requested. While publication is in
progress (`publishing_git`/`git_published`/`publishing_jira`) cancellation is
refused and the call is allowed to finish so a push or Jira update is never
abandoned half-way. The Execution stays `Cancelled` and cannot be resumed;
retry creates a new Execution.

## Atlassian authorization page rejects the redirect URI

`The redirect_uri is not associated with this application` (or
`redirect_uri is not registered for client`) means the `client_id` in the
authorization URL was not registered for that exact `redirect_uri`. In
Atlassian `mcp` mode the client is created by dynamic client registration
(DCR), and Atlassian validates the redirect URI by exact match, including host,
port, and path. Code Factory now persists the public DCR `client_id` per
redirect URI under `var/storage/integrations/atlassian/oauth_clients.json` and
reuses it, so a restarted MCP server or backend keeps using the client that
owns the stored refresh token; a fresh client is registered only for a redirect
URI that has not been registered before. If this error appears:

1. Confirm the running MCP server was restarted after the upgrade (the
   `mcp_stdio_started` log line shows the build).
2. Keep the configured redirect URI stable
   (`CODE_FACTORY_ATLASSIAN_REDIRECT_URI`, default
   `http://localhost:8000/api/integrations/atlassian/callback`). The local
   browser connect uses it first and only falls back to an ephemeral
   `http://127.0.0.1:<port>/...` redirect in `mcp` mode when that port is busy.
3. If your site restricts Rovo MCP domains, ensure the redirect host
   (`localhost` / `127.0.0.1`) is allowlisted in the Atlassian admin console.
4. A refresh token bound to a different DCR client fails with
   `unauthorized_client` (`refresh_token is invalid`); Code Factory now treats
   that as reauthentication required, deletes the stale tokens, and the MCP tool
   starts the browser connect flow on the next call.

Set `CODE_FACTORY_MCP_BROWSER_CONNECT_ENABLED=false` to disable the automatic
browser connect and keep the previous `jira_not_connected`/`github_not_connected`
errors.
