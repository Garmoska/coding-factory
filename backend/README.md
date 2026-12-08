# Backend — Code Factory

Python 3.13 / FastAPI modular monolith.

## Module boundaries

| Package | Responsibility |
|---|---|
| `code_factory/api/` | HTTP surface: health, auth, integration routes, and centralized error responses. Depends on `core`, `identity`, `integrations`, and `storage`. |
| `code_factory/api/security.py` | Session cookie, CSRF, and origin helpers. |
| `code_factory/core/` | Cross-cutting configuration (`config.py`) and structured logging/redaction (`logging.py`). No HTTP imports. |
| `code_factory/identity/` | Pluggable identity contract, open-source local identity provider, and opaque server-side sessions. |
| `code_factory/integrations/oauth/` | PKCE/state helpers, redacted token models, token encryption, and encrypted per-user token storage. |
| `code_factory/integrations/mcp/` | MCP client abstraction plus schema-driven tool selection and result mapping. |
| `code_factory/integrations/atlassian/` | Atlassian Remote MCP OAuth 2.1/DCR and Jira issue/comment adapter. |
| `code_factory/integrations/github/` | GitHub OAuth App flow plus REST (default) and optional MCP repository-metadata adapters. |
| `code_factory/integrations/llm/` | OpenAI-compatible LLM provider (DeepSeek development default, configurable base URL). |
| `code_factory/execution/` | Five-state Execution records, atomic global Worker lock/claim, cancellation, startup recovery, append-only History, and the lifecycle service. |
| `code_factory/workspace/` | Isolated per-user/Execution Workspace directories, ordinary Git CLI clone abstraction, credential injection, metadata, and 14-day cleanup eligibility. |
| `code_factory/storage/` | Persistence contract (`base.py`) and the MVP filesystem JSON adapter (`filesystem.py`). |
| `code_factory/main.py` | Application factory: wires settings, logging, storage, identity, integrations, execution infrastructure, middleware, and routes. |

## Local setup

```powershell
uv sync
Copy-Item .env.example .env
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# Put the generated value in CODE_FACTORY_TOKEN_ENCRYPTION_KEY in .env

# If you are outside the project environment, use:
# pip install cryptography; python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

uv run uvicorn --factory code_factory.main:create_app --reload --port 8000
```

- **Identity:** the open-source default is a configured local user, not SSO.
  `POST /api/auth/local-login` creates a server-side session and returns a
  `csrf_token`. Send it as `X-CSRF-Token` on state-changing requests.
- **Atlassian:** set `CODE_FACTORY_ATLASSIAN_SITE_URL`; the Remote MCP flow uses
  OAuth 2.1 with dynamic client registration, so no Jira app registration is
  required when DCR is available. The Jira `cloudId` is resolved automatically
  through `getAccessibleAtlassianResources` and matched to the site URL; set
  `CODE_FACTORY_ATLASSIAN_CLOUD_ID` only if multiple sites are accessible.
- **GitHub:** create a GitHub OAuth App with callback
  `http://127.0.0.1:8000/api/integrations/github/callback`, set the client ID and
  secret. Repository metadata uses the GitHub REST API by default
  (`CODE_FACTORY_GITHUB_METADATA_MODE=rest`); no extra service is required.
  Set `CODE_FACTORY_GITHUB_METADATA_MODE=mcp` and
  `CODE_FACTORY_GITHUB_MCP_URL` only if you want a self-hosted or hosted GitHub
  MCP server. Public repositories use `read:user public_repo`; private
  repositories require granting `repo`.
- **LLM:** DeepSeek is the development default. Set `CODE_FACTORY_LLM_API_KEY`,
  or change `CODE_FACTORY_LLM_BASE_URL` and `CODE_FACTORY_LLM_MODEL` for a
  self-hosted OpenAI-compatible endpoint.

## Commands

```powershell
uv sync
uv run uvicorn --factory code_factory.main:create_app --reload --port 8000
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest
uv run pytest tests/test_integration_routes.py
uv run pytest tests/test_test_page.py
```

Configuration uses the `CODE_FACTORY_` environment-variable prefix; see
`../README.md` and `.env.example`.

## Phase 3 endpoints

- `GET /api/worker` — `idle`, `busy` (with the caller's issue/phase), or
  `unavailable`. Busy details for another user are not disclosed.
- `POST /api/executions` — launch requires CSRF and a connected GitHub account.
  Returns `201` with a `Running` Execution after a fresh clone, or `409`
  `worker_busy` / `duplicate_execution` / `github_not_connected` without creating
  a record. There is no queue.
- `GET /api/executions` — the caller's Executions, newest first.
- `GET /api/executions/{id}` — ownership enforced; other users receive `404`.
- `GET /api/executions/{id}/history` — Execution plus append-only History events.
- `POST /api/executions/{id}/cancel` — requires CSRF; idempotent.

Phase 3 has no agent Runtime. A launched Execution remains `Running` at phase
`workspace_ready` until cancelled or until the server restarts, in which case
startup recovery marks it `Interrupted` (never auto-resumed). Git clone success
is not claimed until live credentials/repository access are available; unit
tests use a mocked Git process.

## Phase 2 endpoints

- `POST /api/auth/local-login`, `GET /api/auth/session`, `POST /api/auth/logout`
- `GET /api/integrations/atlassian/status`, `POST /api/integrations/atlassian/connect`,
  `GET /api/integrations/atlassian/callback`, `POST /api/integrations/atlassian/disconnect`
- `GET /api/integrations/atlassian/issues/{issue_key}`,
  `POST /api/integrations/atlassian/issues/{issue_key}/comments`
- `GET /api/integrations/github/status`, `POST /api/integrations/github/connect`,
  `GET /api/integrations/github/callback`, `POST /api/integrations/github/disconnect`
- `GET /api/integrations/github/repositories`,
  `GET /api/integrations/github/repositories/{owner}/{repo}`
- `GET /api/integrations/llm/readiness`

Every integration route resolves the stable user key from the authenticated
session. No route returns an access token or client secret.

## Integration test page (development only)

Start the backend and open:

```
http://127.0.0.1:8000/test
```

The page provides local login/logout, Atlassian connect/disconnect plus issue
lookup, GitHub connect/disconnect plus repository lookup, and an LLM readiness
check. It logs in automatically as the configured local user on load; the button
remains for manual retry. Same-origin local login is accepted automatically, so
the page works on any host/port. It opens the provider consent screen in a popup
and polls the status endpoint, closing the popup when the connection completes.

Use `127.0.0.1`, **not** `localhost`, so the OAuth callback and session cookie
share an origin. If you use a different origin, set the Atlassian/GitHub redirect
URIs to that origin. The page is not served when `CODE_FACTORY_APP_ENV=production`.
It never displays access tokens, refresh tokens, client secrets, or API keys.
