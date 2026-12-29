# Code Factory — MCP Implementation Plan

Date: 2026-12-29

## Phase 1 — MCP server (STDIO + Streamable HTTP)

- Extract `ExecutionLaunchService` from the launch route; route and MCP tool use it.
- Add `code_factory.mcp_server`:
  - result models, strict ticket/repository validation, idempotency, progress,
    timeout, cancellation, structured errors;
  - `build_mcp_server` with one tool `create_from_ticket(ticket, repository)`
    and an argument middleware rejecting extra fields;
  - STDIO entry point `python -m code_factory.mcp_server.stdio`;
  - Streamable HTTP wiring into the FastAPI app (`/mcp`) with session-manager
    lifespan integration.
- Tests: tool schema/discovery, input validation, invocation reaching the real
  `ExecutionManager` with injected fakes, structured result/error, progress,
  timeout/cancellation, idempotency, STDIO startup, Streamable HTTP transport.

## Phase 2 — MCP user authentication and authorization

- Add `UserStore` (internal user IDs, status, timestamps, password hashes,
  integration metadata) and local-account login API/CLI.
- Extend `SessionStore` with own-session listing/revocation; add API routes.
- Implement `McpOAuthStore` + `CodeFactoryOAuthProvider` (opaque hashed tokens,
  PKCE, refresh rotation with reuse detection, revocation, audience/resource
  binding, expiry, disabled-user check).
- Wire SDK auth routes, PRM/AS metadata, 401 `WWW-Authenticate`, and human
  login/consent pages; reuse Web UI session cookie.
- Add login/logout/session-management/MCP-authorization UI.
- Tests: browser-style OAuth flow, discovery metadata, 401 challenge, invalid/
  expired/revoked token rejection, audience validation, cross-user denial,
  STDIO unaffected, Web UI still green.

## Phase 3 — Per-user Jira and GitHub

- `TokenRefreshCoordinator`: per-(provider,user) single-flight with re-read and
  cross-process lock file; atomic rotated-token persistence.
- Jira 3LO: `Atlassian3LOAuthService`, `JiraRestAdapter`, site selection
  endpoints/UI, revocation, metadata; adapt Atlassian connect/callback routes.
- GitHub App: JWT signing, user OAuth exchange/refresh, installation and
  repository discovery, access verification before launch, scoped installation
  tokens, revocation, metadata; adapt GitHub routes; mode auto/oauth_app/app.
- Tests: rotating refresh + concurrency, multi-site selection, revoke/reconnect,
  GitHub App auth/installations/repo permissions/token expiry, credential
  isolation, mocked end-to-end launch with per-user credentials.

## Phase 4 — Hybrid deployment and production readiness

- Dockerfiles, docker-compose, nginx reverse proxy for `/api`, `/mcp`, OAuth
  paths; health checks; persistent volumes; graceful shutdown (existing lifespan).
- Storage schema migrations module + CLI + startup execution.
- Extended `.env.example` and all `docs/mcp/*` documentation.
- Security review (OAuth, tokens, refresh rotation, sessions, isolation, input
  validation/SSRF, logging, CORS, HTTPS, localhost binding, concurrency) and
  tests for unsafe ticket/repository input and secret non-exposure.
- End-to-end tests: two users, remote MCP OAuth, per-user mocked Jira/GitHub,
  isolated `create_from_ticket` results, STDIO independent path.
- Quality-gate documents, implementation status, final report.

## Test strategy

- Unit tests with mocked HTTP (`httpx.MockTransport`) for provider flows.
- Route/protocol tests with FastAPI `TestClient` for OAuth and UI contracts.
- Real local HTTP server tests for the MCP Streamable HTTP client transport.
- Subprocess + SDK stdio client for local STDIO startup.
- Reuse existing fakes (`FakeGitRunner`, `FakeCredentialProvider`,
  `FakePlannerService`, `FakeJiraIssueStatus/Details`, `FakeReadiness`) so MCP
  tests reach the real ExecutionManager without network access.
- Live provider tests are not run (no credentials); all provider tests are
  explicitly mocked; docs list exact external setup steps.

## Security considerations

- Never accept credentials, tokens, user IDs, or configuration from tool input.
- Opaque random tokens stored as SHA-256 hashes; refresh rotation + reuse
  detection; explicit revocation; resource/audience binding.
- Fernet-encrypted provider tokens at rest; secrets never in logs/responses.
- Strict ticket/repository regexes prevent path/URL/CLI injection; clone base is
  fixed configuration; repository access verified against the user's account.
- Redirect URIs restricted to HTTPS or loopback HTTP; OAuth state + PKCE; CSRF
  on browser actions; CSP/no-store on consent pages.
- CIMD fetch intentionally not implemented (avoids server-side fetch/SSRF);
  DCR is enabled with scope/redirect validation.
- Production remote HTTP auth requires a public HTTPS base URL; unauthenticated
  local HTTP is development-only and loopback-restricted.
