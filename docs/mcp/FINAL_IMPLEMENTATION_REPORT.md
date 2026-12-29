# Code Factory — Final MCP Implementation Report

Date: 2026-12-29

## 1. Final architecture

Code Factory remains a modular monolith (FastAPI + React, storage behind
`StorageBackend`). The MCP server is a thin adapter inside the same application:
it resolves the verified user, calls the shared `ExecutionLaunchService` (also
used by the Web launch route), and returns structured results. Existing
Execution invariants are unchanged (one global Worker, five states, fresh clone,
Runtime-owned Git/Jira publication, no PRs).

Layers: Web API + MCP adapter → application services (`ExecutionLaunchService`,
`ExecutionManager`, `UserStore`, `SessionStore`, `TokenRefreshCoordinator`,
`McpOAuthStore`) → provider integrations (Atlassian 3LO/REST, GitHub App,
existing OAuth/Remote MCP modes, encrypted token store) → storage adapter
(atomic JSON + schema migrations).

See `ARCHITECTURE.md` and `TARGET_ARCHITECTURE.md`.

## 2. Implemented features

- Local MCP over STDIO (`python -m code_factory.mcp_server.stdio`) with local
  identity/credentials and protocol-only stdout.
- Remote MCP over Streamable HTTP at `/mcp` (no HTTP+SSE) with OAuth 2.1
  Authorization Code + PKCE, PRM/AS metadata, DCR, browser login/consent, token
  rotation/revocation, audience binding, and 401 `WWW-Authenticate` challenges.
- One tool `create_from_ticket(ticket, repository)` accepting exactly two
  business inputs, with strict validation, unknown-argument rejection,
  structured results/errors, progress notifications, timeout/cancellation, and
  active-execution idempotency.
- Multi-user local accounts (PBKDF2-HMAC-SHA256), server-side sessions,
  own-session listing/revocation, active MCP client authorization management.
- Per-user Jira: selectable Atlassian 3LO + Jira REST (site discovery and
  selection, rotating refresh tokens with single-flight), plus existing Remote
  MCP OAuth mode.
- Per-user GitHub App (preferred; RS256 JWT, user authorization + refresh,
  installations, repository access verification, minimal repo-scoped
  installation tokens) plus existing OAuth App mode.
- Storage schema migrations (startup + CLI), Docker/Docker Compose/nginx
  deployment artifacts, extended `.env.example` templates, complete docs.

## 3. New and modified components

**New**

- `backend/src/code_factory/mcp_server/` (`models.py`, `tool_service.py`,
  `server.py`, `principals.py`, `http.py`, `stdio.py`, `oauth_store.py`,
  `oauth_provider.py`, `oauth_wiring.py`, `authorize_routes.py`)
- `backend/src/code_factory/execution/launch_service.py`
- `backend/src/code_factory/identity/users.py`, `identity/cli.py`
- `backend/src/code_factory/integrations/oauth/refresh.py`
- `backend/src/code_factory/integrations/atlassian/auth3lo.py`, `rest_adapter.py`
- `backend/src/code_factory/integrations/github/app_jwt.py`, `app_oauth.py`,
  `app_adapter.py`
- `backend/src/code_factory/storage/migrations.py`
- `backend/Dockerfile`, `frontend/Dockerfile`, `frontend/nginx.conf`,
  `docker-compose.yml`, root `.env.example`
- Backend tests: `test_mcp_tool_service.py`, `test_mcp_protocol.py`,
  `test_mcp_stdio.py`, `test_mcp_http.py`, `test_mcp_oauth.py`,
  `test_users_sessions.py`, `test_token_refresh.py`, `test_jira_3lo.py`,
  `test_github_app.py`, `test_mcp_phase4_e2e.py`, `test_mcp_security.py`,
  `test_storage_migrations.py`, `test_deployment_artifacts.py`,
  `http_server.py`, `stdio_fixture_server.py`, `stdio_e2e_fixture.py`
- Frontend tests: `features/settings/AccountPanels.test.tsx`,
  `api/accountClient.test.ts`
- Docs: `docs/mcp/*` (19 files)

**Modified**

- `core/config.py` (MCP, accounts, Jira 3LO, GitHub App settings/validators)
- `main.py` (wiring, migrations, users, adapters by mode, MCP HTTP/lifespan)
- `api/routes/executions.py` (uses shared launch service)
- `api/routes/auth.py` (methods, account login, session management)
- `api/routes/integrations.py` (3LO/App callbacks, provider keys, sites,
  selection, overview, revocation)
- `api/routes/health.py` (honest MCP readiness block)
- `identity/sessions.py` (list/revoke own sessions)
- `integrations/oauth/refresh.py` integration in existing GitHub/Atlassian
  adapters; `integrations/github/{base,adapter,rest_adapter}.py`
- `integrations/atlassian/adapter.py`, `integrations/errors.py`
- `tools/__init__.py`, `configuration/secrets.py` (import-cycle fix)
- `workspace/credentials.py` (repository-scoped token method)
- Frontend: `api/client.ts`, `App.tsx`, `LoginPanel.tsx`, `SettingsPanel.tsx`,
  `App.css`
- `backend/.env.example`, `tests/test_phase11_hardening.py` (route audit)

## 4. MCP endpoint and tool descriptions

- STDIO: `python -m code_factory.mcp_server.stdio`
- Streamable HTTP: `/mcp` (protected by OAuth when
  `CODE_FACTORY_MCP_PUBLIC_BASE_URL` is configured or in production)
- OAuth discovery: `/.well-known/oauth-protected-resource/mcp`,
  `/.well-known/oauth-authorization-server`
- OAuth endpoints: `/register`, `/authorize`, `/token`, `/revoke`
- Human pages: `/oauth/authorize`, `/oauth/authorize/login`,
  `/oauth/authorize/decision`
- Tool: `create_from_ticket(ticket, repository)` — structured result with
  execution ID, ticket, repository, status, phase, summary, branch, commit, PR
  (null), Jira publication summary, error details, idempotent replay flag,
  progress messages.

## 5. Authentication architecture

- Users: `user_id`, `auth_identity`, provider, status, timestamps, salted
  PBKDF2 password hash (local accounts), policies, non-secret integrations.
- Web sessions: opaque server-side records, HttpOnly cookie, CSRF, origin
  checks, idle/absolute expiry, own-session listing/revocation.
- Remote MCP OAuth: official SDK auth framework (mcp 2.3.0) implementing OAuth
  2.1 + PKCE (S256), RFC 9728/8414/8707/7591/7009; opaque hashed tokens; access
  expiry; rotating refresh with reuse detection/family revocation; resource
  binding; disabled-user rejection; CIMD not advertised (DCR path).
- STDIO: local identity provider and local encrypted credentials; no OAuth.
- Details: `AUTHENTICATION.md`.

## 6. Jira integration details

- Mode `mcp` (default): existing Atlassian Remote MCP OAuth 2.1/DCR.
- Mode `3lo`: Atlassian OAuth 2.0 3LO authorization code with state and
  `offline_access`, per-user tokens, rotating refresh tokens serialized with
  async + cross-process lock and atomic persistence, accessible-resource
  discovery, automatic single-site or explicit per-user site selection, Jira
  REST issue/status/comment/transitions, error mapping, revocation/reconnect.
- Setup and scopes: `JIRA_SETUP.md`.

## 7. GitHub integration details

- Mode `auto` (default) prefers GitHub App when configured, else OAuth App;
  explicit `github_app`/`oauth_app` selectable.
- GitHub App: user authorization with refresh, installation discovery
  (personal/organization, suspended filtered), repository discovery and
  per-user access verification before launch, short-lived repo-scoped
  installation tokens (metadata read: contents read + metadata read; Git:
  contents write + metadata read), in-memory cache, in-memory RS256 App JWT
  via `cryptography`, revocation/disconnect, metadata.
- Setup and permissions: `GITHUB_SETUP.md`.

## 8. Local deployment instructions

`LOCAL_DEPLOYMENT.md`: native uv/Vite, STDIO MCP, optional loopback HTTP,
Docker Compose bound to `127.0.0.1:8080` (backend port not published),
persistent volumes, health checks, graceful shutdown, storage migrations.

## 9. Remote deployment instructions

`REMOTE_DEPLOYMENT.md`: production env template, HTTPS reverse proxy routes,
account creation CLI, Jira/GitHub callbacks, TLS requirements, isolation,
recovery and migration operations.

## 10. Automated test results

- Backend: **721 tests collected — 719 passed, 2 skipped** (`uv run pytest`, CI-scope skips are existing platform-conditional tests);
  `uv run ruff check src tests` passed; `uv run ruff format --check src tests`
  passed (200 files formatted).
- Frontend: **13 test files / 69 tests passed** (`npm test -- --run`);
  `npm run lint`, `npm run typecheck`, `npm run build` passed.
- New test coverage: MCP protocol/stdio/HTTP/OAuth (incl. real local HTTP and
  subprocess STDIO), users/sessions, rotating/concurrent token refresh, Jira
  3LO + REST, GitHub App JWT/OAuth/installations/tokens, security (config,
  logging, hashing, CIMD, production fail-closed), storage migrations,
  deployment artifacts, two-user remote OAuth E2E, STDIO full Execution E2E.
- **Mocked vs live:** all provider tests use `httpx.MockTransport` and existing
  deterministic doubles; no live Atlassian, GitHub, LLM, or TLS credentials were
  used. `test_mcp_oauth.py`, `test_jira_3lo.py`, `test_github_app.py`,
  `test_mcp_phase4_e2e.py` are explicitly mocked integration tests.

## 11. Quality Gate results

- Gate 1: PASSED (`PHASE_1_QUALITY_GATE.md`)
- Gate 2: PASSED (`PHASE_2_QUALITY_GATE.md`)
- Gate 3: PASSED (`PHASE_3_QUALITY_GATE.md`)
- Gate 4: PASSED (`PHASE_4_QUALITY_GATE.md`)

## 12. Security review findings

No unresolved critical or high-severity findings in the reviewed scope. Controls
and accepted decisions are documented in `SECURITY.md`:
- CIMD not advertised (avoids server-side metadata fetch/SSRF); DCR validated.
- Local accounts are not SSO; enable accounts + disable one-click + HTTPS for
  shared use; no built-in login rate limiting (use proxy controls).
- Single-process deployment assumptions (one Worker, shared JSON storage locks).
- Best-effort upstream revocation on disconnect; local encrypted credentials and
  metadata always removed.
- Refresh-token reuse revokes the family (standard rotation behavior).

## 13. Remaining external configuration requirements

- HTTPS domain + certificate and reverse proxy configuration.
- LLM endpoint/model/API key.
- Atlassian 3LO app: client ID/secret, callback URL, scopes.
- GitHub App: App ID, client ID/secret, RSA private key, slug, callback URL,
  installation by each user.
- Operator-created local user accounts for shared deployments.
- Real provider credentials to run live (non-mocked) verification.

## 14. Known limitations and future improvements

- OIDC/Corporate SSO adapter remains deferred (reported not configured).
- CIMD (with strict public-address validation) is a future enhancement; DCR is
  supported.
- MCP refresh reuse detection is strict (concurrent refresh with the same token
  forces re-authorization); clients should serialize refresh.
- Jira comment listing remains unsupported; GitHub PR creation remains out of
  MVP scope (`pull_request` is always null).
- GitHub App installation completion relies on GitHub's install page plus
  status/installation re-discovery; a dedicated install callback could be added.
- JSON storage is the MVP adapter; the migration contract and startup runner are
  ready for a database replacement. No external queue service is introduced.
- Login rate limiting is recommended at the reverse proxy.
