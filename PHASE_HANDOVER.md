# Phase 2 Handover — Identity and External Integrations

**Phase:** 2 — Identity and External Integrations
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `edb3131` ("phase 1 completed")
**Phase 2 commit:** none (working tree uncommitted; no commit was authorized)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md`, amended 2026-12-08

> The Phase 1 handover/report remain available in `PHASE_1_HANDOVER.zip` and
> `PHASE_1_IMPLEMENTATION_REPORT.md`. This file describes Phase 2.

## Status

Phase 2 backend implementation is complete and locally verified. No live
Atlassian, GitHub, or LLM calls were made. Phase 3 has **not** been started.

## Delivered

- Open-source local identity provider plus opaque server-side sessions, CSRF,
  idle/absolute expiry, logout, and production cookie hardening.
- Encrypted per-user OAuth token storage (Fernet) with refusal to persist when
  no key is configured; cross-user isolation.
- Atlassian Remote MCP OAuth 2.1: metadata discovery, DCR, PKCE S256, state,
  `resource`, refresh, schema-driven Jira issue/comment tools. Jira `cloudId`
  is auto-resolved through `getAccessibleAtlassianResources` and matched to the
  configured site URL; MCP `ExceptionGroup`s are unwrapped to preserve specific
  error codes.
- GitHub OAuth App flow (PKCE, state, server-side secret, `/user`) plus a
  backend-only GitHub REST metadata adapter by default; a self-hosted/hosted MCP
  adapter is optional. No Git mutations or PR creation.
- OpenAI-compatible LLM provider with DeepSeek development defaults and
  configurable base URL/model/auth/timeouts; typed errors, bounded retries, and
  non-fabricated readiness.
- A development-only integration test page at `/test` for automatic local
  login, Atlassian/GitHub connect/disconnect, issue/repository lookup, and LLM
  readiness.
- 123 backend tests and updated project documentation.

## Dependency inventory

Backend runtime (resolved in `backend/uv.lock`): FastAPI, Uvicorn,
`pydantic-settings`, `httpx` 0.29.0, `cryptography` 51.0.1, `mcp` 2.3.0.
The MCP SDK currently brings `httpx2`/`httpcore2` transitively for its HTTP
transport.
Backend dev: `pytest` 9.2.0, `pytest-asyncio` 1.5.0, `ruff` 0.17.6.
Frontend dependencies are unchanged from Phase 1.

## Exact commands and results

### Backend

```powershell
cd backend
uv sync
uv run ruff check src tests          # All checks passed!
uv run ruff format --check src tests # 61 files already formatted
uv run pytest -o addopts="" --tb=short -q
# 123 passed in 8.83s
uv run uvicorn --factory code_factory.main:create_app --reload --port 8000
```

### Frontend (unchanged)

```powershell
cd frontend
npm run lint        # oxlint, no findings
npm run typecheck   # tsc -b, no errors
npm test -- --run   # 1 file, 2 tests passed
```

### Live local smoke test

Started the backend on port 8010 with a temporary storage root and encryption
key; queried the new routes with `httpx` (CSRF/session values redacted here):

```text
HEALTH        {'status': 'ok', 'service': 'code-factory-backend', 'version': '0.1.0', 'environment': 'development'}
READINESS     {'status': 'ready', 'checks': {'storage': {'status': 'ok'}}, 'identity': {'mode': 'local', 'status': 'ok'}, 'integrations': {'atlassian': {'status': 'configured'}, 'github': {'status': 'not_configured'}, 'llm': {'status': 'configured'}}}
LOGIN         200 {'authenticated': True, 'user': {'user_key': 'local-user', 'provider': 'local'}, 'csrf_token': '<redacted>'}
SESSION       200 {'authenticated': True, 'user': {'user_key': 'local-user', 'provider': 'local'}}
ATLASSIAN     {'provider': 'atlassian', 'status': 'not_connected'}
GITHUB        {'provider': 'github', 'status': 'not_configured'}
LOGOUT no CSRF 403
LOGOUT CSRF   200 {'authenticated': False}
TEST PAGE     200 text/html; title and connection controls present
```

## API contract (new in Phase 2)

- `POST /api/auth/local-login` → creates a session; returns user, expiry, CSRF
  token; sets an `HttpOnly` `SameSite=Lax` cookie (`Secure` in production).
- `GET /api/auth/session` → current identity and CSRF token (401 without a
  session).
- `POST /api/auth/logout` → requires `X-CSRF-Token`; invalidates the session.
- `GET /api/integrations/atlassian/status`
- `POST /api/integrations/atlassian/connect` → returns `authorization_url`.
- `GET /api/integrations/atlassian/callback` → one-time `state` validation,
  token exchange, encrypted storage.
- `POST /api/integrations/atlassian/disconnect`
- `GET /api/integrations/atlassian/issues/{issue_key}`
- `POST /api/integrations/atlassian/issues/{issue_key}/comments`
- `GET /api/integrations/github/status`
- `POST /api/integrations/github/connect` → returns `authorization_url`.
- `GET /api/integrations/github/callback` → one-time `state` validation, token
  exchange, `/user` lookup, encrypted storage.
- `POST /api/integrations/github/disconnect`
- `GET /api/integrations/github/repositories?query=...`
- `GET /api/integrations/github/repositories/{owner}/{repo}`
- `GET /api/integrations/llm/readiness` → `ok` / `unavailable` / `unknown` /
  `not_configured` with a sanitized reason.
- `GET /api/readiness` now reports identity mode and integration configuration
  presence, never live success.
- `GET /test` → development-only integration test page for local login,
  Atlassian/GitHub connect/disconnect, issue/repository lookup, and LLM
  readiness. Not served when `CODE_FACTORY_APP_ENV=production`.

No endpoint returns an access token, refresh token, client secret, or API key.

## Files delivered

Backend source:
```
backend/src/code_factory/identity/{__init__,base,local,sessions}.py
backend/src/code_factory/integrations/{__init__,errors,models}.py
backend/src/code_factory/integrations/oauth/{__init__,pkce,crypto,tokens,token_store}.py
backend/src/code_factory/integrations/mcp/{__init__,client,tools}.py
backend/src/code_factory/integrations/atlassian/{__init__,oauth,adapter}.py
backend/src/code_factory/integrations/github/{__init__,oauth,base,rest_adapter,adapter}.py
backend/src/code_factory/integrations/llm/{__init__,base,openai_compatible}.py
backend/src/code_factory/api/security.py
backend/src/code_factory/api/routes/{auth,integrations,test_page}.py
backend/src/code_factory/api/routes/health.py          (updated)
backend/src/code_factory/core/config.py                (updated)
backend/src/code_factory/main.py                       (updated)
```
Backend tests:
```
backend/tests/{__init__,fakes,conftest}.py
backend/tests/test_{identity_sessions,oauth_tokens,atlassian_oauth,atlassian_adapter,
  github_oauth,github_adapter,github_rest_adapter,llm_provider,integration_routes,
  config_phase2,health,test_page}.py
```
Project files:
`backend/pyproject.toml`, `backend/uv.lock`, `backend/.env.example`,
`backend/README.md`, `README.md`, `CLAUDE.md`.

Specifications updated (local; `ai-specs/` is gitignored):
`ai-specs/PHASE_2_IDENTITY_INTEGRATIONS.md`,
`ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md`,
`ai-specs/PHASE_4_LLM_TOOL_RUNTIME.md`,
`ai-specs/CLAUDE_GLOBAL_INSTRUCTIONS.md`,
`ai-specs/PHASE_3_EXECUTION_PERSISTENCE.md`,
`ai-specs/PHASE_10_UI_HISTORY.md`.

## Configuration-key inventory (names only)

See `PHASE_2_IMPLEMENTATION_REPORT.md` and `backend/.env.example` for the full
list. Groups: identity/session (`CODE_FACTORY_LOCAL_*`,
`CODE_FACTORY_SESSION_*`), token encryption
(`CODE_FACTORY_TOKEN_ENCRYPTION_KEY*`), Atlassian
(`CODE_FACTORY_ATLASSIAN_*`), GitHub (`CODE_FACTORY_GITHUB_*`), and LLM
(`CODE_FACTORY_LLM_*`). Phase 1 keys remain unchanged.

## Security notes

- No plaintext OAuth/LLM credentials are persisted; token records are
  Fernet-encrypted and keyed by provider + hashed user key.
- No credentials appear in frontend bundles, logs, responses, reports, or the
  handover. CSRF/session values are redacted in this document.
- OAuth callback query values and authorization headers are not logged.
- `state` is single-use and compared in constant time; pending authorizations
  are removed on first use.
- Cross-user token access is denied; tests cover Alice/Bob isolation.
- Local login accepts the request's own origin automatically; other origins are
  rejected unless configured in `CODE_FACTORY_CORS_ORIGINS`.
- Local identity is not SSO. Production exposure requires an auth proxy or an
  implemented OIDC/SSO adapter.
- Development authentication is disabled by default in production; explicit
  opt-in logs a warning.

## External registrations and live verification still required

1. **GitHub OAuth App:** callback
   `http://127.0.0.1:8000/api/integrations/github/callback`; default scopes
   `read:user public_repo` (add `repo` for private repositories). Put the client
   ID/secret in the untracked `.env`.
2. **GitHub metadata:** REST is the default and needs no extra service. Optional
   MCP: set `CODE_FACTORY_GITHUB_METADATA_MODE=mcp` and
   `CODE_FACTORY_GITHUB_MCP_URL` (self-hosted server or hosted Copilot
   endpoint).
3. **Atlassian:** set `CODE_FACTORY_ATLASSIAN_SITE_URL`; confirm Rovo MCP is
   enabled; DCR requires no app registration. If Atlassian rejects an HTTP
   localhost redirect, use an HTTPS tunnel.
4. **LLM:** set `CODE_FACTORY_LLM_API_KEY` for DeepSeek, or change the base
   URL/model for a self-hosted OpenAI-compatible endpoint.
5. Generate `CODE_FACTORY_TOKEN_ENCRYPTION_KEY` and keep it private.

Live integration tests have **not** been run. They require explicit approval and
real credentials. Do not claim live Jira/GitHub/LLM success until verified.

## Deviations and decisions for reviewer attention

1. **Open-source-first identity.** A configured local user is the default; an
   OIDC/Corporate SSO adapter is deferred. The stable user key is the local user
   ID (enterprise ISID when SSO is added).
2. **GitHub OAuth App is the default**, with public-repo scope; a GitHub App with
   selected repositories is an optional enterprise replacement. GitHub REST is
   the default metadata path; MCP is optional.
3. **Atlassian Remote MCP + DCR** is the default Jira path; no pre-registered app
   is required when DCR works.
4. **LLM provider** defaults to DeepSeek but is fully configurable; this amends
   the master architecture's former corporate-only rule.
5. **No live external verification.** Tests use mocked HTTP/MCP responses.
6. **`ai-specs/` is gitignored.** Spec changes are included in the ZIP but do not
   appear in `git diff`.
7. **No Phase 2 commit.** The user did not authorize one.
8. **Test page origin.** Open the development page at
   `http://127.0.0.1:8000/test`; `localhost` and `127.0.0.1` do not share the
   session cookie. It is not served in production.

## Known issues and risks

- Atlassian's reported `*.workers.dev` issuer quirk is handled by a narrow,
  documented exception; live metadata may require further adjustment.
- If the user can access multiple Atlassian sites and the configured site URL
  does not match one of them, set `CODE_FACTORY_ATLASSIAN_CLOUD_ID` explicitly.
- The optional GitHub MCP tool surface evolves; selection is schema-driven, and
  live `tools/list` should be inspected before enabling any write tool. The REST
  default is subject to GitHub API rate limits and repository permissions.
- `mcp` 2.3.0's `streamable_http_client` transport is used; a future SDK upgrade
  may require an adapter change.
- Expired session files are removed on access, but there is no background sweep
  in this phase.
- No frontend UI for the new endpoints yet (Phase 10); the `/test` page is a
  development-only harness, not the product UI.
- The test page must be opened at `http://127.0.0.1:8000/test` for OAuth
  cookie/callback origin and is not served in production.
- Session/token storage is filesystem JSON behind interfaces; no database
  adapter.

## Acceptance criteria

| Criterion | Result |
|---|---|
| Local identity returns a stable-user-key identity with hardened sessions | Yes |
| Sessions/cookies/CSRF/expiry/logout tested | Yes |
| Atlassian/GitHub credentials per-user, encrypted, isolated | Yes |
| Jira issue read + comment write against mocks | Yes |
| Comment listing/transitions only with verified contracts | Explicitly unsupported; no hardcoded IDs |
| GitHub repository/default-branch metadata via backend-only REST (MCP optional) | Yes (mocked) |
| No PR creation / no Git mutations | Yes |
| LLM provider with DeepSeek default + configurable URL, mocked | Yes |
| All credentials backend-only | Yes |
| No Worker/Execution/agent orchestration | Yes |
| Development integration test page for local login/connect/lookup | Yes (`GET /test`, non-production only) |

## Reproduction

```powershell
cd backend
uv sync
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# Alternatively, outside the project environment:
# pip install cryptography; python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# Put the key in backend/.env as CODE_FACTORY_TOKEN_ENCRYPTION_KEY
uv run uvicorn --factory code_factory.main:create_app --reload --port 8000
```

Then `POST /api/auth/local-login`; use the returned `csrf_token` as
`X-CSRF-Token` for state-changing requests. Configure integrations through
`backend/.env` as described in `backend/.env.example`.

## Handover package

`PHASE_2_HANDOVER.zip` (106 files, ~239 KB) contains this handover, the Phase 2
implementation report, the updated architecture/specification documents,
root/backend README and `CLAUDE.md`, `backend/` source/tests/config, and
`frontend/` source/config. It excludes `.git`, `.idea`, `.venv`,
`node_modules`, `dist`, `var`, `.env`, caches, bytecode, logs, and the ZIP
itself. No secrets or live tokens are included.

**Stop here. Phase 3 must not begin until this handover is reviewed and
approved.**
