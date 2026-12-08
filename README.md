# coding-factory

A tool that creates source code based on Jira tickets.

> **Current status:** Phase 5 backend implementation is complete and awaiting
> review. It adds remote default-branch discovery, repository-convention task
> branch selection, create-only task branch creation with race recovery, and the
> INIT operation that regenerates a root `CODE_FACTORY.md` in the same fresh
> Workspace before the Ticket Execution handoff. INIT has its own persisted
> status/result and never creates a commit. Phase 4 delivered the startup LLM
> capability check (verified live against the configured DeepSeek endpoint on
> 2026-12-08), system-level persisted readiness, a Tool Registry with Runtime-only
> System Operations, the Claude Code Agent Registry, and a sequential Agent
> Runtime foundation. The server starts with the LLM unavailable and disables new
> Executions until capability is verified. Production agent role definitions are
> Phase 7; the Agent Registry is intentionally empty until then. There is still
> no end-to-end agent workflow: a launched Execution remains `Running` at
> `ticket_execution_ready` until cancelled or recovered as `Interrupted`. Live
> Git clone/push success against real GitHub credentials and live Jira
> publication remain unverified. Corporate OIDC/SSO remains unimplemented.

## Repository layout

```
backend/   Python 3.13 / FastAPI modular monolith
frontend/  React + TypeScript + Vite
ai-specs/  Authoritative architecture and phase instructions
```

Within the backend, `src/code_factory/` separates `api/` (HTTP), `core/`
(configuration and logging), `identity/` (local identity and server-side
sessions), `integrations/` (OAuth, MCP, Atlassian, GitHub, LLM capability),
`execution/` (records, Worker lock, History), `workspace/` (fresh clones, branch
selection, and cleanup), `project_profile/` (root `CODE_FACTORY.md` generation
and the INIT operation), `agents/` (Claude Code Agent Registry), `tools/` (agent
tools and the System Operations boundary), `runtime/` (sequential Agent Runtime
foundation), and `storage/` (interface-first persistence).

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
- `GET http://127.0.0.1:8000/api/readiness` — foundation readiness, integration
  configuration, cached LLM capability, and `execution_launch` status.
- `GET /api/worker` — Worker availability and the caller's busy issue/phase.
- `POST /api/executions`, `GET /api/executions`, `GET /api/executions/{id}`,
  `GET /api/executions/{id}/history`, `GET /api/executions/{id}/init`,
  `POST /api/executions/{id}/cancel` — launch, status, History, INIT result, and
  cancellation. Launch requires a connected GitHub account and an LLM capability
  check with status `ok`; otherwise it returns `409 llm_unavailable`. The task
  branch is derived from the Jira key/title and repository conventions;
  `source_branch` is an optional explicit override. A busy Worker rejects the
  launch with no queued record.
- `GET /api/integrations/llm/readiness` — cached system readiness, not a live
  probe.

Backend checks:

```powershell
cd backend
uv run ruff check src tests scripts
uv run ruff format --check src tests
uv run pytest
```

Run the live LLM capability probe (sends fixed probe text only; requires the
configured key and your approval):

```powershell
cd backend
uv run python scripts/llm_capability_probe.py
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
| `CODE_FACTORY_WORKSPACE_ROOT` | `var/workspaces` | Root for isolated Execution Workspaces |
| `CODE_FACTORY_WORKSPACE_RETENTION_DAYS` | `14` | Days after last use before inactive Workspace cleanup |
| `CODE_FACTORY_GIT_CLONE_BASE_URL` | `https://github.com` | Base URL used to build clone URLs |
| `CODE_FACTORY_CORS_ORIGINS` | `http://localhost:5173` | Comma-separated allowed origins |
| `CODE_FACTORY_SECRET_KEY` | unset | Secret value masked in logs and settings output |

Phase 2 adds identity/session, token-encryption, Atlassian, GitHub, and LLM
keys. Phase 3 adds Workspace, Git CLI, clone-timeout, and clone-base keys.
Phase 4 adds `CODE_FACTORY_LLM_CAPABILITY_CHECK_ENABLED`,
`CODE_FACTORY_LLM_READINESS_REFRESH_SECONDS`, `CODE_FACTORY_LLM_CA_BUNDLE`,
`CODE_FACTORY_AGENTS_ROOT`, the Agent tool/context limits, and
`CODE_FACTORY_TOOL_COMMAND_ALLOWLIST`. Phase 5 adds no new configuration; the
14-day profile threshold and documented branch rule are fixed by the
architecture. The full commented inventory is in `backend/.env.example`.

Execution storage uses `storage/executions/`, `storage/history/`,
`storage/workspaces/`, `storage/worker/`, and `storage/locks/worker.lock`.
Phase 4 adds `storage/system/llm_readiness.json` (system readiness only, never
credentials) and `storage/runtime/<owner_hash>/<execution_id>/<run_id>.json`
(final agent results only, never prompts or tool transcripts). Phase 5 adds
`storage/init/<owner_hash>/<execution_id>.json` for the separate INIT
status/result. Business logic depends on storage interfaces, not this layout.
Workspace trees live under `workspace_root/<owner_hash>/<execution_id>/repo/`.
Cleanup never deletes active or pending Workspaces, and History survives
Workspace deletion.

## Phase 5 — branch selection and INIT

- The default branch is discovered from `git ls-remote --symref`; `main` and
  `develop` are never assumed.
- Existing remote branch names determine the convention; the documented default
  is `feature/<JIRA-KEY>-<slug>`. An existing branch containing the Jira key is
  reused. Otherwise the branch is created from the default branch with a
  create-only push; a creation race re-queries the remote and uses the branch
  that already exists. Task branches are never merged or rebased.
- INIT checks only the root `CODE_FACTORY.md` `Last Updated` date (>14 calendar
  days is stale). It regenerates the file deterministically from filenames and
  manifests, validates the format, and writes atomically. It does not commit.
- INIT failure fails the Execution with `init_failed` and prevents the Ticket
  Execution from starting. The same Workspace is handed off on success.
- See `docs/BRANCH_SELECTION.md` and `docs/PROJECT_PROFILE_FORMAT.md`.

Logs are emitted as single-line JSON. Sensitive keys and configured secret
values are redacted before output.

## Development workflow

This project is implemented phase by phase from `ai-specs/`. Read
`ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` and the current phase instruction
before changing code. Every phase requires a plan, explicit approval, tests, and
a handover. `CLAUDE.md` summarizes the workflow and non-negotiable invariants.
