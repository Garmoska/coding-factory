# coding-factory

A tool that creates source code based on Jira tickets.

> **Current status:** Phase 2 backend implementation is complete and awaiting
> review. It adds local identity/sessions, encrypted per-user token storage,
> Atlassian Remote MCP OAuth/Jira, GitHub OAuth + REST repository metadata
> (MCP optional), and the DeepSeek-compatible LLM provider. Live integration
> calls require your credentials; unit tests use mocks. Corporate OIDC/SSO, the
> agent runtime, and execution workflows are not implemented yet.

## Repository layout

```
backend/   Python 3.13 / FastAPI modular monolith
frontend/  React + TypeScript + Vite
ai-specs/  Authoritative architecture and phase instructions
```

Within the backend, `src/code_factory/` separates `api/` (HTTP), `core/`
(configuration and logging), `identity/` (local identity and server-side
sessions), `integrations/` (OAuth, MCP, Atlassian, GitHub, LLM), and `storage/`
(interface-first persistence).

## Prerequisites

- Python 3.13+
- [uv](https://docs.astral.sh/uv/)
- Node.js 24+ (Vite 8 requires a modern Node release) and npm
- Git

## Backend

```powershell
cd backend
uv sync
uv run uvicorn --factory code_factory.main:create_app --reload --port 8000
```

Optional local configuration: copy `backend/.env.example` to `backend/.env` and
adjust values. Never commit `.env` or real secret values.

Endpoints:

- `GET http://127.0.0.1:8000/api/health` — process liveness.
- `GET http://127.0.0.1:8000/api/readiness` — foundation readiness (storage only;
  integrations report `not_configured`).

Backend checks:

```powershell
cd backend
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest
```

Run a single test:

```powershell
uv run pytest tests/test_config.py::test_invalid_log_level_is_rejected
```

## Phase 2 local setup and endpoints

The open-source default identity is a configured local user, not SSO. Generate
a token-encryption key once and set it in `backend/.env`:

```powershell
cd backend
Copy-Item .env.example .env
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

If you are not using the project environment, install `cryptography` and run
the equivalent directly:

```powershell
pip install cryptography; python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Then set `CODE_FACTORY_TOKEN_ENCRYPTION_KEY` to the generated value and,
optionally, `CODE_FACTORY_LOCAL_USER_ID`. See `backend/.env.example` for the
Atlassian, GitHub, and LLM configuration. GitHub repository metadata uses the
REST API by default; no local MCP server is required.

Endpoints:

- `POST /api/auth/local-login`, `GET /api/auth/session`, `POST /api/auth/logout`
- Atlassian: status, connect, callback, disconnect, issue read, comment add
- GitHub: status, connect, callback, disconnect, repository list/metadata
- `GET /api/integrations/llm/readiness`

State-changing requests require the `X-CSRF-Token` returned by the session
endpoint. No endpoint returns an access token or client secret.

A development-only integration test page is served at
`http://127.0.0.1:8000/test`. Use `127.0.0.1` (not `localhost`) so the OAuth
callback and session cookie share an origin. It logs in automatically as the
configured local user and supports Atlassian/GitHub connect/disconnect,
issue/repository lookup, and an LLM readiness check. It is disabled when
`CODE_FACTORY_APP_ENV=production`.

## Frontend

```powershell
cd frontend
npm install
npm run dev
```

The dev server runs on `http://localhost:5173` and proxies `/api` to
`http://127.0.0.1:8000`.

Frontend checks:

```powershell
cd frontend
npm run lint
npm run typecheck
npm test -- --run
npm run build
```

Run a single test file:

```powershell
npm test -- --run src/App.test.tsx
```

## Configuration

All backend settings use the `CODE_FACTORY_` environment-variable prefix.

| Variable | Default | Purpose |
|---|---|---|
| `CODE_FACTORY_APP_ENV` | `development` | `development`, `test`, or `production` |
| `CODE_FACTORY_LOG_LEVEL` | `INFO` | Python log level |
| `CODE_FACTORY_STORAGE_ROOT` | `var/storage` | Root for the filesystem JSON adapter |
| `CODE_FACTORY_CORS_ORIGINS` | `http://localhost:5173` | Comma-separated allowed origins |
| `CODE_FACTORY_SECRET_KEY` | unset | Secret value masked in logs and settings output |

Phase 2 adds identity/session, token-encryption, Atlassian, GitHub, and LLM
keys. The full commented inventory is in `backend/.env.example`.

Logs are emitted as single-line JSON. Sensitive keys and configured secret
values are redacted before output.

## Development workflow

This project is implemented phase by phase from `ai-specs/`. Read
`ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` and the current phase instruction
before changing code. Every phase requires a plan, explicit approval, tests, and
a handover. `CLAUDE.md` summarizes the workflow and non-negotiable invariants.
