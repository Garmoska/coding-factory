# Phase 2 Implementation Report — Identity and External Integrations

**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `edb3131` ("phase 1 completed")
**Status:** Backend implementation complete, locally verified, awaiting review.

## Objective

Implement open-source-first identity and external integration foundations in
Python: local identity plus server-side sessions, encrypted per-user token
storage, Atlassian Remote MCP OAuth/Jira, GitHub OAuth + REST repository
metadata (MCP optional), and a configurable OpenAI-compatible LLM provider with
DeepSeek development defaults.

## Delivered

### 1. Identity and sessions

- `IdentityProvider` contract with an open-source `LocalIdentityProvider`.
- Local identity supplies a stable user key (`CODE_FACTORY_LOCAL_USER_ID`,
  default `local-user`). It is explicitly **not SSO**.
- Opaque, server-side sessions keyed by a random session ID; the cookie carries
  only the opaque ID. Session files are keyed by SHA-256 of the ID.
- Cookie flags: `HttpOnly`, `Path=/`, `SameSite=Lax`, `Secure` in production.
  Session ID rotation on login; idle and absolute expiry; logout and
  server-side invalidation.
- CSRF token per session, required on state-changing routes.
- Local auth is enabled by default in development/test and disabled in
  production unless explicitly enabled. OIDC/SSO is deferred and reported as
  not configured; no placeholder claims it works.
- Local login accepts the request's own origin automatically (so the `/test`
  page works on any host/port), plus configured CORS origins. Other origins are
  rejected.

### 2. Encrypted per-user token storage

- `TokenStore` interface with an encrypted JSON implementation.
- Fernet authenticated encryption; key from
  `CODE_FACTORY_TOKEN_ENCRYPTION_KEY`; key version in the envelope.
- Records are keyed by provider + SHA-256 of the stable user key.
- If no encryption key is configured, token persistence is refused and the
  integration reports unavailable; there is no plaintext fallback.
- Redacted token representations; no access/refresh token in logs or responses.
- Cross-user reads return nothing; tests cover Alice/Bob isolation.

### 3. Atlassian/Jira via Remote MCP

- OAuth 2.1 Authorization Code + PKCE S256 + `state`.
- RFC 9728 protected-resource metadata discovery (401 `WWW-Authenticate` probe,
  then well-known fallback), RFC 8414 authorization-server metadata, RFC 7591
  dynamic client registration (public client), and RFC 8707 `resource`.
- Refresh-token grant with a 60-second expiry skew; refresh failure requires
  re-authentication.
- Jira issue retrieval and comment creation through MCP, with schema-driven
  tool selection (no hardcoded tool names). Ambiguous/missing candidates fail
  explicitly; required arguments are filled from schema defaults or the
  configured cloud id.
- When a Jira tool requires `cloudId`, it is resolved automatically through
  `getAccessibleAtlassianResources` and matched to
  `CODE_FACTORY_ATLASSIAN_SITE_URL`. An explicit
  `CODE_FACTORY_ATLASSIAN_CLOUD_ID` wins; the site URL is the fallback.
- MCP SDK `ExceptionGroup`s are unwrapped so the specific integration error
  code/message is preserved instead of becoming a generic upstream failure.
- Comment listing and transitions return an explicit "unsupported until live
  contracts/scopes are verified" error. No transition ID is hardcoded.
- No silent REST fallback. Narrow, documented exception for Atlassian's reported
  `*.workers.dev` issuer mismatch; other issuer mismatches are rejected.

### 4. GitHub via OAuth App + REST metadata (MCP optional)

- OAuth App Authorization Code flow with PKCE S256 and `state`; server-side
  client secret; GitHub's `200`-body OAuth error handling; `/user` lookup.
- Default scopes: `read:user public_repo`; private repositories require `repo`.
  A GitHub App with selected repositories remains an optional enterprise
  replacement.
- Repository metadata uses the **GitHub REST API by default**:
  `GET /user/repos` (paginated), `GET /search/repositories` for an optional
  query, and `GET /repos/{owner}/{repo}` for metadata/default branch.
  `401` → re-auth, `403` → permission or rate limit, `404` → not found,
  `429`/`5xx` → sanitized upstream failures.
- Optional MCP mode (`CODE_FACTORY_GITHUB_METADATA_MODE=mcp`) keeps the
  self-hosted `github/github-mcp-server` adapter, including schema-driven tool
  selection and `X-MCP-Readonly: true`. No local MCP server is required for the
  default.
- No clone/branch/commit/push/PR creation; neither metadata adapter is exposed
  to agents as a Git interface.

### 5. LLM provider

- OpenAI-compatible Chat Completions adapter over `httpx`.
- DeepSeek development defaults: `https://api.deepseek.com`,
  `/chat/completions`, `deepseek-chat`.
- Base URL, chat path, model, auth header/scheme, API key, timeout, retry count,
  TLS verification, and readiness timeout are configurable for a self-hosted
  endpoint.
- Typed errors for configuration, authentication, rate limit, timeout,
  transport, upstream, and protocol failures. Bounded retries for transient
  `429`/`5xx`/network errors only.
- Readiness uses `GET {base_url}/models`: `ok`, `unavailable`, or `unknown`;
  never fabricated. It does not call a chat completion.
- Secret values and raw provider bodies are not included in errors or logs.

### 6. Development integration test page

- `GET /test` serves a self-contained HTML page from the backend origin (same
  origin as the API and OAuth callbacks).
- Provides local login/logout, Atlassian connect/disconnect plus Jira issue
  lookup, GitHub connect/disconnect plus repository lookup, and an LLM readiness
  check. It logs in automatically as the configured local user on load; the
  button remains for manual retry.
- OAuth starts in a popup; the page polls the status endpoint and closes the
  popup when the connection completes. No token is displayed.
- Served only when `CODE_FACTORY_APP_ENV != production`. Use `127.0.0.1`, not
  `localhost`, so the session cookie and OAuth callback share an origin.

## Module layout

```
backend/src/code_factory/
  identity/
    base.py, local.py, sessions.py
  integrations/
    errors.py, models.py
    oauth/
      pkce.py, crypto.py, tokens.py, token_store.py
    mcp/
      client.py, tools.py
    atlassian/
      oauth.py, adapter.py
    github/
      oauth.py, base.py, rest_adapter.py, adapter.py (MCP)
    llm/
      base.py, openai_compatible.py
  api/
    security.py
    routes/auth.py, integrations.py, health.py, test_page.py
```

## Data-flow diagrams

### Local identity and session

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as FastAPI
    participant S as SessionStore
    participant F as JSON storage
    B->>A: POST /api/auth/local-login
    A->>A: LocalIdentityProvider.authenticate()
    A->>S: create(user)
    S->>F: write sessions/<sha256(id)>.json
    A-->>B: Set-Cookie (opaque ID, HttpOnly, SameSite=Lax) + CSRF token
    B->>A: GET /api/auth/session (cookie)
    A->>S: get(session_id)
    S-->>A: user key + CSRF token (sliding idle expiry)
    A-->>B: identity metadata only
```

### Atlassian OAuth + Remote MCP

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as FastAPI
    participant S as SessionStore
    participant AT as Atlassian OAuth/MCP
    B->>A: POST /api/integrations/atlassian/connect (+ CSRF)
    A->>AT: Discover protected-resource + auth-server metadata
    A->>AT: Dynamic client registration (if configured)
    A->>S: Store state + PKCE verifier (one-time)
    A-->>B: authorization_url
    B->>AT: Authorize (PKCE S256)
    AT-->>B: redirect with code + state
    B->>A: GET /api/integrations/atlassian/callback?code&state
    A->>S: take_pending (one-time)
    A->>A: constant-time state comparison
    A->>AT: Token exchange with code_verifier
    A->>A: Encrypt token bundle; store per user key
    B->>A: GET /api/integrations/atlassian/issues/{key}
    A->>AT: MCP initialize, tools/list, tools/call
    AT-->>A: tool result (fields only mapped)
    A-->>B: sanitized issue fields
```

### GitHub OAuth + REST metadata (MCP optional)

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as FastAPI
    participant GH as GitHub OAuth
    participant M as GitHub REST API
    B->>A: POST /api/integrations/github/connect (+ CSRF)
    A->>A: Create state + PKCE verifier; store one-time
    A-->>B: authorization_url
    B->>GH: Authorize OAuth App
    GH-->>B: redirect with code + state
    B->>A: GET /api/integrations/github/callback?code&state
    A->>A: Constant-time state check
    A->>GH: Token exchange (server-side secret)
    A->>GH: GET /user
    A->>A: Encrypt token bundle; store per user key
    B->>A: GET /api/integrations/github/repositories
    A->>M: GET /user/repos or /repos/{owner}/{repo} (Bearer token)
    M-->>A: repository metadata / default branch
    A-->>B: repository fields only
```

### Encrypted token storage

```mermaid
flowchart LR
    U[Stable user key] --> K[SHA-256 path key]
    T[OAuthTokens] --> J[JSON bundle]
    J --> E[Fernet encrypt]
    E --> W[Atomic JSON write]
    K --> W
    W --> D[(integrations/provider/hash.json)]
    D --> R[Read + Fernet decrypt]
    R --> O[OAuthTokens or integration unavailable]
```

### LLM provider

```mermaid
flowchart LR
    R[Runtime/provider caller] --> P[OpenAICompatibleProvider]
    P --> C{Configured?}
    C -- no --> N[LlmNotConfigured / not_configured]
    C -- yes --> H[POST base_url + chat_path]
    H --> S[DeepSeek or self-hosted OpenAI-compatible endpoint]
    S --> V[Parse choices/content/tool_calls]
    V --> O[Typed LlmResponse]
```

## Configuration keys (names only)

Existing Phase 1 keys remain: `CODE_FACTORY_APP_ENV`,
`CODE_FACTORY_API_PREFIX`, `CODE_FACTORY_LOG_LEVEL`,
`CODE_FACTORY_STORAGE_ROOT`, `CODE_FACTORY_CORS_ORIGINS`,
`CODE_FACTORY_SECRET_KEY`.

- Identity/session: `CODE_FACTORY_LOCAL_AUTH_ENABLED`,
  `CODE_FACTORY_LOCAL_USER_ID`, `CODE_FACTORY_LOCAL_DISPLAY_NAME`,
  `CODE_FACTORY_SESSION_COOKIE_NAME`,
  `CODE_FACTORY_SESSION_IDLE_TIMEOUT_MINUTES`,
  `CODE_FACTORY_SESSION_ABSOLUTE_TIMEOUT_HOURS`,
  `CODE_FACTORY_SESSION_COOKIE_SECURE`, `CODE_FACTORY_SESSION_COOKIE_SAMESITE`,
  `CODE_FACTORY_SESSION_COOKIE_DOMAIN`.
- Token encryption: `CODE_FACTORY_TOKEN_ENCRYPTION_KEY`,
  `CODE_FACTORY_TOKEN_ENCRYPTION_KEY_VERSION`.
- Atlassian: `CODE_FACTORY_ATLASSIAN_SITE_URL`,
  `CODE_FACTORY_ATLASSIAN_MCP_BASE_URI`,
  `CODE_FACTORY_ATLASSIAN_MCP_ENDPOINT`, `CODE_FACTORY_ATLASSIAN_CLIENT_NAME`,
  `CODE_FACTORY_ATLASSIAN_CLIENT_ID`, `CODE_FACTORY_ATLASSIAN_CLIENT_SECRET`,
  `CODE_FACTORY_ATLASSIAN_REDIRECT_URI`, `CODE_FACTORY_ATLASSIAN_SCOPES`,
  `CODE_FACTORY_ATLASSIAN_CLOUD_ID`,
  `CODE_FACTORY_ATLASSIAN_REQUEST_TIMEOUT_SECONDS`,
  `CODE_FACTORY_ATLASSIAN_SEND_RESOURCE_INDICATOR`,
  `CODE_FACTORY_ATLASSIAN_SEND_AUDIENCE_AND_PROMPT`.
- GitHub: `CODE_FACTORY_GITHUB_CLIENT_ID`,
  `CODE_FACTORY_GITHUB_CLIENT_SECRET`, `CODE_FACTORY_GITHUB_REDIRECT_URI`,
  `CODE_FACTORY_GITHUB_SCOPES`, `CODE_FACTORY_GITHUB_AUTHORIZE_URL`,
  `CODE_FACTORY_GITHUB_TOKEN_URL`, `CODE_FACTORY_GITHUB_API_BASE_URL`,
  `CODE_FACTORY_GITHUB_METADATA_MODE`, `CODE_FACTORY_GITHUB_MCP_URL`,
  `CODE_FACTORY_GITHUB_MCP_READ_ONLY`,
  `CODE_FACTORY_GITHUB_REQUEST_TIMEOUT_SECONDS`.
- LLM: `CODE_FACTORY_LLM_BASE_URL`, `CODE_FACTORY_LLM_CHAT_PATH`,
  `CODE_FACTORY_LLM_MODEL`, `CODE_FACTORY_LLM_API_KEY`,
  `CODE_FACTORY_LLM_AUTH_HEADER`, `CODE_FACTORY_LLM_AUTH_SCHEME`,
  `CODE_FACTORY_LLM_TIMEOUT_SECONDS`, `CODE_FACTORY_LLM_MAX_RETRIES`,
  `CODE_FACTORY_LLM_VERIFY_TLS`, `CODE_FACTORY_LLM_READINESS_TIMEOUT_SECONDS`.

Secrets are never returned by endpoints or rendered in the frontend.

## Verification

### Backend

```text
$ uv run ruff check src tests
All checks passed!

$ uv run ruff format --check src tests
61 files already formatted

$ uv run pytest -o addopts="" --tb=short -q
123 passed in 8.83s
```

Test coverage includes: local identity/session/cookie/CSRF/expiry; encrypted
token round-trip and wrong-key/missing-key refusal; cross-user isolation; PKCE
and state; Atlassian metadata/DCR/token/refresh/issuer/error sanitization;
schema-driven Jira tool selection, cloudId resolution from accessible
resources/site URL, issue/comment mapping, invalid input, unsupported
transitions; GitHub OAuth/PKCE/200-body errors/user lookup; GitHub
REST list/search/get/pagination/error mapping/refresh; optional MCP list/get/
fallback/read-only header/no-tool/expired-token; LLM request/auth/
custom URL/tool-call parsing/401/429 retry/500/timeout/readiness/redaction; and
route-level auth/CSRF/callback/connect/repository/readiness behavior, and the
development-only `/test` page (served outside production, hidden in production).

### Frontend (unchanged)

```text
$ npm run lint
$ npm run typecheck
$ npm test -- --run
Test Files  1 passed (1)
Tests       2 passed (2)
```

### Live local smoke test

The backend was started locally with a temporary storage root and encryption
key. The output below is sanitized (CSRF/session values redacted):

```text
HEALTH {'status': 'ok', 'service': 'code-factory-backend', 'version': '0.1.0', 'environment': 'development'}
READINESS {'status': 'ready', 'checks': {'storage': {'status': 'ok'}}, 'identity': {'mode': 'local', 'status': 'ok'}, 'integrations': {'atlassian': {'status': 'configured'}, 'github': {'status': 'not_configured'}, 'llm': {'status': 'configured'}}}
LOGIN 200 {'authenticated': True, 'user': {'user_key': 'local-user', 'display_name': None, 'provider': 'local'}, 'expires_at': '<timestamp>', 'csrf_token': '<redacted>'}
SESSION {'authenticated': True, 'user': {'user_key': 'local-user', 'display_name': None, 'provider': 'local'}, 'expires_at': '<timestamp>', 'csrf_token': '<redacted>'}
ATLASSIAN_STATUS {'provider': 'atlassian', 'status': 'not_connected'}
GITHUB_STATUS {'provider': 'github', 'status': 'not_configured'}
LOGOUT_WITHOUT_CSRF 403
LOGOUT {'authenticated': False}
TEST_PAGE 200 text/html; title and connection controls present
```

No live Atlassian, GitHub, or LLM request was made. Integration adapter tests
use mocked HTTP/MCP responses.

## Scope exclusions

- No OIDC/Corporate SSO implementation (deferred; local identity is the
  open-source default).
- No live Atlassian/GitHub/LLM verification without credentials and approval.
- No Jira comment listing or transitions (blocked on live contracts/scopes).
- No Git clone/branch/commit/push/PR creation.
- No workers, executions, agent runtime, or orchestration (Phase 3+).
- No frontend UI changes (Phase 10).

## Known issues, risks, and deviations

1. **Live integrations unverified.** No external credentials or GitHub MCP
   server were available. Mocked tests validate schemas and failure paths, not
   live endpoint behavior.
2. **Atlassian issuer quirk.** A narrow exception permits an
   `mcp.atlassian.com` metadata host with a `*.workers.dev` issuer. If live
   Atlassian metadata differs further, the exception may need adjustment. If
   multiple Atlassian sites are accessible and the site URL does not match,
   `CODE_FACTORY_ATLASSIAN_CLOUD_ID` must be set explicitly.
3. **Optional GitHub MCP tool surface varies.** Toolsets evolve. Selection is
   schema-driven; the actual selected tool is recorded in logs. Live
   `tools/list` should be inspected before enabling writes. The REST default is
   subject to GitHub API rate limits and repository permissions.
4. **MCP SDK version.** The implementation targets `mcp` 2.3.0
   (`streamable_http_client` with a 2-tuple transport). A future SDK upgrade
   may require a transport adapter change.
5. **Local identity is not SSO.** It is safe for local/self-hosted use; an
   exposed instance needs an auth proxy or an implemented OIDC/SSO adapter.
6. **Encryption key required.** Without `CODE_FACTORY_TOKEN_ENCRYPTION_KEY`,
   integration token persistence is refused and connect flows cannot complete.
7. **Session files.** Expired sessions are removed when accessed; abandoned
   session files are not swept by a background job in this phase.
8. **Git tracking.** `ai-specs/` is gitignored; the updated specs are local and
   included in the handover ZIP, not in `git diff`.
9. **No Phase 2 commit.** The working tree is uncommitted; no commit was
   authorized.
10. **Test page origin.** The development test page must be opened at
    `http://127.0.0.1:8000/test` so the OAuth callback and session cookie share
    an origin; it is not served in production.

## Next step

Review this report and `PHASE_HANDOVER.md`. On approval, proceed to Phase 3
(execution infrastructure and persistence). Do not start Phase 3 before review.
