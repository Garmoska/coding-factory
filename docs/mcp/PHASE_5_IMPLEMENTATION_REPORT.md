# Code Factory MCP — Phase 5 Implementation Report

Date: 2026-12-29
Repository: `C:\Leonov\coding-factory`
Branch: `develop`
Baseline HEAD: `5b3223c0e0e7752c95bec6415101a2b2825ab1f0`
Baseline checkpoint commit: `27e63d1dd8bdb306975dc87f8e9e998421a75fe5`
Phase 5 validation commit: `f7168e58e0617ad9a86c7917bd595ba048743bc9`
Final git state: clean (only ignored local `.env`, caches, build output remain).

## 1. Overall assessment

Code Factory MCP is **functionally secure, interoperable, and operationally
ready for local/personal use and for mocked-verified shared deployment**, with
no remaining Critical or High security finding. The Phase 5 audit independently
verified the implementation, found and fixed 13 defects (2 High, 7 Medium,
4 Low), added 37 reproducible tests, and re-ran the full regression suite.

**Overall Phase 5 status: BLOCKED (offline/app-level validation PASSED;
live external dependency validation BLOCKED).** Live Jira 3LO, live GitHub
App, a real third-party MCP harness tool call, and the containerized
Docker/nginx runtime could not be executed because the required credentials,
trust approval, and/or binaries are unavailable in this environment. All
reproducible offline, mocked, and local-application validation passed. See
`PHASE_5_FINAL_QUALITY_GATE.md` for the criterion-level status.

## 2. Git checkpoint and commit hashes

- Initial HEAD (Stage 0): `5b3223c0e0e7752c95bec6415101a2b2825ab1f0`
- Stage 0 checkpoint (Phases 1–4): `27e63d1dd8bdb306975dc87f8e9e998421a75fe5`
  (`checkpoint: complete Code Factory MCP phases 1-4`)
- Phase 5 validation commit: `f7168e58e0617ad9a86c7917bd595ba048743bc9`
  (`test: validate Code Factory MCP security and interoperability`)
- A follow-up docs commit records the validation commit hash above (it does
  not change code or tests).
- Nothing was pushed to any remote.

## 3. Baseline test results (before Phase 5 changes)

| Command | Result |
|---|---|
| `uv run ruff check src tests` | All checks passed |
| `uv run ruff format --check src tests` | 200 files already formatted |
| `uv run pytest --tb=no` | **719 passed, 2 skipped** (99.15 s) |
| Frontend lint / typecheck | passed |
| `npm test -- --run` | 13 files, 69 tests passed |
| `npm run build` | passed |
| `pip-audit` | 0 known vulnerabilities |
| `npm audit --audit-level=low` | 0 vulnerabilities |
| `bandit -q -r src -ll` | no Medium/High findings |

Details and secret-scan results: `PHASE_5_BASELINE.md`.

## 4. Defects discovered and corrected

| ID | Severity | Defect | Correction |
|---|---|---|---|
| D1 | High | Production remote deployment template/docs omitted `CODE_FACTORY_LOCAL_AUTH_ENABLED=true`: production local-account Web login returned 403 and readiness reported not configured/misconfigured, while `/oauth/authorize/login` still accepted passwords (inconsistent control). | Added the flag to root `.env.example`, `REMOTE_DEPLOYMENT.md`, `LOCAL_DEPLOYMENT.md`, backend example note; OAuth login now requires `local_auth_effective and local_accounts_enabled`; readiness reports `local/misconfigured` when inconsistent. |
| D2 | High | Windows JSON storage consistency: concurrent writes to the same key could fail with `PermissionError` from `os.replace`, and `Path.resolve()` intermittently returned a `\\?\` extended-length path causing a false path-escape `StoragePathError`. | Serialized writes/deletes with an in-process lock; retry `PermissionError` on replace; normalize Windows extended-length prefixes before containment check. Atomic replacement still preserves old data on failure. |
| D3 | Medium | No application-level login rate limiting (password guessing/spraying) on Web or OAuth login. | Added `LoginThrottle` (sliding window, per-username + per-peer limits, configurable settings, `429` + `Retry-After`), shared by `/api/auth/account-login` and `/oauth/authorize/login`, reset on success. |
| D4 | Medium | Disabling an account stopped new logins and MCP tokens but left existing Web sessions usable. | `require_session` verifies active account, deletes session, returns `401 account_disabled`. |
| D5 | Medium | DCR OAuth client secrets were stored in plaintext JSON at rest. | Encrypt client secret with Fernet (`client_secret_encrypted`); refuse confidential registration when token encryption is unavailable; public clients unaffected. |
| D6 | Medium | Origin validation trusted client-supplied `X-Forwarded-Proto` and could reject valid HTTPS origins behind a TLS proxy that forwarded `http`. | Rewrote `check_origin` to ignore forwarded headers entirely, reject `null`/credentialed/path origins, compare same host + explicit ports, tolerate scheme default differences behind TLS termination. |
| D7 | Medium | Production readiness reported `ready` even when MCP auth was misconfigured (no public base URL). | Added `checks.mcp_http = not_configured` failure in misconfigured mode; readiness is `503 not_ready` unless storage, identity, and MCP configuration are valid. |
| D8 | Medium | MCP timeout/cancellation could miss an Execution record created late by the worker thread, orphaning a `Running` Execution and holding the global Worker; controller-registration race could ignore cancellation. | Poll up to 2 s for the owned record after cancel; `ExecutionManager.launch` honours an already-cancelled record; `cancel()` signals live controllers even when already cancelled. |
| D9 | Medium | GitHub App repository access denial mapped to `github_not_connected` instead of `github_repository_not_accessible`, masking permission failures. | Added explicit mapping for `IntegrationResourceNotFound` / `IntegrationPermissionDenied` in `ExecutionLaunchService._resolve_github_token`. |
| D10 | Low | GitHub App repository URL path segments were not quoted and pagination `Link` URLs were followed without origin validation (both GitHub adapters). | Quoted owner/repo path segments; reject pagination links outside configured API base. |
| D11 | Low | Unknown-username login timing differed from wrong-password path. | Dummy PBKDF2-HMAC-SHA256 work for unknown users. |
| D12 | Low | Missing browser/API security headers, no-store on auth/MCP APIs, nginx CSP/frame protection, production CORS template still listing localhost. | Added FastAPI security headers middleware + no-store for auth/MCP/oauth; nginx CSP/X-Frame-Options/Permissions-Policy; production `.env.example` CORS empty. |
| D13 | Low | RFC 9207 `iss` was not emitted in authorization responses nor advertised. | Approve/deny redirects include `iss` equal to metadata `issuer`; metadata advertises `authorization_response_iss_parameter_supported: true`. |

All 13 defects are fixed and covered by new tests.

## 5. Corrections implemented (files)

- `backend/src/code_factory/identity/throttle.py` (new) — login throttle.
- `backend/src/code_factory/core/config.py` — login throttle settings/validators.
- `backend/src/code_factory/api/security.py` — session-active check, hardened
  origin check, login throttle integration.
- `backend/src/code_factory/api/errors.py` — optional response headers.
- `backend/src/code_factory/api/routes/auth.py` — throttle on account login.
- `backend/src/code_factory/identity/users.py` — equalized unknown-user PBKDF2.
- `backend/src/code_factory/api/routes/health.py` — honest readiness.
- `backend/src/code_factory/mcp_server/authorize_routes.py` — throttle plus
  local-auth gating on OAuth login; RFC 9207 `iss`.
- `backend/src/code_factory/mcp_server/oauth_store.py` — encrypted client
  secrets.
- `backend/src/code_factory/mcp_server/oauth_provider.py` — registration error
  mapping.
- `backend/src/code_factory/mcp_server/oauth_wiring.py` — cipher wiring; RFC
  9207 metadata endpoint.
- `backend/src/code_factory/mcp_server/tool_service.py` — timeout/late-record
  cancellation polling.
- `backend/src/code_factory/execution/service.py` — cancellation race handling.
- `backend/src/code_factory/execution/launch_service.py` — inaccessible-repo
  error mapping.
- `backend/src/code_factory/integrations/github/app_adapter.py` — path quoting,
  pagination link validation.
- `backend/src/code_factory/integrations/github/rest_adapter.py` — pagination
  link validation.
- `backend/src/code_factory/storage/filesystem.py` — write lock, replace retry,
  Windows extended-path normalization.
- `backend/src/code_factory/main.py` — throttle instance, security headers
  middleware.
- `frontend/nginx.conf` — CSP, frame denial, Permissions-Policy.
- `.env.example`, `backend/.env.example`, `docs/mcp/REMOTE_DEPLOYMENT.md`,
  `docs/mcp/LOCAL_DEPLOYMENT.md`, `docs/mcp/SECURITY.md` — configuration and
  security documentation.
- New tests: `backend/tests/test_phase5_interop.py`,
  `test_phase5_security.py`, `test_phase5_multiuser.py`,
  `test_phase5_providers.py`, `test_phase5_deployment.py`.
- New reports: this file and `PHASE_5_*.md`.

## 6. Security findings and resolution

No Critical finding. Discovered High: D1 (deployment auth misconfiguration) and
D2 (Windows storage consistency) — both fixed. Discovered Medium: D3–D9 — all
fixed. Low: D10–D13 — all fixed. Dependency scans clean. Remaining accepted
decisions (documented in `SECURITY.md`): CIMD not advertised (SSRF avoidance),
strict refresh reuse detection revoking families, single-process deployment
locks/throttle, best-effort upstream revocation, no built-in password reset.
No security control was weakened to make a test pass.

## 7. MCP interoperability results

- Latest spec: 2026-07-28; SDK 2.3.0.
- STDIO: real subprocess, official SDK and raw JSON-RPC; stdout protocol-only;
  clean EOF shutdown rc 0; exact schema; fail-closed for disabled auth/user;
  missing credentials structured rejection.
- Streamable HTTP: real localhost HTTP; initialize/list/call; unknown/mistyped
  arguments rejected; `-32602` extras; parse error `-32700`; wrong audience
  `401`; insufficient scope `403`; unknown/expired/DELETE session `404`;
  cross-user stateful session rejected `404`; concurrent clients pass.
- Claude Code CLI 2.1.358 harness: isolated-config health check refused to
  start the server in an untrusted folder; no live harness tool call —
  **NOT TESTED / BLOCKED**. Full details: `PHASE_5_1_MCP_INTEROPERABILITY.md`.

## 8. OAuth test results

All Stage 2 negative/positive cases in `test_phase5_security.py` passed:
PKCE required/S256 only, redirect URI registration restrictions, scope/grant
validation, single-use/expiry/PKCE-bound codes, wrong redirect/verifier,
cross-client refresh rejection, revocation, concurrent refresh (one winner,
family revoked), disabled user rejection, wrong resource/scope tokens,
encrypted client secrets, RFC 9207, Web session/cookie/CSRF/origin/security
headers, login rate limiting. Details: `PHASE_5_2_OAUTH_SECURITY.md`.

## 9. Multi-user isolation results

Bidirectional isolation verified across execution endpoints, sessions, MCP
authorizations, integration metadata, encrypted token keys, and provider
resolution. Worker mutual exclusion, cancel ownership, failed/cancelled release,
idempotency (same-user replay, cross-user no replay/leak, completed launches
new), token refresh concurrency for Atlassian and GitHub App, and storage
consistency all verified. Details: `PHASE_5_3_MULTIUSER_VALIDATION.md`.

## 10. Jira live/mock status

- Live Jira 3LO: **BLOCKED** — `CODE_FACTORY_ATLASSIAN_3LO_CLIENT_ID`,
  `..._CLIENT_SECRET`, `..._REDIRECT_URI` missing. Not attempted; no external
  calls made.
- Mocked Jira 3LO/REST: **PASSED** (existing `test_jira_3lo.py` + Phase 5
  cross-provider test + concurrent refresh test).

## 11. GitHub live/mock status

- Live GitHub App: **BLOCKED** — `CODE_FACTORY_GITHUB_APP_ID`,
  `..._APP_CLIENT_ID`, `..._APP_CLIENT_SECRET`, `..._APP_PRIVATE_KEY(_PATH)`,
  `..._APP_SLUG`, `..._APP_REDIRECT_URI` missing. Not attempted.
- Mocked GitHub App: **PASSED** (existing `test_github_app.py` + Phase 5
  cross-provider test + concurrent refresh test). Legacy GitHub OAuth App
  credentials present locally were not used for GitHub App validation.

## 12. Local deployment results

**PASSED.** Live uvicorn subprocess on loopback: health 200, readiness 200
(`local_only` MCP, identity local), local login/session 200, migration file
created, no secret in stderr. Local mode mounts no remote OAuth endpoints.
Local STDIO and local HTTP MCP verified. Restart recovery verified with a real
second application instance. Details: `PHASE_5_5_DEPLOYMENT_VALIDATION.md`.

## 13. Remote deployment results

- Static deployment artifacts (Compose, Dockerfiles, nginx, env templates):
  **PASSED**.
- Application-level production readiness, HTTPS-origin proxy simulation,
  spoofed-header resistance, OAuth metadata/PRM/401 challenge, and restart
  recovery: **PASSED**.
- Live container stack + live nginx/TLS reverse proxy: **BLOCKED** — `docker`
  and `nginx` binaries are not installed in this environment.

## 14. Regression test results (final)

```text
cd backend
uv run ruff check src tests                  → All checks passed!
uv run ruff format --check src tests         → 206 files already formatted
uv run pytest --tb=no                        → 756 passed, 2 skipped in 116.30s

cd frontend
npm run lint                                 → passed
npm run typecheck                            → passed
npm test -- --run                            → 13 files, 69 tests passed
npm run build                                → passed

uv run --with pip-audit pip-audit            → No known vulnerabilities found
npm audit --audit-level=low                  → found 0 vulnerabilities
uv run --with bandit bandit -q -r src -ll    → no Medium/High findings
```

No baseline test was removed, skipped, or weakened. New tests: 37.

## 15. Remaining limitations

- Live provider validation (Jira 3LO, GitHub App) and live Docker/nginx runtime
  remain to be executed with real configuration/infrastructure.
- No live third-party MCP harness tool call was performed (Claude Code CLI trust
  gate in isolated non-interactive config; documented reproducible config).
- Login throttling is in-memory for the single-process model; resets on restart;
  reverse-proxy rate limiting is still recommended for internet exposure.
- Single-process assumptions for storage/Worker/OAuth locks remain; no
  multi-process safety claimed (JSON storage is MVP).
- CIMD is not implemented/advertised; DCR remains the compatibility path.
- Strict OAuth refresh reuse detection revokes the family on concurrent reuse.
- OIDC/SSO remains deferred and reported not configured.
- No PR creation, no Jira comment listing, workspace cleanup retention policy
  unchanged, password reset not implemented.
- Windows `Popen.terminate()` is not a graceful shutdown signal; graceful
  shutdown was verified through ASGI lifespan tests.

## 16. Exact external configuration still required

1. **Atlassian 3LO:** `CODE_FACTORY_ATLASSIAN_AUTH_MODE=3lo`,
   `CODE_FACTORY_ATLASSIAN_3LO_CLIENT_ID`,
   `CODE_FACTORY_ATLASSIAN_3LO_CLIENT_SECRET`,
   `CODE_FACTORY_ATLASSIAN_3LO_REDIRECT_URI` (registered callback).
2. **GitHub App:** `CODE_FACTORY_GITHUB_AUTH_MODE=github_app`,
   `CODE_FACTORY_GITHUB_APP_ID`, `CODE_FACTORY_GITHUB_APP_CLIENT_ID`,
   `CODE_FACTORY_GITHUB_APP_CLIENT_SECRET`,
   `CODE_FACTORY_GITHUB_APP_PRIVATE_KEY` or
   `CODE_FACTORY_GITHUB_APP_PRIVATE_KEY_PATH`, `CODE_FACTORY_GITHUB_APP_SLUG`,
   `CODE_FACTORY_GITHUB_APP_REDIRECT_URI`, plus an installed App on a
   disposable repository.
3. **Remote MCP:** `CODE_FACTORY_MCP_PUBLIC_BASE_URL` (HTTPS origin),
   `CODE_FACTORY_MCP_AUTH_ENABLED=true`,
   `CODE_FACTORY_LOCAL_AUTH_ENABLED=true`,
   `CODE_FACTORY_LOCAL_ACCOUNTS_ENABLED=true`,
   `CODE_FACTORY_SESSION_COOKIE_SECURE=true`, real `CODE_FACTORY_SECRET_KEY`,
   real `CODE_FACTORY_TOKEN_ENCRYPTION_KEY`.
4. **LLM:** `CODE_FACTORY_LLM_BASE_URL`, `CODE_FACTORY_LLM_MODEL`,
   `CODE_FACTORY_LLM_API_KEY`.
5. **Infrastructure for live deployment checks:** Docker engine, HTTPS
   certificate/domain, nginx (or other TLS reverse proxy), and an operator to
   create local accounts with `python -m code_factory.identity.cli create-user`.
6. **Harness:** interactive trust approval (or a pre-trusted workspace) for the
   Claude Code/third-party harness to launch the STDIO server.

## 17. Recommended next steps

1. Run the documented live Jira 3LO and GitHub App validation against disposable
   resources once credentials are provisioned (update `PHASE_5_4_*` from BLOCKED).
2. Bring up `docker compose` behind a real TLS reverse proxy and execute the
   live routing/streaming/restart checklist (update `PHASE_5_5_*` from BLOCKED).
3. Perform one real Claude Code harness tool call in a trusted workspace using
   `HARNESS_CONFIGURATION.md`.
4. Consider adding reverse-proxy login rate limiting and externalizing
   storage/locks before any horizontal scaling.
5. Keep local `.env` values out of Git; rotate them if they were ever shared.
6. Evaluate CIMD with strict egress validation only if client compatibility
   requires it; otherwise retain DCR with the current redirect validation.

## Deliverable index

- `PHASE_5_BASELINE.md`
- `PHASE_5_1_MCP_INTEROPERABILITY.md`
- `PHASE_5_2_OAUTH_SECURITY.md`
- `PHASE_5_3_MULTIUSER_VALIDATION.md`
- `PHASE_5_4_PROVIDER_VALIDATION.md`
- `PHASE_5_5_DEPLOYMENT_VALIDATION.md`
- `PHASE_5_FINAL_QUALITY_GATE.md`
- `PHASE_5_IMPLEMENTATION_REPORT.md` (this file)
