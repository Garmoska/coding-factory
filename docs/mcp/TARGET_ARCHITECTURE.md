# Code Factory — Target Architecture for MCP Integration

Date: 2026-12-29

## 1. Principles

- The Web UI and MCP are two interfaces over the same application services.
- The MCP server is a thin adapter: transport + tool schema + progress; all
  validation, identity resolution, credential use, and Execution creation stay
  in Code Factory services.
- No existing Web UI endpoint, Execution invariant, or storage contract is
  broken. New capabilities are additive and mode-selected by configuration.

## 2. Layered architecture

```text
┌─────────────────────────────┐   ┌───────────────────────────────┐
│ React Web UI (browser)      │   │ MCP Harness (STDIO / HTTP)     │
│ session cookie + CSRF       │   │ Bearer token (remote OAuth)    │
└──────────────┬──────────────┘   └───────────────┬───────────────┘
               │ /api/*                           │ /mcp (Streamable HTTP)
               ▼                                  ▼  or STDIO process
┌─────────────────────────────────────────────────────────────────────┐
│ FastAPI modular monolith (one deployable app)                       │
│  API routes  │  MCP adapter (code_factory.mcp_server)               │
│               │   - create_from_ticket tool, progress, timeout,     │
│               │     cancellation, idempotency                       │
│               │   - OAuth 2.1 AS provider + PRM/AS metadata         │
│               ▼                                                     │
│  Application services                                               │
│   - ExecutionLaunchService (shared by UI and MCP)                   │
│   - ExecutionManager / Planner / Workflow / Publication (existing) │
│   - UserStore (multi-user accounts) + SessionStore (extended)       │
│   - TokenRefreshCoordinator (single-flight, rotating refresh)       │
│   - McpOAuthStore (hashed opaque tokens, families, revocation)     │
└───────┬──────────────────────┬──────────────────────┬───────────────┘
        ▼                      ▼                      ▼
  Atlassian 3LO          GitHub App             EncryptedTokenStore
  (Jira REST)            (installs + tokens)    (Fernet at rest)
        │                      │                      │
        ▼                      ▼                      ▼
   Atlassian Cloud       GitHub REST API       StorageBackend
                                                  └ JsonFileStorage (MVP)
```

## 3. MCP server modes

### Local / personal (STDIO)

- Entry point: `python -m code_factory.mcp_server.stdio`.
- Transport: MCP STDIO via the official SDK; stdout is reserved for protocol
  messages, all logs go to stderr, secrets never printed.
- Identity: configured local user (`LocalIdentityProvider`) bootstrapped into
  `UserStore`. No remote OAuth is imposed.
- Credentials: local encrypted token store and environment configuration.
- Optional localhost HTTP `/mcp` without OAuth exists only outside production;
  the SDK DNS-rebinding transport guard restricts Host/Origin to loopback.

### Remote / shared (Streamable HTTP)

- Endpoint: `{public_base}/mcp` (Streamable HTTP; no deprecated HTTP+SSE).
- Auth: OAuth 2.1 Authorization Code + PKCE (S256), opaque audience-bound
  tokens issued by Code Factory's built-in authorization server:
  - `/.well-known/oauth-protected-resource/mcp` (RFC 9728)
  - `/.well-known/oauth-authorization-server` (RFC 8414)
  - `/register` (RFC 7591 DCR), `/authorize`, `/token`, `/revoke` (RFC 7009)
  - `/oauth/authorize` human login/consent page (reuses Code Factory sessions)
  - `WWW-Authenticate: Bearer ... resource_metadata="..."` on 401
- Resource binding: tokens record `resource = {public_base}/mcp`, validated by
  the provider and by `AuthSettings(validate_token_resource=True)`.
- Token lifecycle: short-lived access tokens, rotating refresh tokens with
  reuse detection (family revocation), explicit revocation, user disabled check.
- Client ID Metadata Documents are intentionally not advertised; DCR remains
  the compatibility path (clients fall back to DCR when CIMD is not advertised).

## 4. Multi-user model

`User` (`identity/users.py`): internal `user_id`, `auth_identity`, provider,
username, display name, `status` (active/disabled), `created_at`,
`last_login_at`, password hash (PBKDF2-HMAC-SHA256, local accounts only),
policies, non-secret associated integration metadata. The configured local user
is bootstrapped as an active user; additional local accounts are created by an
operator CLI. Sessions, tokens, executions, and integration metadata are all
keyed by `user_id`; every API and MCP call derives the identity from the
verified session or verified access token, never from request input.

## 5. Shared application service

`ExecutionLaunchService` (`execution/launch_service.py`):

1. resolves the user's GitHub credential (per-user; repository-scoped for the
   GitHub App),
2. when GitHub is configured, verifies the connected account/installation can
   access the requested repository,
3. checks LLM readiness,
4. calls `ExecutionManager.launch_with_planning(...)`.

Both `POST /api/executions` and the MCP tool call this service. The MCP tool
adds strict input validation, per-user idempotency for active duplicate
requests, progress notifications polled from the owned Execution phase, a
timeout that cancels the execution it started, and cancellation propagation.
The tool schema exposes exactly `ticket` and `repository`; extra arguments are
rejected before validation.

## 6. Provider integrations

### Jira — Atlassian OAuth 2.0 3LO (selectable mode)

- `CODE_FACTORY_ATLASSIAN_AUTH_MODE=3lo` selects
  `Atlassian3LOAuthService` + `JiraRestAdapter`; default `mcp` keeps the existing
  Remote MCP OAuth integration.
- 3LO flow: authorization code, state validation, `offline_access`, rotating
  refresh tokens persisted atomically by `TokenRefreshCoordinator`, accessible
  resources discovery (`/oauth/token/accessible-resources`), per-user cloud ID
  selection (auto-selected when one site, explicit selection when multiple),
  revocation on disconnect, and Jira REST operations (issue read, comment,
  transitions) using the user's own token.

### GitHub — GitHub App (selectable mode)

- `CODE_FACTORY_GITHUB_AUTH_MODE=auto|oauth_app|github_app`; `auto` prefers a
  configured GitHub App and otherwise keeps the OAuth App.
- GitHub App: browser user authorization, installation discovery (personal and
  organization accounts), user-specific repository access verification before
  launch, short-lived repository-scoped installation tokens for Git CLI
  operations (minimal permissions `contents: write`, `metadata: read`), RS256
  app JWT minted with `cryptography`, user refresh-token support, and
  revocation/disconnect.

## 7. Deployment

- Local: `uvicorn` + Vite or Docker Compose bound to localhost.
- Remote: backend + static frontend behind a TLS-terminating reverse proxy that
  forwards `/api`, `/mcp`, `/oauth`, `/authorize`, `/token`, `/register`,
  `/revoke`, and `/.well-known` to the backend.
- Storage schema migrations run at startup and via CLI
  (`python -m code_factory.storage.migrations`).
- Structured redacted logs and audit events for auth, OAuth, integrations, and
  MCP tool invocations; no tokens or secrets in any log or response.
