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
