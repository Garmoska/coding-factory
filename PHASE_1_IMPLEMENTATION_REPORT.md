# Phase 1 Implementation Report — Application Foundation

**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `f1bb618`

## Objective

Create the minimal runnable Python/FastAPI + React/TypeScript/Vite foundation
without implementing integrations, agents, the Worker, INIT, or business
workflows.

## Backend architecture

```
backend/src/code_factory/
  main.py                  application factory (no import-time side effects)
  core/config.py           Settings (pydantic-settings, CODE_FACTORY_ prefix)
  core/logging.py          JSON formatter + recursive secret redaction
  api/errors.py            AppError + handlers for common error envelope
  api/routes/health.py     /api/health and /api/readiness
  storage/base.py          StorageBackend ABC + typed storage errors
  storage/filesystem.py    JsonFileStorage (atomic writes, path safety)
```

Design notes:

- `create_app(settings)` is a factory, so importing the module does not create
  directories. Uvicorn runs it with `--factory`.
- `AppError` gives expected failures explicit codes/statuses; `HTTPException`
  and validation errors are normalized; a catch-all handler returns a generic
  500 and logs the exception through the redacting formatter.
- `JsonFormatter` redacts sensitive keys (`password`, `token`, `authorization`,
  `api_key`, `secret`, etc.) recursively and removes configured secret values
  from messages and tracebacks.
- `JsonFileStorage` writes to a temporary file in the destination directory,
  flushes and `fsync`s, then uses `os.replace` for atomicity. Keys are resolved
  against the root and rejected if absolute, empty, null-containing, or
  escaping the root. Corrupt JSON raises `StorageCorruptionError`.
- Readiness checks only storage. It reports integrations as `not_configured` and
  returns 503 when storage fails.

## Frontend architecture

- `src/api/client.ts` owns the typed `/api/health` call.
- `src/features/health/HealthPanel.tsx` handles loading, success, and error
  states with `aria-live="polite"` and an abortable request.
- `src/App.tsx` renders the foundation status page.
- `vite.config.ts` proxies `/api` to `http://127.0.0.1:8000` and configures
  Vitest (`jsdom`, setup file).
- `src/App.test.tsx` verifies both the healthy and unavailable backend states
  with a stubbed `fetch`.

## Configuration keys

| Variable | Default | Validation |
|---|---|---|
| `CODE_FACTORY_APP_ENV` | `development` | Literal: development/test/production |
| `CODE_FACTORY_API_PREFIX` | `/api` | Must start with `/`; trailing slash removed |
| `CODE_FACTORY_LOG_LEVEL` | `INFO` | Literal: DEBUG/INFO/WARNING/ERROR/CRITICAL |
| `CODE_FACTORY_STORAGE_ROOT` | `var/storage` | Parsed as `Path` |
| `CODE_FACTORY_CORS_ORIGINS` | `http://localhost:5173` | Comma-separated string → list |
| `CODE_FACTORY_SECRET_KEY` | unset | `SecretStr`, masked in repr/logs |

## Test matrix

Backend — 25 tests:

- Configuration: safe defaults, invalid log level, API-prefix validation and
  normalization, CORS splitting, `SecretStr` masking, env override, path type.
- Health/readiness: liveness body, storage-only readiness, 503 on storage
  failure, 404 error envelope.
- Errors: `AppError` envelope and status; generic 500 with no leaked message or
  traceback.
- Logging: sensitive keys, nested structures, configured secret removal.
- Storage: round trip, missing key, corrupt JSON, path traversal (two forms),
  absolute key, delete/idempotency, no temporary-file residue.

Frontend — 2 tests:

- Renders service/environment/status from `/api/health`.
- Shows an actionable error containing the HTTP status when backend is down.

## Verification commands and outputs

```text
$ uv run ruff check src tests
All checks passed!

$ uv run ruff format --check src tests
18 files already formatted

$ uv run pytest -q
25 passed, 1 warning in 0.34s

$ npm run lint
(no findings)

$ npm run typecheck
(no errors)

$ npm test -- --run
Test Files  1 passed (1)
Tests       2 passed (2)

$ npm run build
19 modules transformed.
built in 79ms
```

Live verification produced:

```text
BACKEND HEALTH: {"status":"ok","service":"code-factory-backend","version":"0.1.0","environment":"development"}
BACKEND READINESS: {"status":"ready","checks":{"storage":{"status":"ok"}},"integrations":{"status":"not_configured"}}
PROXY HEALTH: {"status":"ok","service":"code-factory-backend","version":"0.1.0","environment":"development"}
FRONTEND HTTP: 200
FRONTEND TITLE: Code Factory
```

## Scope confirmation

Not implemented: SSO, Jira, GitHub, MCP, LLM provider, agent runtime/registry,
Worker/lock, execution lifecycle, Workspace cloning, INIT, configuration/secret
workflows, Git/Jira publication, database persistence, and Phase 10 UI.

No placeholder endpoint claims those features work.

## Known limitations

- The backend has no authentication yet; there are no protected resources in
  this phase.
- CORS defaults to the local Vite origin only.
- Storage is JSON-on-filesystem behind an interface; no database adapter exists.
- `httpx`/`httpx2` deprecation warning originates in Starlette's test client.
- CI uses Node 24; local verification used Node 26.

## Next step

Review this report and `PHASE_HANDOVER.md`. On approval, proceed to Phase 2
(identity and external integrations). Do not start Phase 2 before approval.
