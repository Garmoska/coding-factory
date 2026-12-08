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
| `code_factory/integrations/llm/` | OpenAI-compatible LLM provider (DeepSeek development default, configurable base URL), capability probe, and persisted system readiness. |
| `code_factory/execution/` | Five-state Execution records, atomic global Worker lock/claim, cancellation, startup recovery, append-only History, and the lifecycle service. |
| `code_factory/workspace/` | Isolated per-user/Execution Workspace directories, ordinary Git CLI clone abstraction, remote branch discovery/convention selection, create-only task-branch creation with race recovery, credential injection, metadata, and 14-day cleanup eligibility. |
| `code_factory/project_profile/` | Root `CODE_FACTORY.md` format/freshness rules, deterministic repository analysis, the separate INIT operation/store, and atomic regeneration. |
| `code_factory/agents/` | Claude Code Agent Definition parser and Agent Registry (`.claude/agents/*.md`). |
| `code_factory/tools/` | Tool Registry, coarse repository tools, probe tools, redaction, and the closed System Operations boundary. |
| `code_factory/runtime/` | Sequential Agent Runtime: explicit context assembly, validated output envelopes, bounded tool loop, retry policy, and final-result storage. |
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
uv run ruff check src tests scripts
uv run ruff format --check src tests
uv run pytest
uv run pytest tests/test_integration_routes.py
uv run pytest tests/test_test_page.py
uv run pytest tests/test_phase5_integration.py
uv run pytest tests/test_branch_selection.py tests/test_project_profile.py
# Live capability probe (approved, fixed probe text only; never prints the key)
uv run python scripts/llm_capability_probe.py
```

Configuration uses the `CODE_FACTORY_` environment-variable prefix; see
`../README.md` and `.env.example`.

## Phase 4 — LLM capability, tools, registry, Runtime

- **Startup capability check:** outside the test environment the server starts a
  background probe against the one configured OpenAI-compatible endpoint. It
  verifies reachability, native Tool Calling, JSON Schema arguments, structured
  tool calls, tool-result follow-up, multiple calls, and a safe end-to-end
  sample. Results are persisted at `storage/system/llm_readiness.json` and
  refreshed periodically. The server never blocks startup on the endpoint.
- **Honest launch gate:** `POST /api/executions` returns `409 llm_unavailable`
  unless readiness is `ok`. UI, history, and cancellation remain available.
- **Agent tools vs System Operations:** agents may only receive explicit
  per-agent allowlists from `code_factory/tools`; Git commit/push, Jira
  transitions, Workspace lifecycle, secrets, and privileged persistence are
  Runtime-only and cannot be registered or called by an agent.
- **Agent Registry:** loads only `.claude/agents/*.md` with YAML frontmatter.
  Schema v1 requires `name` and `description`; omitted `tools` means no tools;
  `model` must be absent/`inherit`/the configured model. Invalid definitions are
  reported and excluded without preventing startup. Phase 7 adds role files.
- **Runtime foundation:** sequential invocation only, explicit context
  artifacts (no conversation history), validated output envelope, bounded tool
  calls, max 5 attempts with 2/4/8/16-second delays, and persistence of final
  results/errors only. It is not yet wired into the Ticket Execution workflow.
- Live evidence: `../docs/LLM_CAPABILITY_EVIDENCE.md`. Tool boundary:
  `../docs/TOOL_PERMISSION_MATRIX.md`. Agent schema:
  `../docs/AGENT_DEFINITION_SCHEMA.md`.

## Phase 5 — task branch selection and INIT

- **Default branch:** read from `git ls-remote --symref`; never hardcoded.
- **Convention and naming:** existing remote heads determine the prefix/key
  shape; the documented default is `feature/<JIRA-KEY>-<slug>`. An existing
  branch containing the Jira key is reused. Otherwise the branch is created from
  the default branch with a create-only push
  (`--force-with-lease=refs/heads/<task>:`), so an existing branch can never be
  moved. A creation race re-queries the remote and checks out the branch that
  already exists. Task branches are never merged or rebased.
- **Launch input:** `source_branch` is optional (explicit operator override);
  `jira_issue_summary` supplies the slug. Normal clients omit `source_branch`.
- **INIT:** after the fresh clone, INIT checks the root `CODE_FACTORY.md`
  `Last Updated` date. Missing/stale (>14 calendar days)/invalid/future profiles
  are fully regenerated from filenames and manifests, validated, and written
  atomically. INIT has its own persisted status/result, does not commit, and
  hands the exact same Workspace to the Ticket Execution on success. A failure
  fails the Execution (`init_failed`) and never starts the Ticket Execution.
- **Endpoints:** `GET /api/executions/{id}/init` returns the separate INIT
  result; ownership is enforced. Execution responses include `default_branch`,
  `task_branch`, `base_branch`, `branch_created`, `init_id`, and `init_status`.
- **Tests:** `tests/test_branch_selection.py`, `tests/test_project_profile.py`,
  and `tests/test_phase5_integration.py` (real isolated local Git fixtures).

## Phase 3 endpoints

- `GET /api/worker` — `idle`, `busy` (with the caller's issue/phase), or
  `unavailable`. Busy details for another user are not disclosed.
- `POST /api/executions` — launch requires CSRF, a connected GitHub account, and
  an `ok` LLM readiness state. Returns `201` with a `Running` Execution after
  branch selection, a fresh clone, and INIT, or `409` `worker_busy` /
  `duplicate_execution` / `github_not_connected` / `llm_unavailable` without
  creating a record. There is no queue.
- `GET /api/executions` — the caller's Executions, newest first.
- `GET /api/executions/{id}` — ownership enforced; other users receive `404`.
- `GET /api/executions/{id}/history` — Execution plus append-only History events.
- `GET /api/executions/{id}/init` — separate Phase 5 INIT status/result.
- `POST /api/executions/{id}/cancel` — requires CSRF; idempotent.

The Phase 4 Runtime foundation and Phase 6 Planner are not wired into launch. A
launched Execution remains `Running` at phase `ticket_execution_ready` until
cancelled or until the server restarts, in which case startup recovery marks it
`Interrupted` (never auto-resumed). Git clone/push and INIT are tested against
isolated local Git fixtures; live GitHub credential verification is still
outstanding.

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
