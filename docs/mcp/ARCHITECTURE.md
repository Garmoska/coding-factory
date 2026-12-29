# Code Factory MCP — Architecture

## Layering

```text
Web UI (React) ── session cookie + CSRF ──┐
MCP Harness ── STDIO / Streamable HTTP ───┤
                                          ▼
FastAPI modular monolith
  ├─ api/routes/*                 existing Web API
  ├─ mcp_server/*                 thin MCP adapter + OAuth AS
  │    server.py                  MCPServer, tool, strict args middleware
  │    tool_service.py            validation, progress, timeout, idempotency
  │    principals.py              verified user resolution per transport
  │    oauth_store.py             hashed clients/codes/tokens/families
  │    oauth_provider.py          MCP SDK OAuthAuthorizationServerProvider
  │    oauth_wiring.py            /mcp + metadata/authorize/token/routes
  │    authorize_routes.py        browser login/consent + management API
  │    stdio.py                   local STDIO entry point
  ├─ execution/launch_service.py  shared application service (UI + MCP)
  ├─ execution/service.py         ExecutionManager (unchanged invariants)
  ├─ identity/users.py            multi-user accounts
  ├─ identity/sessions.py         server-side sessions (+ list/revoke)
  ├─ integrations/atlassian/*     existing Remote MCP + new 3LO/REST adapter
  ├─ integrations/github/*        existing OAuth App + new GitHub App adapter
  ├─ integrations/oauth/refresh.py single-flight rotating token refresh
  └─ storage/migrations.py        versioned storage schema migrations
```

## Launch path shared by Web UI and MCP

1. `POST /api/executions` or `create_from_ticket(ticket, repository)` validates
   input.
2. The owner is derived from the session (UI) or the verified OAuth token
   subject / configured local identity (MCP) — never from request/tool input.
3. `ExecutionLaunchService` resolves the user's GitHub token (repository-scoped
   installation token for GitHub App; encrypted OAuth token otherwise).
4. If GitHub is configured, repository access is verified for that user.
5. LLM readiness is checked (launches rejected with `llm_unavailable` when not
   verified).
6. `ExecutionManager.launch_with_planning(...)` runs the unchanged Code Factory
   lifecycle: Jira launch gate, global Worker claim, fresh clone Workspace,
   branch selection, INIT, Planner, engineering workflow, one Runtime commit,
   push, Jira publication.

The MCP adapter adds only: strict two-field schema and unknown-argument
rejection, structured result shaping, progress notifications polled from the
owned Execution phase, per-user idempotency for active duplicate requests,
timeout/cancellation, and error mapping.

## Transports

### STDIO

`code_factory.mcp_server.stdio` builds the same application services and runs
`MCPServer.run_stdio_async()`. Logging goes to stderr (never stdout). It uses the
configured local user and the local encrypted token store; it never requires the
remote MCP OAuth flow.

### Streamable HTTP

The Streamable HTTP endpoint is mounted at `/mcp` in the FastAPI app by
`install_mcp_http` (local mode) or `install_oauth_mcp_http` (remote OAuth mode).
The SDK session manager runs inside the FastAPI lifespan.

- **Local mode** (non-production, no public base URL): no bearer auth; the SDK
  DNS-rebinding transport guard restricts Host/Origin to loopback. Loopback
  binding is documented; production never uses this mode.
- **OAuth mode** (`mcp_http_mode == "oauth"`): authentication middleware
  validates bearer tokens, resource binding is enforced, and SDK OAuth routes
  (`/.well-known/oauth-authorization-server`, `/authorize`, `/token`,
  `/register`, `/revoke`) plus PRM
  (`/.well-known/oauth-protected-resource/mcp`) and the protected `/mcp` route
  are registered on the same FastAPI app. 401 responses carry
  `WWW-Authenticate: Bearer ..., resource_metadata="..."`.

## Configuration modes

| Condition | `mcp_http_mode` | Behaviour |
|---|---|---|
| `mcp_enabled=false` | `disabled` | No `/mcp` route |
| auth disabled, non-production | `local` | Loopback-only unauthenticated `/mcp` with local identity |
| auth enabled, `mcp_public_base_url` set | `oauth` | Full OAuth 2.1 protected `/mcp` |
| auth enabled, no public base URL (e.g. production default) | `misconfigured` | No `/mcp`; readiness reports `not_configured` |

Readiness (`GET /api/readiness`) reports `mcp.http.status` honestly as
`configured`, `local_only`, `disabled`, or `not_configured`, plus `stdio.status`.

## Provider integrations

- **Jira**: `CODE_FACTORY_ATLASSIAN_AUTH_MODE=mcp` keeps the existing per-user
  Atlassian Remote MCP OAuth integration. `=3lo` selects
  `Atlassian3LOAuthService` + `JiraRestAdapter` (per-user 3LO tokens, rotating
  refresh, accessible resources, site selection, Jira REST operations).
- **GitHub**: `CODE_FACTORY_GITHUB_AUTH_MODE=auto` prefers a configured GitHub
  App and otherwise keeps the OAuth App. GitHub App resolves per-user
  installations, verifies repository access, and mints short-lived
  repository-scoped installation tokens (read for metadata, write for Git).

## Persistence

All new state goes through `StorageBackend`:

```text
users/id/<sha256(user_id)>          user accounts (PBKDF2 password hash)
users/identity/<sha256(identity)>   identity -> user ID index
mcp_oauth/clients|requests|codes|access|refresh/<sha256(value)>
meta/storage_schema                 schema version + migration history
locks/tokens/token-<sha256>.lock    cross-process token-refresh mutex
```

Opaque MCP/OAuth tokens and codes are persisted only as SHA-256 hashes; provider
tokens remain Fernet-encrypted in `integrations/<provider>/<sha256(user)>`.
