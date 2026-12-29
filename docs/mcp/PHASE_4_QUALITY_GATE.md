# Phase 4 — Quality Gate Report (Hybrid Deployment & Production Readiness)

Status: **PASSED**

## Implemented

- Personal/local deployment: STDIO entry point, optional loopback HTTP MCP,
  native run instructions and Docker Compose with loopback-only port mapping.
- Remote/shared deployment: HTTPS-required public base URL, OAuth-protected
  `/mcp`, multi-user local accounts, per-user Jira 3LO and GitHub App, isolated
  Executions/tokens/sessions, nginx reverse proxy for `/api`, `/mcp`, `/oauth/`,
  `/authorize`, `/token`, `/register`, `/revoke`, `/.well-known/`.
- Dockerfiles (non-root backend, health checks), `docker-compose.yml` with
  persistent storage/workspace volumes, depends_on healthy backend, graceful
  shutdown, startup storage migrations and CLI.
- Security review (`SECURITY.md`) with automated evidence.
- All required documentation (`docs/mcp/*`) and `.env.example` templates
  (root Compose + backend) with placeholders only.

## Gate checks and evidence

| # | Requirement | Evidence |
|---|---|---|
| 1 | Local deployment documented and functional | `LOCAL_DEPLOYMENT.md`; native backend/frontend suites pass; STDIO real entry point test; Compose artifact checks (`test_deployment_artifacts.py`) |
| 2 | Remote deployment documented and functional | `REMOTE_DEPLOYMENT.md`; full OAuth over real HTTP tests; production fail-closed readiness (`test_production_without_public_url_does_not_expose_http_mcp`); nginx/Compose artifact checks |
| 3 | Both MCP transports work | STDIO tests (`test_mcp_stdio.py`, E2E STDIO real ExecutionManager); Streamable HTTP tests (`test_mcp_http.py`, `test_mcp_oauth.py`, `test_mcp_phase4_e2e.py`) |
| 4 | Multi-user execution isolation verified | `test_two_users_remote_mcp_oauth_isolated_executions` (two users, browser OAuth, distinct Jira/GitHub connections, independent Completed results, ownership/history/API isolation); cross-user tests in Phase 2/3 |
| 5 | OAuth and provider security reviews completed | `SECURITY.md`; `test_mcp_security.py`, `test_jira_3lo.py`, `test_github_app.py`, `test_token_refresh.py`, `test_users_sessions.py` |
| 6 | Database migrations work | `storage/migrations.py` + CLI `python -m code_factory.storage.migrations`; startup migration; `test_storage_migrations.py` (fresh, idempotent, future-version guard, corrupt guard, CLI JSON output, app startup). MVP persistence is the JSON adapter behind `StorageBackend`; the migration contract is adapter-independent. |
| 7 | Configuration templates complete | Root `.env.example` + `backend/.env.example` with placeholders for core, identity, MCP, LLM, Jira 3LO, GitHub App; `test_env_examples_have_placeholders_and_required_keys` |
| 8 | All automated tests pass | Backend: 721 tests collected — 719 passed, 2 skipped; `uv run ruff check src tests` and `uv run ruff format --check src tests` clean. Frontend: 13 test files, 69 tests passing; `npm run lint`, `npm run typecheck`, `npm run build` clean. |
| 9 | End-to-end tests pass | `test_mcp_phase4_e2e.py` (two-user remote OAuth + mocked providers; local STDIO full Execution), live HTTP OAuth flows in `test_mcp_oauth.py`, `test_jira_3lo.py` route flow, `test_github_app.py` route flow |
| 10 | Existing Code Factory functionality operational | Full pre-existing 621 backend tests still pass; existing frontend tests still pass; launch route contract unchanged; invariants (single Worker, five states, fresh clone, Runtime-owned publication, encrypted tokens, storage interface) preserved |
| 11 | No unresolved critical/high security findings | `SECURITY.md` review: no unresolved critical/high findings; accepted decisions documented (CIMD not advertised, local accounts not SSO, single-process deployment assumptions, best-effort upstream revocation) |

## Mocked vs live distinction

- **Mocked (automated):** Atlassian 3LO, Jira REST, GitHub App API, GitHub user
  authorization, Git remote operations, LLM planning/workflow (existing test
  doubles), and MCP clients. No network provider credentials were used.
- **Live integration not run:** real Atlassian site, real GitHub App
  installation, real LLM endpoint, real HTTPS certificate. Required external
  configuration is listed in `REMOTE_DEPLOYMENT.md` and the final report.

## Commands run for this gate

```text
cd backend
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest            # 721 collected: 719 passed, 2 skipped
cd ../frontend
npm test -- --run        # 13 files, 69 tests
npm run lint
npm run typecheck
npm run build
```
