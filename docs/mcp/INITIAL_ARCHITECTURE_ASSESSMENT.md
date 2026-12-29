# Code Factory — Initial Architecture Assessment (MCP Integration)

Date: 2026-12-29
Scope: repository state on branch `develop` (commit `5b3223c`).

## 1. Repository structure

```text
backend/     Python 3.13+ / FastAPI modular monolith (uv, pytest, ruff)
  src/code_factory/
    api/            FastAPI routes, session/CSRF/origin security, error envelope
    identity/       LocalIdentityProvider, server-side SessionStore
    execution/      ExecutionManager (global Worker lock, launch, cancel, recovery, History)
    workflow/       Runtime-owned engineering workflow (review/fix cycle)
    planner/        Execution Plan generation and validation
    runtime/        Agent runtime, context assembly, persisted agent runs
    agents/         Agent Registry loaded from .claude/agents (Markdown + YAML)
    tools/          Agent Tool Registry, built-in tools, redaction, sandbox
    configuration/  Runtime-owned configuration requests and secret writes
    publication/    Runtime-owned Git commit/push and separate Jira publication
    project_profile/INIT / CODE_FACTORY.md generation
    workspace/      Fresh-clone Workspace manager, branch selection, Git CLI runner
    integrations/
      atlassian/    Per-user OAuth 2.1 (DCR + PKCE) for Atlassian Remote MCP and Jira adapter
      github/       Per-user GitHub OAuth App, REST/MCP repository metadata adapters
      llm/          One OpenAI-compatible LLM provider + startup capability check
      mcp/          MCP client used only for Atlassian Remote MCP
      oauth/        Fernet token cipher, encrypted token store, PKCE helpers
    storage/        StorageBackend interface + JsonFileStorage (atomic JSON files)
    core/           Pydantic Settings, structured JSON logging with redaction
frontend/    React 19 + TypeScript + Vite 8 UI (vitest, oxlint)
docs/        Product, workflow, operations, and limitations documentation
.github/     CI (backend uv sync/ruff/pytest, frontend npm lint/typecheck/test/build)
```

## 2. Technology and dependencies

- Backend dependencies: `fastapi`, `uvicorn[standard]`, `httpx`, `pydantic-settings`,
  `cryptography`, `jsonschema`, `pyyaml`, `mcp>=2.3.0` (the official Python SDK is
  already declared; the installed version is 2.3.0 and ships `MCPServer`, stdio and
  Streamable HTTP transports, and an OAuth authorization-server provider framework).
- Persistence: `StorageBackend` abstraction with a filesystem/JSON adapter
  (`JsonFileStorage`, atomic tmp-file + `os.replace`). No SQL database exists.
- No LangChain/LangGraph; planning, tools, and workflows are Runtime-owned.

## 3. Existing components located

| Area | Location | Notes |
|---|---|---|
| Web UI | `frontend/src/App.tsx`, `frontend/src/features/*` | Login, readiness, launch, monitor, history, settings/integrations |
| Orchestration | `execution/service.py`, `workflow/service.py`, `planner/service.py` | One global Worker; sequential agents; Review-Fix cycle |
| LLM | `integrations/llm/*` | Single OpenAI-compatible endpoint, capability probe, persisted readiness |
| Jira | `integrations/atlassian/oauth.py`, `adapter.py` | OAuth 2.1 + DCR against Atlassian Remote MCP; per-user encrypted tokens |
| GitHub | `integrations/github/oauth.py`, `rest_adapter.py`, `adapter.py` | OAuth App; REST metadata adapter default, MCP optional; Git CLI for clone/push |
| Identity | `identity/local.py`, `identity/sessions.py` | Single configured local user (not SSO); opaque server-side sessions + CSRF |
| Persistence | `storage/base.py`, `storage/filesystem.py` | Storage interface; callers never depend on file layout |
| Secrets/config | `core/config.py`, `integrations/oauth/crypto.py` | `CODE_FACTORY_*` env, Fernet key for token encryption at rest |
| Deployment | `backend/.env.example`, `docs/OPERATIONS_RUNBOOK.md` | Local uvicorn + Vite; no containers yet |
| Tests/CI | `backend/tests` (621 tests), `frontend/src` (11 files, 63 tests) | CI runs backend ruff/pytest and frontend lint/typecheck/test/build |

## 4. Launch flow today

1. Browser signs in through `POST /api/auth/local-login`, receiving a hardened
   session cookie and CSRF token.
2. UI calls `POST /api/executions` with `jira_issue_key` and repository
   `{owner, name}`.
3. `api/routes/executions.py` performs session/CSRF/origin checks, resolves the
   user's GitHub token from `app.state.git_credentials`, checks LLM readiness,
   and calls `ExecutionManager.launch_with_planning(...)`.
4. The manager reads the Jira issue as the signed-in user, claims the global
   Worker lock, clones a fresh Workspace, derives the task branch, runs INIT and
   Planner, executes the agent workflow, and publishes one Runtime commit and a
   Jira comment/transition. `ExecutionRecord.to_public_dict()` is the result.

## 5. Architectural constraints (non-negotiable invariants)

- Modular monolith; one global Worker; exactly five Execution states; no queue.
- Fresh `git clone` Workspace per Execution; no worktrees or reuse.
- Runtime owns every System Operation (Git commit/push, Jira, persistence).
- Successful push is the publication boundary; no PR creation in MVP.
- Credentials never enter LLM context, logs, History, or Git; OAuth tokens are
  encrypted at rest (Fernet).
- Storage behind interfaces; History survives Workspace deletion.
- Stable user key for ownership: configured local user ID (OSS) or SSO ISID
  (enterprise). Local identity is never presented as SSO.
- Authorization is enforced server-side; readiness is honest.

## 6. Reusable seams identified

- **Application service extraction:** the launch sequence currently lives inside
  the FastAPI route. Extracting it into a service lets the Web UI and MCP share
  identical validation, credential resolution, readiness checks, and Execution
  creation.
- **Per-user encrypted token store:** `EncryptedTokenStore` is already keyed by
  `(provider, user_key)` and supports additional provider keys (e.g.
  `atlassian_3lo`, `github_app`) without changing encryption.
- **SDK OAuth framework:** `mcp>=2.3.0` provides OAuth 2.1 authorization-server
  routes (metadata, authorize, token, register/revoke), PKCE verification,
  PRM/AS metadata, bearer validation, and `MCPServer` tool/progress support.
- **Session store:** extendable to list and revoke a user's own sessions.
- **Existing adapters:** Atlassian and GitHub adapters are already injected into
  `create_app` and routes, so authentication modes can be swapped while keeping
  the same route and UI contracts.

## 7. Gaps versus the MCP requirements

1. No MCP server (stdio or Streamable HTTP) and no shared launch application
   service for a non-HTTP interface.
2. No multi-user account model, password login, or session listing/revocation;
   local identity is a single configured user.
3. No OAuth 2.1 authorization server for MCP clients, no PRM/AS metadata, no
   audience-bound MCP tokens, no revocation UI.
4. Jira uses OAuth 2.1 against Atlassian Remote MCP, not Atlassian 3LO with
   rotating refresh tokens, accessible-resource discovery, and multi-site
   selection.
5. GitHub uses an OAuth App, not a GitHub App with installation tokens,
   per-repository permission scoping, and pre-launch repository access checks.
6. No containers, deployment profiles, storage schema migration mechanism, or
   end-to-end multi-user isolation tests.
