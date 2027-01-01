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
`backend/.env.example` and `docs/OPERATIONS_RUNBOOK.md`). The tool resolves
Jira/GitHub credentials for the authenticated user, so those connections must
be set up for that user first.

## Further reading

- `docs/mcp/LOCAL_DEPLOYMENT.md`
- `docs/mcp/REMOTE_DEPLOYMENT.md`
- `docs/mcp/AUTHENTICATION.md`
- `docs/mcp/TROUBLESHOOTING.md`
- `docs/mcp/HARNESS_CONFIGURATION.md`

> Note: I did not run the server; this guide is compiled from the documentation.
