# Phase 1 Handover — Application Foundation

**Phase:** 1 — Application Foundation
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `f1bb618` (no Phase 1 commit was created)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md`

## Status

Phase 1 is implemented and locally verified. Phase 2 has **not** been started.

## Delivered

- FastAPI backend skeleton with an application factory, validated settings, JSON
  logging with secret redaction, a centralized error envelope, and
  liveness/readiness endpoints.
- Storage abstraction (`StorageBackend`) plus a filesystem JSON adapter with
  atomic writes, corruption handling, and path-traversal protection.
- React + TypeScript + Vite frontend that calls `/api/health` through the Vite
  dev proxy and renders backend status.
- Unit-test infrastructure for both halves (pytest; Vitest + Testing Library).
- Root/backend/frontend setup and command documentation.
- `.gitignore` coverage for Node, backend runtime data, and tool caches.
- Minimal GitHub Actions workflow for backend and frontend checks.

## Dependency inventory

Backend runtime: `fastapi`, `uvicorn[standard]`, `pydantic-settings`.
Backend dev: `pytest`, `httpx`, `ruff`. Reproducible via `backend/uv.lock`.

Resolved versions at handover: fastapi 0.165.2, uvicorn 0.56.0,
pydantic-settings 2.16.4, pytest 9.2.0, httpx 0.29.0, ruff 0.17.6.

Frontend: react 19.3.1, react-dom 19.3.1. Dev/build: vite 8.4.0 (resolved
8.4.1), typescript 7.0.2, oxlint 1.94.0, vitest 5.1.2, jsdom 31.0.1,
@testing-library/react 16.3.3, @testing-library/jest-dom 8.0.0. Reproducible via
`frontend/package-lock.json`.

## Exact commands and results

### Backend

```powershell
cd backend
uv sync
uv run ruff check src tests          # All checks passed!
uv run ruff format --check src tests # 18 files already formatted
uv run pytest -q                     # 25 passed, 1 warning
uv run uvicorn --factory code_factory.main:create_app --reload --port 8000
```

The warning is a third-party `StarletteDeprecationWarning` about `httpx` versus
`httpx2` in `starlette.testclient`; it does not affect test results.

### Frontend

```powershell
cd frontend
npm install
npm run lint        # oxlint, no findings
npm run typecheck   # tsc -b, no errors
npm test -- --run   # 1 file, 2 tests passed
npm run build       # tsc -b && vite build, 19 modules, built successfully
npm run dev         # http://localhost:5173
```

### Live smoke test

The backend and Vite dev server were started together, then queried:

```text
BACKEND HEALTH: {"status":"ok","service":"code-factory-backend","version":"0.1.0","environment":"development"}
BACKEND READINESS: {"status":"ready","checks":{"storage":{"status":"ok"}},"integrations":{"status":"not_configured"}}
PROXY HEALTH: {"status":"ok","service":"code-factory-backend","version":"0.1.0","environment":"development"}
FRONTEND HTTP: 200
FRONTEND TITLE: Code Factory
```

This demonstrates the frontend reaches the backend through the Vite `/api`
proxy. On this Windows host `localhost` resolves to IPv6 while uvicorn binds
IPv4, so the backend is addressed as `127.0.0.1:8000` and Vite as
`localhost:5173`.

## API contract

- `GET /api/health` → `200` with `status`, `service`, `version`, `environment`.
- `GET /api/readiness` → `200` when storage responds, `503` otherwise. Reports
  `integrations: {"status": "not_configured"}` — it never claims SSO, Jira,
  GitHub, or LLM readiness.
- Errors use `{"error": {"code", "message", "details"}}`, including 404s,
  validation errors, expected `AppError`s, and a generic 500 that leaks neither
  stack traces nor message details.

## Files delivered

Backend source: `backend/src/code_factory/` (`main.py`, `core/config.py`,
`core/logging.py`, `api/errors.py`, `api/routes/health.py`,
`storage/base.py`, `storage/filesystem.py`).
Backend tests: `backend/tests/` (config, health, errors, logging redaction,
storage).
Backend project: `backend/pyproject.toml`, `backend/uv.lock`,
`backend/.env.example`, `backend/README.md`.

Frontend: `frontend/package.json`, `frontend/package-lock.json`,
`frontend/vite.config.ts`, `frontend/index.html`, `frontend/tsconfig*.json`,
`frontend/.oxlintrc.json`, `frontend/src/App.tsx`, `frontend/src/App.css`,
`frontend/src/index.css`, `frontend/src/main.tsx`, `frontend/src/api/client.ts`,
`frontend/src/features/health/HealthPanel.tsx`, `frontend/src/test/setup.ts`,
`frontend/src/App.test.tsx`, `frontend/README.md`.

Repository: `.github/workflows/ci.yml`, `.gitignore`, `README.md`, `CLAUDE.md`.

## Deviations and decisions for reviewer attention

1. **CI workflow added without an existing organization convention.** The
   repository has no `.github/`, `CODEOWNERS`, or `chalamac` configuration. The
   added workflow is a minimal, conventional GitHub Actions proposal and should
   be adjusted to the real organizational standard once known.
2. **Frontend linter is `oxlint`, not ESLint.** The Vite 8 scaffold ships
   `oxlint`; Phase 1 requires lint to pass "where configured." Adding a second
   linter would add dependencies without benefit.
3. **Backend uses `uv`** with a committed `uv.lock` (uv 0.12.21 was available).
4. **No baseline or Phase 1 commit was created.** The working tree is
   uncommitted; the base commit is `f1bb618`. The user approved the plan but did
   not explicitly authorize committing.
5. **`.idea/` files were modified by the IDE** when the backend module was
   created (`code-factory-backend.iml`, `modules.xml`,
   `coding-factory.iml`). These are unrelated to Phase 1 and are excluded from
   the handover package.

## Known issues and risks

- `StarletteDeprecationWarning` for `httpx` in `starlette.testclient` (future
  `httpx2` migration). Tests pass; revisit when Starlette's guidance stabilizes.
- CI pins Node 24 while local development used Node 26. The first CI run should
  confirm Vite 8 compatibility on Node 24.
- The CI branch list includes `create-initial-code`; adjust after the branch
  strategy is finalized.
- Dependency declarations use minimum/caret ranges; lockfiles (`uv.lock`,
  `package-lock.json`) provide reproducible installs.
- Local Windows `localhost`/IPv6 behavior is documented in the README.

## Security notes

- No secrets are committed. `backend/.env.example` contains placeholders only;
  `.env` is ignored.
- Secret redaction is implemented in the JSON formatter and covered by tests for
  sensitive keys, nested values, and configured secret values.
- Error responses do not include stack traces or internal messages.
- No authentication or authorization exists yet because Phase 1 has no protected
  resources; those arrive in later phases.

## Phase 1 acceptance criteria

| Criterion | Result |
|---|---|
| Reproducible setup instructions | `README.md`, `backend/README.md`, lockfiles |
| FastAPI starts; health/readiness served | Verified live |
| React/Vite starts and communicates with backend | Verified live through proxy |
| Backend and frontend test suites run | 25 backend, 2 frontend |
| Lint/type checks documented and pass | ruff + oxlint + tsc clean |
| Module boundaries documented | `backend/README.md` |
| No secrets committed | Placeholders only |
| No Phase 2+ functionality | SSO/Jira/GitHub/LLM/worker absent; readiness says `not_configured` |

## Handover package

`PHASE_1_HANDOVER.zip` contains this handover, the implementation report,
`README.md`, `CLAUDE.md`, `.gitignore`, the CI workflow, the phase specs, and all
backend/frontend source and configuration. It excludes `.git`, `.idea`,
`.venv`, `node_modules`, `dist`, `var`, caches, logs, and the ZIP itself.

**Stop here. Phase 2 must not begin until this handover is reviewed and
approved.**
