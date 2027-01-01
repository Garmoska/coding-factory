# Code Factory MCP Interface

Code Factory now exposes its Ticket Execution workflow through the Model Context
Protocol (MCP) while keeping the existing Web UI as the same application's first
interface. Both call the same `ExecutionLaunchService` and the same Runtime
(`ExecutionManager`, Planner, Workflow, Publication).

## Endpoints and transports

| Deployment | Transport | Endpoint / command | Identity |
|---|---|---|---|
| Local / personal | MCP STDIO | `python -m code_factory.mcp_server.stdio` | Configured local user / local account; local encrypted credential store |
| Local (optional) | Streamable HTTP (loopback only, dev/test) | `http://127.0.0.1:8000/mcp` | Configured local user |
| Remote / shared | Streamable HTTP | `https://<public-base>/mcp` | OAuth 2.1 access token bound to `https://<public-base>/mcp` |

Deprecated HTTP+SSE is not used. The official Python MCP SDK (`mcp==2.3.0`) is
used for both transports and for the OAuth authorization-server framework.

## Tool

Exactly one tool is exposed:

```text
create_from_ticket(ticket: str, repository: str)
```

- `ticket`: Jira issue key, e.g. `PROJECT-123` (strict `^[A-Z][A-Z0-9_]{0,63}-\d{1,9}$`).
- `repository`: GitHub repository `owner/name` (strict characters; URLs, paths,
  `.`/`..`, credentials, and query syntax are rejected).
- No credentials, tokens, user IDs, or configuration are accepted. Unknown
  arguments are rejected before schema validation.
- Returns structured content (`McpExecutionResult`): `ok`, `execution_id`,
  `ticket`, `repository`, `status`, `phase`, `summary`, `branch`, `commit`,
  `pull_request` (always null in the MVP), `jira`, `error`, `idempotent_replay`,
  `progress_messages`.

The tool resolves the user from the transport's verified identity, resolves
that user's Jira and GitHub credentials internally, verifies GitHub repository
access when GitHub is configured, enforces LLM readiness, and launches the
existing Code Factory Execution. In local STDIO (and loopback HTTP) mode, a
missing Jira/GitHub connection triggers a browser OAuth connect on the user's
machine (temporary loopback callback listener, validated state, tokens stored
encrypted in the shared token store) and the launch is retried once; the
browser wait limit is `CODE_FACTORY_MCP_CONNECT_TIMEOUT_SECONDS` (default 300).
Long-running operations emit MCP progress notifications derived from Execution
phases. A per-user lock plus active
Execution reuse prevents accidental duplicate launches. Timeouts request
cancellation of the Execution started by that call; client cancellation
propagates and cancels it.

## Documentation map

- [ARCHITECTURE.md](ARCHITECTURE.md) — component and service architecture.
- [AUTHENTICATION.md](AUTHENTICATION.md) — users, sessions, MCP OAuth 2.1 flow, tokens.
- [JIRA_SETUP.md](JIRA_SETUP.md) — Atlassian 3LO setup, scopes, site selection.
- [GITHUB_SETUP.md](GITHUB_SETUP.md) — GitHub App registration, permissions, installation.
- [LOCAL_DEPLOYMENT.md](LOCAL_DEPLOYMENT.md) — personal/STDIO/Compose setup.
- [REMOTE_DEPLOYMENT.md](REMOTE_DEPLOYMENT.md) — shared HTTPS multi-user deployment.
- [HARNESS_CONFIGURATION.md](HARNESS_CONFIGURATION.md) — STDIO and remote HTTP harness examples.
- [SECURITY.md](SECURITY.md) — security review, controls, and evidence.
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — common failures and fixes.
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md),
  [FINAL_IMPLEMENTATION_REPORT.md](FINAL_IMPLEMENTATION_REPORT.md) — status and results.
- `PHASE_1_QUALITY_GATE.md` … `PHASE_4_QUALITY_GATE.md` — gate evidence.

## Quick start

Local STDIO (uses `backend/.env` or environment variables; no remote OAuth):

```powershell
cd backend
uv sync
uv run python -m code_factory.mcp_server.stdio
```

Remote HTTP in development (loopback-only, no OAuth):

```powershell
cd backend
uv run uvicorn --factory code_factory.main:create_app --host 127.0.0.1 --port 8000
# MCP client URL: http://127.0.0.1:8000/mcp
```

Remote HTTP with OAuth (production style):

```text
CODE_FACTORY_APP_ENV=production
CODE_FACTORY_MCP_PUBLIC_BASE_URL=https://factory.example.com
CODE_FACTORY_LOCAL_ACCOUNTS_ENABLED=true
CODE_FACTORY_LOCAL_LOGIN_ONE_CLICK_ENABLED=false
```

The client discovers `/.well-known/oauth-protected-resource/mcp` from the 401
`WWW-Authenticate` challenge, registers via `/register` (DCR), completes
`/authorize` in a browser (Code Factory sign-in + consent), and uses the issued
Bearer token on `/mcp`.
