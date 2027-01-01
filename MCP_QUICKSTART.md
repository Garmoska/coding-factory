# Running Code Factory as an MCP Server — Quick Guide

Based on `README.md`, `docs/mcp/README.md`, and `docs/mcp/HARNESS_CONFIGURATION.md`.
See those documents for full details.

## What MCP gives you

- One tool: `create_from_ticket(ticket, repository)`, e.g.
  `ticket="PROJECT-123"`, `repository="company/project"`. It launches a normal
  Code Factory Execution and returns a structured result (`ok`, `execution_id`,
  `status`, `branch`, `commit`, `jira`, etc.).
- The tool accepts **no credentials or tokens**. It resolves the signed-in
  user's Jira and GitHub connections internally.

## Option 1 — Local STDIO (simplest)

Uses `backend/.env` (same config as the web app). Run:

```powershell
cd backend
uv sync
uv run python -m code_factory.mcp_server.stdio
```

Point your MCP client at it with a command-based config, e.g.:

```json
{
  "mcpServers": {
    "code-factory": {
      "command": "uv",
      "args": ["run", "--directory", "C:/Leonov/coding-factory/backend", "python", "-m", "code_factory.mcp_server.stdio"],
      "env": { "CODE_FACTORY_APP_ENV": "development" }
    }
  }
}
```

Stdout is protocol-only; logs go to stderr. This mode uses the configured local
user and local encrypted credential store — no remote OAuth.

## Option 2 — Streamable HTTP, loopback dev (no OAuth)

```powershell
cd backend
uv run uvicorn --factory code_factory.main:create_app --host 127.0.0.1 --port 8000
```

Client URL: `http://127.0.0.1:8000/mcp`. Uses the configured local user.

## Option 3 — Remote HTTP with OAuth 2.1 (production style)

Set:

```text
CODE_FACTORY_APP_ENV=production
CODE_FACTORY_MCP_PUBLIC_BASE_URL=https://factory.example.com
CODE_FACTORY_LOCAL_ACCOUNTS_ENABLED=true
CODE_FACTORY_LOCAL_LOGIN_ONE_CLICK_ENABLED=false
```

Client URL: `https://<public-base>/mcp`. Modern MCP clients handle discovery
automatically: 401 → `/.well-known/oauth-protected-resource/mcp` → dynamic
client registration (`/register`) → `/authorize` in browser (sign in to Code
Factory and consent to `mcp:tools`) → `/token` with PKCE → then send
`Authorization: Bearer <token>` to `/mcp`.

## Before you run it

You still need the normal backend configuration in `backend/.env`: session
secret, token-encryption key, LLM endpoint, and Jira/GitHub OAuth settings (see
`backend/.env.example` and `docs/OPERATIONS_RUNBOOK.md`).

In local STDIO (and loopback HTTP) mode you do **not** need to start the
backend or frontend just to connect Jira or GitHub. If the configured local
user has no stored connection (or reauthentication is required),
`create_from_ticket` opens the system browser for the normal OAuth consent,
handles the loopback callback itself, stores the encrypted tokens in the same
`var/storage` token store the Web UI uses, and then continues the launch. The
wait limit is `CODE_FACTORY_MCP_CONNECT_TIMEOUT_SECONDS` (default 300 s); set
`CODE_FACTORY_MCP_BROWSER_CONNECT_ENABLED=false` to disable the automatic
browser connect. The listener accepts only a loopback `http://` redirect URI
and validates the single-use state; codes and tokens are never logged or
returned.

Notes:
- Atlassian `mcp` mode (the default, dynamic client registration) falls back
  to an ephemeral loopback port when the configured callback port is busy.
- Atlassian `3lo` mode and GitHub OAuth App mode have a pre-registered redirect
  URI (`http://localhost:8000/...` by default), so that port must be free when
  connecting from MCP (stop a running backend first).
- Remote HTTP MCP with OAuth runs on a server, not the user's machine; connect
  Jira/GitHub through the Web UI there.

## Further reading

- `docs/mcp/LOCAL_DEPLOYMENT.md`
- `docs/mcp/REMOTE_DEPLOYMENT.md`
- `docs/mcp/AUTHENTICATION.md`
- `docs/mcp/TROUBLESHOOTING.md`
- `docs/mcp/HARNESS_CONFIGURATION.md`

> Note: I did not run the server; this guide is compiled from the documentation.
