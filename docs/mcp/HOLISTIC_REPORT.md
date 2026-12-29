# Code Factory MCP Integration — Holistic Report

Date: 2026-12-29
Repository: `C:\Leonov\coding-factory` (branch `develop`, base commit `5b3223c`)
Status: **All four phases implemented; all four Quality Gates passed; working tree changes not committed.**

---

## 1. Executive summary

The existing Code Factory application — a FastAPI modular monolith with a React
Web UI, Runtime-owned agent planning/workflow, fresh-clone Workspaces, and
Runtime-owned Git/Jira publication — was extended with a first-class MCP
interface without rewriting existing components or weakening architectural
invariants.

Two MCP transports are supported:

- **Local STDIO** for personal deployments (`python -m code_factory.mcp_server.stdio`),
  using the configured local identity and local encrypted credential store with
  no remote OAuth.
- **Remote Streamable HTTP** at `/mcp`, protected by an OAuth 2.1 authorization
  server built on the official Python MCP SDK (`mcp==2.3.0`), with browser-based
  login/consent, PKCE, DCR, resource-bound tokens, rotation/reuse detection, and
  revocation.

Both transports expose exactly one tool, `create_from_ticket(ticket, repository)`.
The Web UI and MCP are now two interfaces over the same
`ExecutionLaunchService` → `ExecutionManager` launch path. Users authenticate
once to Code Factory, connect their own Jira (Atlassian 3LO) and GitHub (GitHub
App) accounts, and the MCP tool resolves that user's credentials internally.

Verification: backend **719 passed, 2 skipped (721 collected)**, ruff
check/format clean; frontend **13 files / 69 tests passed**, lint/typecheck/build
clean. Provider integrations were verified with mocked HTTP transports; no live
external credentials were available or fabricated.

---

## 2. Constraints preserved

- Modular monolith, one deployable app; no queue service introduced.
- One global Worker; launches still reject with `worker_busy` instead of queuing.
- Exactly five Execution states unchanged (`Running`, `Completed`, `Failed`,
  `Cancelled`, `Interrupted`).
- Fresh `git clone` Workspace per Execution; no reuse/worktrees.
- Runtime owns all System Operations; agents never commit/push/transition Jira.
- Successful push remains the publication boundary; no PR creation (tool
  `pull_request` is always `null`).
- Credential isolation: secrets never enter tool arguments, results, LLM
  context, logs, History, or Git; provider tokens encrypted at rest (Fernet);
  MCP OAuth tokens persisted only as SHA-256 hashes.
- Storage behind `StorageBackend`; no business logic depends on JSON file layout.
- Stable user key for ownership; local identity is never presented as SSO; OIDC
  remains honestly `not_configured`.
- Authorization enforced server-side on every API/MCP operation.
- Existing Web UI and its contracts remain operational.

---

## 3. Target architecture

```text
┌──────────────────────────────┐   ┌────────────────────────────────────┐
│ Web UI (React)               │   │ MCP Harness                         │
│ session cookie + CSRF        │   │ STDIO or Streamable HTTP + OAuth    │
└───────────────┬──────────────┘   └────────────────┬───────────────────┘
                │ /api/*                            │ /mcp  (or stdio)
                ▼                                   ▼
┌──────────────────────────────────────────────────────────────────────────┐
│ FastAPI modular monolith                                                 │
│                                                                          │
│  Web API routes                    MCP adapter (code_factory.mcp_server)  │
│  ├─ /api/auth/*                    ├─ server.py     (tool + strict args) │
│  ├─ /api/executions/*              ├─ tool_service  (progress/timeout/   │
│  ├─ /api/integrations/*            │                 idempotency)        │
│  └─ /api/mcp/authorizations        ├─ oauth_provider/store/wiring        │
│                                    ├─ authorize_routes (login/consent)   │
│                                    └─ stdio.py                          │
│                       │                           │                      │
│                       └──────────┬────────────────┘                      │
│                                  ▼                                       │
│  Application services                                                    │
│  ├─ ExecutionLaunchService  (shared launch: creds, repo access, LLM)     │
│  ├─ ExecutionManager / Planner / Workflow / Publication  (existing)      │
│  ├─ UserStore + SessionStore (multi-user accounts + session mgmt)        │
│  ├─ TokenRefreshCoordinator (single-flight rotating refresh)             │
│  └─ McpOAuthStore (hashed clients/codes/tokens/families)                 │
│                                  │                                       │
│  Provider integrations           ▼                                       │
│  ├─ Jira: existing Remote MCP OAuth  |  new Atlassian 3LO + REST        │
│  ├─ GitHub: existing OAuth App      |  new GitHub App (installations)    │
│  └─ EncryptedTokenStore (Fernet) + StorageBackend (JSON + migrations)    │
└──────────────────────────────────────────────────────────────────────────┘
```

### MCP HTTP modes (honest readiness)

| Condition | `mcp_http_mode` | Behaviour |
|---|---|---|
| `CODE_FACTORY_MCP_ENABLED=false` | `disabled` | No `/mcp` |
| auth disabled, non-production | `local` | Loopback-only `/mcp` with local identity (SDK DNS-rebinding guard) |
| auth enabled + `MCP_PUBLIC_BASE_URL` | `oauth` | Full OAuth 2.1 protected `/mcp` |
| auth enabled, no base URL (production default) | `misconfigured` | No `/mcp`; readiness reports `not_configured` |

---

## 4. End-to-end flows

### 4.1 Local STDIO

1. `python -m code_factory.mcp_server.stdio` builds the same application
   services and runs `MCPServer.run_stdio_async()`.
2. Stdout carries only MCP protocol messages; structured JSON logs go to stderr.
3. `resolve_principal` uses `LocalIdentityProvider` (no remote OAuth). If local
   auth is disabled, the tool fails closed.
4. `create_from_ticket` validates `ticket` and `repository`, resolves the local
   user's stored Jira/GitHub credentials internally, and calls
   `ExecutionLaunchService`.

### 4.2 Remote HTTP OAuth

```text
Harness → POST /mcp (no token) → 401 WWW-Authenticate resource_metadata=...
        → GET /.well-known/oauth-protected-resource/mcp
        → GET /.well-known/oauth-authorization-server
        → POST /register  (DCR, redirect URI + scope validation)
        → GET /authorize  (SDK validates client, redirect, scope, PKCE; provider
                           validates resource = {base}/mcp)
        → 302 /oauth/authorize?request_id=...
        → login page (local account) or reuse existing Web session
        → consent page (CSRF, CSP, no-store) → POST approve/deny
        → 302 client redirect_uri?code=...&state=...
        → POST /token (PKCE verifier) → access + rotating refresh token
        → POST /mcp with Bearer token (resource-bound)
        → refresh rotation / reuse detection / /revoke / UI authorization revoke
```

### 4.3 Shared launch path

`ExecutionLaunchService.launch(...)`:

1. Resolve GitHub credential for the user (repository-scoped installation token
   for GitHub App; encrypted OAuth token otherwise).
2. If GitHub is configured, verify the user has access to the requested repo.
3. Verify LLM readiness (reject `llm_unavailable` when unverified).
4. Call existing `ExecutionManager.launch_with_planning(...)`:
   Jira status/text gate → global Worker claim → fresh clone → branch selection
   → INIT → Planner → workflow → Runtime commit/push → Jira publication.

MCP adds: schema/argument strictness, structured result shaping, progress
notifications polled from owned Execution phases, per-user active-execution
idempotency, timeout cancellation, and client-cancellation propagation.

### 4.4 Provider authentication

**Jira (Atlassian 3LO, `atlassian_auth_mode=3lo`)**

- 3LO authorization code + state + `offline_access`.
- Tokens stored encrypted under provider `atlassian_3lo`.
- Refresh serialized per user with async lock + cross-process OS lock file,
  re-read before refresh, atomic persistence of rotated pair.
- Accessible resources discovered → single site auto-selected; multiple sites
  require explicit selection (`atlassian_site_selection_required`).
- Jira REST: issue read/status, ADF comment creation, transition discovery and
  execution; safe error mapping; revocation on disconnect.

**GitHub (GitHub App, `github_auth_mode=auto|github_app|oauth_app`)**

- User authorization + optional refresh; token stored encrypted under
  `github_app`.
- Installations discovered per user (`/user/installations`); suspended ignored;
  repositories discovered per installation.
- Requested repo must appear in an active installation of that user before
  launch (`github_repository_not_accessible` otherwise).
- Installation tokens minted with RS256 App JWT (`cryptography`), scoped to one
  repository, minimal permissions:
  - metadata: `contents: read`, `metadata: read`;
  - Git clone/push: `contents: write`, `metadata: read`.
- Installation tokens cached in memory only; never persisted or logged.

---

## 5. Phase-by-phase deliverables & gates

| Phase | Scope | Key deliverables | Tests added | Gate |
|---|---|---|---|---|
| 1 | MCP server | `launch_service.py`; `mcp_server/{models,tool_service,server,principals,http,stdio}.py`; STDIO + Streamable HTTP; strict tool contract | `test_mcp_tool_service.py`, `test_mcp_protocol.py`, `test_mcp_http.py`, `test_mcp_stdio.py` | **PASSED** |
| 2 | MCP auth | `identity/users.py`, `identity/cli.py`; session listing/revocation; `oauth_store/provider/wiring/authorize_routes.py`; auth/session/MCP-client UI | `test_mcp_oauth.py`, `test_users_sessions.py` | **PASSED** |
| 3 | Jira & GitHub | `oauth/refresh.py`; `atlassian/auth3lo.py`, `rest_adapter.py`; `github/app_jwt.py`, `app_oauth.py`, `app_adapter.py`; sites/select/overview endpoints; Settings UI | `test_token_refresh.py`, `test_jira_3lo.py`, `test_github_app.py` (+ frontend tests) | **PASSED** |
| 4 | Deployment | Dockerfiles, compose, nginx, `.env.example`; `storage/migrations.py`; security review/tests; E2E; all docs | `test_mcp_phase4_e2e.py`, `test_mcp_security.py`, `test_storage_migrations.py`, `test_deployment_artifacts.py` | **PASSED** |

Detailed evidence is in `PHASE_1_QUALITY_GATE.md` … `PHASE_4_QUALITY_GATE.md`.

---

## 6. Component & file inventory

### New backend modules

| File | Responsibility |
|---|---|
| `execution/launch_service.py` | Shared credential resolution, repo access check, readiness check, Execution launch |
| `mcp_server/models.py` | Structured MCP result models |
| `mcp_server/tool_service.py` | Input validation, idempotency, progress polling, timeout/cancellation, result shaping |
| `mcp_server/server.py` | `MCPServer` construction, single tool, strict-argument middleware |
| `mcp_server/principals.py` | Local and verified-token principal resolvers |
| `mcp_server/http.py` | Local Streamable HTTP wiring into FastAPI |
| `mcp_server/stdio.py` | Local STDIO entry point |
| `mcp_server/oauth_store.py` | Hashed clients/requests/codes/tokens/families, rotation, revocation, listing |
| `mcp_server/oauth_provider.py` | SDK OAuth authorization-server provider implementation |
| `mcp_server/oauth_wiring.py` | OAuth routes, PRM, middleware, protected `/mcp`, lifespan |
| `mcp_server/authorize_routes.py` | Browser login/consent pages + MCP authorization management API |
| `identity/users.py` | User model, PBKDF2 hashing, account store, integration metadata |
| `identity/cli.py` | Operator CLI: create/disable/enable/list users |
| `integrations/oauth/refresh.py` | Single-flight rotating token refresh with file lock |
| `integrations/atlassian/auth3lo.py` | Atlassian 3LO service (authorize/exchange/refresh/resources/revoke) |
| `integrations/atlassian/rest_adapter.py` | Jira REST adapter with per-user site selection |
| `integrations/github/app_jwt.py` | RS256 App JWT signing via `cryptography` |
| `integrations/github/app_oauth.py` | GitHub App user authorization/refresh/user lookup/revoke |
| `integrations/github/app_adapter.py` | Installations, repos, access checks, scoped installation tokens |
| `storage/migrations.py` | Versioned storage schema migrations + CLI |

### Modified backend components

- `core/config.py` — MCP, accounts, Jira 3LO, GitHub App settings + validators.
- `main.py` — migrations, users, mode-selected adapters, refresh coordinator,
  shared launch service, MCP wiring and lifespan.
- `api/routes/executions.py` — uses `ExecutionLaunchService`.
- `api/routes/auth.py` — methods, account login, session list/revoke/revoke-all.
- `api/routes/integrations.py` — 3LO/App callbacks, provider keys, sites,
  selection, overview, revoke-and-disconnect.
- `api/routes/health.py` — honest MCP readiness block.
- `identity/sessions.py` — own-session listing/revocation helpers.
- `integrations/atlassian/adapter.py`, `integrations/github/{base,adapter,rest_adapter}.py` —
  use the shared refresh coordinator.
- `integrations/errors.py` — site selection error.
- `configuration/secrets.py`, `tools/__init__.py` — lazy exports fixing a
  pre-existing configuration/tools import cycle exposed by the new import order.
- `workspace/credentials.py` — repository-scoped credential method.
- `backend/.env.example`, `README.md`.

### New deployment artifacts

`backend/Dockerfile`, `frontend/Dockerfile`, `frontend/nginx.conf`,
`docker-compose.yml`, `.env.example` (root).

### Frontend changes

- `api/client.ts` — auth methods/account login, sessions, MCP authorizations,
  integration overview, Jira site selection.
- `App.tsx` — account login, optional detail loading, session/MCP/site actions.
- `LoginPanel.tsx` — local account form with preserved one-click fallback.
- `SettingsPanel.tsx` — active sessions, MCP clients, Jira site selector,
  GitHub account/installations/permissions/repositories, last auth times.
- `App.css` — styling for new panels.

---

## 7. API, tool, and endpoint reference

### MCP tool

`create_from_ticket(ticket: string, repository: string)` → structured
`McpExecutionResult`:

`ok`, `execution_id`, `ticket`, `repository`, `status`, `phase`, `summary`,
`branch`, `commit`, `pull_request` (null), `jira`, `error`, `idempotent_replay`,
`progress_messages`.

### MCP / OAuth paths

- `/mcp` — Streamable HTTP transport
- `/.well-known/oauth-protected-resource/mcp` — RFC 9728 PRM
- `/.well-known/oauth-authorization-server` — RFC 8414 AS metadata
- `/register` — RFC 7591 dynamic client registration
- `/authorize`, `/token`, `/revoke` — OAuth 2.1 endpoints
- `/oauth/authorize`, `/oauth/authorize/login`, `/oauth/authorize/decision` —
  browser login/consent pages

### Web API additions

- `GET /api/auth/methods`
- `POST /api/auth/account-login`
- `GET /api/auth/sessions`
- `POST /api/auth/sessions/revoke`
- `POST /api/auth/sessions/revoke-all`
- `GET /api/mcp/authorizations`
- `POST /api/mcp/authorizations/{family_id}/revoke`
- `GET /api/integrations/atlassian/sites`
- `POST /api/integrations/atlassian/sites/select`
- `GET /api/integrations/overview`

`GET /api/readiness` now also reports `mcp.http.status/endpoint/auth` and
`mcp.stdio.status`.

---

## 8. Security model summary

- **Identity:** derived exclusively from the verified session cookie (Web) or
  verified access token subject / configured local provider (MCP); never from
  tool arguments. Disabled users are rejected on verification.
- **MCP OAuth tokens:** opaque random values stored as SHA-256 hashes;
  resource-bound to `{base}/mcp`; expiry; rotating refresh tokens with reuse
  detection + family revocation; explicit revocation; member tokens invalid
  after revocation.
- **Web sessions:** opaque server-side records; HttpOnly cookie; CSRF and origin
  checks; own-session listing uses non-secret refs; cross-user revoke returns 404.
- **Provider tokens:** Fernet-encrypted at rest; refresh serialized and stored
  atomically; GitHub installation tokens memory-only.
- **Input safety:** strict ticket and `owner/name` regexes reject paths, URLs,
  credentials, query syntax, and `..`; unknown tool arguments rejected with
  JSON-RPC `-32602`; clone base fixed by configuration.
- **Browser safety:** consent pages use `Cache-Control: no-store`, strict CSP,
  frame denial, no-referrer, nosniff; DCR redirect URIs restricted to HTTPS or
  loopback HTTP, no credentials/fragments, max 10.
- **SSRF:** CIMD deliberately not advertised (no fetch of arbitrary client
  metadata URLs); DCR is the compatibility path.
- **Deployment:** production requires HTTPS public base URL; without it `/mcp`
  is not exposed; Compose binds frontend to `127.0.0.1` by default and never
  publishes backend port.
- **Logging:** structured JSON with redaction; passwords/tokens/client secrets
  never logged; tests assert absence of secrets in logs and stored files.

Full review and accepted decisions: `SECURITY.md`.

---

## 9. Configuration summary

Key new environment variables (all with placeholders in `.env.example`):

- **MCP:** `CODE_FACTORY_MCP_ENABLED`, `CODE_FACTORY_MCP_PUBLIC_BASE_URL`,
  `CODE_FACTORY_MCP_AUTH_ENABLED`, `CODE_FACTORY_MCP_REQUIRED_SCOPES`,
  token/refresh/code/request TTLs, `CODE_FACTORY_MCP_TOOL_TIMEOUT_SECONDS`,
  session limits, DCR toggle.
- **Accounts:** `CODE_FACTORY_LOCAL_ACCOUNTS_ENABLED`,
  `CODE_FACTORY_LOCAL_LOGIN_ONE_CLICK_ENABLED`.
- **Jira 3LO:** `CODE_FACTORY_ATLASSIAN_AUTH_MODE=3lo`,
  `CODE_FACTORY_ATLASSIAN_3LO_CLIENT_ID/SECRET/REDIRECT_URI/SCOPES`,
  authorize/token/resources/revoke URLs, API base URL.
- **GitHub App:** `CODE_FACTORY_GITHUB_AUTH_MODE=auto|github_app|oauth_app`,
  `CODE_FACTORY_GITHUB_APP_ID/CLIENT_ID/CLIENT_SECRET/PRIVATE_KEY(_PATH)/SLUG`,
  redirect URL, authorize/token/API/install base URLs.

Existing settings (LLM, sessions, Git/Jira publication, Workspace, tools,
configuration) are unchanged in meaning.

---

## 10. Deployment models

- **Personal / local (`LOCAL_DEPLOYMENT.md`):** uv + Vite or Docker Compose on
  loopback; STDIO MCP; optional loopback HTTP MCP; local encrypted credentials;
  no remote auth dependency.
- **Shared / remote (`REMOTE_DEPLOYMENT.md`):** Compose behind HTTPS reverse
  proxy forwarding `/api`, `/mcp`, `/oauth/`, `/authorize`, `/token`, `/register`,
  `/revoke`, `/.well-known/`; local accounts; per-user Jira/GitHub; persistent
  storage/workspace volumes; health checks; graceful shutdown; restart recovery
  (Running → Interrupted, no auto-resume); storage migrations at startup and via
  CLI.

---

## 11. Verification evidence

Commands and latest results:

```text
cd backend
uv run ruff check src tests                  → All checks passed!
uv run ruff format --check src tests         → 200 files already formatted
uv run pytest                                → 719 passed, 2 skipped (721 collected)

cd frontend
npm run lint                                 → passed
npm run typecheck                            → passed
npm test -- --run                            → 13 files, 69 tests passed
npm run build                                → passed
```

New backend test coverage by area:

| Area | Test files |
|---|---|
| MCP tool/contract/transports | `test_mcp_tool_service.py`, `test_mcp_protocol.py`, `test_mcp_http.py`, `test_mcp_stdio.py` |
| MCP auth/users/sessions | `test_mcp_oauth.py`, `test_users_sessions.py`, `test_mcp_security.py` |
| Token rotation/concurrency | `test_token_refresh.py` |
| Jira 3LO + REST | `test_jira_3lo.py` |
| GitHub App | `test_github_app.py` |
| E2E multi-user + STDIO | `test_mcp_phase4_e2e.py` |
| Migrations/deployment artifacts | `test_storage_migrations.py`, `test_deployment_artifacts.py` |

**Mocked vs live:** all provider/HTTP tests use `httpx.MockTransport` and
deterministic fakes (`FakeGitRunner`, `FakePlannerService`, `FakeAgentWorkflow`,
`FakeJiraIssueStatus/Details`, `FakeReadiness`). Real localhost HTTP and real
subprocess STDIO are used for transport tests. No live Atlassian, GitHub, LLM,
or TLS credentials were used; live provider steps are documented separately.

---

## 12. Known limitations & future improvements

- OIDC/Corporate SSO remains deferred and reported as not configured.
- CIMD is not advertised; only DCR. Future: CIMD with strict public-address
  validation and caching.
- No built-in login rate limiting (recommend reverse-proxy controls).
- Strict reuse detection revokes the family if a client races refresh tokens
  concurrently; clients should serialize refresh.
- Jira comment listing remains unsupported; GitHub PR creation remains out of
  MVP scope.
- GitHub App installation completion uses GitHub's install page plus
  installation re-discovery/refresh.
- Single-process deployment assumptions for Worker lock, JSON storage, and token
  refresh locks.
- JSON storage is the MVP adapter; the migration contract and CLI are ready for
  a database replacement.
- Upstream token revocation on disconnect is best effort; local credentials and
  metadata are always removed.

---

## 13. External configuration checklist for live use

1. HTTPS domain + certificate and reverse proxy (if remote).
2. LLM endpoint, model, API key.
3. Atlassian OAuth 2.0 (3LO) app: client ID/secret, callback URL, scopes
   `read:jira-work write:jira-work offline_access`.
4. GitHub App: App ID, client ID/secret, RSA private key, slug, callback URL;
   permissions Contents read/write + Metadata read; each user installs it.
5. Operator-created local accounts (`python -m code_factory.identity.cli
   create-user`) for shared deployments.
6. Real Fernet token-encryption key and session secret.

---

## 14. Conclusion

Code Factory now has a working, tested MCP interface for both personal STDIO
and multi-user remote OAuth deployments. The MCP adapter remains thin: all
business logic, Execution invariants, provider integrations, and persistence
flow through the existing Code Factory services, now with shared credential
resolution, encrypted per-user provider authentication, and strong
authentication/authorization controls. All four Quality Gates are documented
and passed; remaining items are external credentials/registrations and the
explicitly listed future improvements.
