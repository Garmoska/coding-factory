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
| `code_factory/integrations/atlassian/` | Atlassian Remote MCP OAuth 2.1/DCR, Jira issue/comment adapter, and schema-driven transition discovery/execution. |
| `code_factory/integrations/github/` | GitHub OAuth App flow plus REST (default) and optional MCP repository-metadata adapters. |
| `code_factory/integrations/llm/` | OpenAI-compatible LLM provider (DeepSeek development default, configurable base URL), capability probe, and persisted system readiness. |
| `code_factory/execution/` | Five-state Execution records, atomic global Worker lock/claim, cancellation, startup recovery, append-only History, and the lifecycle service. |
| `code_factory/workspace/` | Isolated per-user/Execution Workspace directories, ordinary Git CLI clone abstraction, remote branch discovery/convention selection, create-only task-branch creation with race recovery, credential injection, metadata, and 14-day cleanup eligibility. |
| `code_factory/project_profile/` | Root `CODE_FACTORY.md` format/freshness rules, deterministic repository analysis, the separate INIT operation/store, and atomic regeneration. |
| `code_factory/planner/` | Versioned Execution Plan schema, semantic validation, Planner prompt/retry loop, current-plan persistence, and revision. |
| `code_factory/workflow/` | Runtime-owned engineering workflow: approved role policies, sequential execution, Review-Fix loop, quality gates, escalation, context minimization, and workflow persistence. |
| `code_factory/configuration/` | Metadata-only config inspection, blocking user-value requests, explicit secret classification, format-preserving writes, Git exclusion, and canary-safe persistence. |
| `code_factory/publication/` | Runtime-only Git publication (one commit, secret exclusion/validation, five-attempt push with SHA reconciliation) and independent, semantic, retryable Jira publication. |
| `code_factory/agents/` | Claude Code Agent Definition parser, Agent Registry (`.claude/agents/*.md`), and the MVP role/tool policy registry. |
| `code_factory/tools/` | Tool Registry, coarse repository tools (including test-only writes), probe tools, redaction, and the closed System Operations boundary. |
| `code_factory/runtime/` | Sequential Agent Runtime: explicit context assembly, validated output envelopes, bounded tool loop, per-plan retry policy, and final-result storage. |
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

uv run uvicorn --factory code_factory.main:create_app --reload --reload-dir src --port 8000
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
  `http://localhost:8000/api/integrations/github/callback`, set the client ID and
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
uv run uvicorn --factory code_factory.main:create_app --reload --reload-dir src --port 8000
uv run ruff check src tests scripts
uv run ruff format --check src tests
uv run pytest
uv run pytest tests/test_integration_routes.py
uv run pytest tests/test_test_page.py
uv run pytest tests/test_phase5_integration.py
uv run pytest tests/test_branch_selection.py tests/test_project_profile.py
uv run pytest tests/test_plan_schema.py tests/test_planner_service.py
uv run pytest tests/test_phase6_integration.py
uv run pytest tests/test_agent_roles.py tests/test_workflow_service.py
uv run pytest tests/test_workflow_integration.py
uv run pytest tests/test_configuration_secrets.py tests/test_configuration_service.py
uv run pytest tests/test_configuration_tools.py tests/test_configuration_routes.py
uv run pytest tests/test_configuration_canaries.py tests/test_configuration_integration.py
uv run pytest tests/test_publication_git.py tests/test_publication_git_integration.py
uv run pytest tests/test_publication_jira.py tests/test_publication_service.py
uv run pytest tests/test_publication_routes.py tests/test_atlassian_adapter.py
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
  reported and excluded without preventing startup. Phase 6 adds the Planner
  definition; Phase 7 adds the engineering role files.
- **Runtime foundation:** sequential invocation only, explicit context
  artifacts (no conversation history), validated output envelope, bounded tool
  calls, max 5 attempts with 2/4/8/16-second delays, and persistence of final
  results/errors only. Phase 7 wires it into the Ticket Execution workflow
  through `AgentWorkflowService`; per-agent plan retry policies override the
  default attempt count.
- Live evidence: `../docs/LLM_CAPABILITY_EVIDENCE.md`. Tool boundary:
  `../docs/TOOL_PERMISSION_MATRIX.md`. Agent schema:
  `../docs/AGENT_DEFINITION_SCHEMA.md`.

## Phase 6 — Planner and Execution Plan

- **Schema v1:** task identity, agents/order, dependencies, tools, inputs,
  outputs, handoffs, quality gates, stop conditions, and retry policies. Full
  contract: `../docs/EXECUTION_PLAN_SCHEMA.md`.
- **Planner:** `.claude/agents/planner.md` (`PLANNER_AGENT`, no tools). The
  dedicated `PlannerService` uses the configured LLM provider, the task, the
  `CODE_FACTORY.md` profile, and the available-agent catalog. It does not use
  `AgentRuntime` because the plan is not the generic agent envelope.
- **Validation:** every referenced agent/tool, dependency/cycle, handoff,
  input/output and JSON schema, quality gate, stop condition, and retry policy.
  Invalid plans are returned with structured `{code, path, message}` issues.
- **Retry:** max 5 attempts, 2/4/8/16-second delays; exhaustion fails the
  Execution (`plan_invalid`), releases the Worker, and preserves the Workspace.
  Authentication/config failures and cancellation are not retried.
- **Persistence:** `storage/plans/<owner_hash>/<execution_id>.json`; one current
  plan with a revision number and change note, no plan-version history.
- **Revision:** an agent in the current plan may request a revision through
  Runtime with a reason. Only the Planner rewrites the plan; Runtime validates
  before replacement. An invalid revision leaves the current plan in force.
- **API:** `GET /api/executions/{id}/plan`; launch responses include
  `plan_id`, `plan_revision`, and `plan_status`.
- **Registry:** Phase 6 supplied `PLANNER_AGENT`; Phase 7 adds the six MVP
  engineering roles, so real launches can plan and execute.

## Phase 7 — engineering agents

- **Definitions:** `.claude/agents/{analyst,codebase-analyst,developer,tester,
  reviewer,e2e-tester}.md` with role-specific methods and output contracts.
  Role IDs are `ANALYST_AGENT`, `CODEBASE_ANALYST_AGENT`, `DEVELOPER_AGENT`,
  `TESTER_AGENT`, `REVIEWER_AGENT`, and `E2E_TESTER_AGENT`.
- **Role policy:** `agents/roles.py` pins each role's allowed tools. Reviewer is
  read-only; Tester/E2E Tester may only use `write_test_file` and `delete_file`
  on test paths; unknown roles are rejected by the workflow; plan tool
  narrowing is honored by constructing the
  run-specific `AgentDefinition`.
- **Workflow:** `workflow/service.py` sequences the plan, resolves declared
  inputs from runtime artifacts or earlier outputs, validates the envelope and
  plan-declared JSON output schemas, applies each plan retry policy, persists
  stage reports/results, and evaluates blocking quality gates.
- **Review-Fix:** initial Reviewer verdict + up to four rechecks (five verdicts
  total), with Developer fix, Tester retest, and E2E retest when planned between
  verdicts. Exhaustion fails with `review_attempts_exhausted` and preserves
  findings.
- **Escalation:** an agent may request a plan revision with a reason; Runtime
  routes it to the Planner, which alone edits the plan. The task block cannot
  change; at most two revisions are allowed.
- **Conditional E2E:** `E2E_TESTER_AGENT` runs only when the plan selects it.
- **API/persistence:** `GET /api/executions/{id}/workflow`;
  `storage/workflows/<owner_hash>/<execution_id>.json`; per-run reports remain
  at `storage/runtime/...`. Full contract: `../docs/AGENT_WORKFLOW.md`.
- **Publication:** Phase 9 adds the Runtime commit/push and Jira publication
  after these gates. The workflow itself still never commits or transits Jira.

## Phase 8 — configuration and secrets

- **Tools:** `inspect_configuration` (all roles) returns names, types, presence,
  and templates, never secret values. `request_configuration`
  (Developer/Tester/E2E) creates a durable pending request and blocks the tool
  call; the Execution phase becomes `awaiting_configuration`.
- **Backend writes only:** an authorized owner submits values through
  `POST /api/executions/{id}/configuration/{request_id}`. The service validates
  fields and values, resolves paths inside the Workspace, copies a conventional
  template when the working file is absent, and writes atomically. If neither
  file nor template exists, no format is invented and the Execution fails.
- **Secret classification:** secret file names/suffixes, requested secret fields,
  and sensitive existing keys make a file secret-bearing. Secret targets must be
  untracked; they get POSIX `0600`, a `.git/info/exclude` entry, and are never
  returned to the model. Ordinary non-secret config remains commit-eligible.
- **Leak prevention:** request records contain no values; submitted secrets are
  added to the shared `SecretRedactor`; API responses, logs, diagnostics,
  History, and reports contain metadata only.
- **Failure publication:** Phase 9 posts the Jira explanation and attempts On
  Hold for configuration/requirement failures; Phase 8 records the actionable
  error and diagnostics.
- **Persistence:** `storage/configurations/<owner_hash>/<execution_id>/<request_id>.json`.
  Full contract: `../docs/CONFIGURATION_AND_SECRETS.md`.

## Phase 9 — Git and Jira publication

- **One Runtime commit:** after all mandatory gates pass, the Runtime stages all
  task changes, unstages/validates secret-bearing files, scans the staged patch
  for known secret values, commits once (including `CODE_FACTORY.md`), and pushes
  to the task branch. Agents never commit/push; there is no PR, merge, rebase, or
  force push.
- **Verified Push:** five attempts with 2/4/8/16-second delays; transient network
  errors only. Auth failures and conflicts are non-retryable. Before a retry the
  remote branch SHA is inspected; exact SHA or ancestry proves an uncertain
  successful push, which is recorded without a duplicate commit or Push.
- **Separate Jira state:** after Push, a comment carries summary, test results,
  branch, and commit SHA. Transition tools are selected from advertised MCP
  names/descriptions/schemas and matched semantically to Review or On Hold; IDs
  and statuses are never hardcoded. Comment/transition publication retries are
  bounded and idempotent.
- **Independent failure:** Jira failure after Push never rolls back Git. The
  Execution remains `Completed` with `jira_publication=failed`, and
  `POST /api/executions/{id}/publication/jira/retry` retries only Jira.
- **Persistence:** `storage/publications/git/<execution_id>.json` and
  `storage/publications/jira/<execution_id>.json`. Full contract:
  `../docs/GIT_JIRA_PUBLICATION.md`.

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
- `GET /api/executions/{id}/plan` — current validated Phase 6 Execution Plan.
- `GET /api/executions/{id}/workflow` — current Phase 7 engineering workflow
  result (role stages, reports, verdicts, review rounds, blocking findings).
- `GET /api/executions/{id}/configuration` — Phase 8 pending/historical
  configuration request metadata and server-rendered field descriptors.
- `POST /api/executions/{id}/configuration/{request_id}` — submit values; requires
  CSRF; response never contains the submitted values.
- `GET /api/executions/{id}/publication` — separate Git and Jira publication
  states, attempts, and safe errors.
- `POST /api/executions/{id}/publication/jira/retry` — safe Jira-only retry;
  requires CSRF and never reruns development.
- `POST /api/executions/{id}/cancel` — requires CSRF; idempotent.

The API launch runs the Phase 5 Workspace/INIT path, the Phase 6 Planner, the
Phase 7 engineering workflow, and Phase 9 Git/Jira publication, ending in
`Completed` or `Failed` (or `Cancelled`). A launched Execution remains `Running`
while the workflow is active; if the server restarts, startup recovery marks it
`Interrupted` (never auto-resumed). Git clone/push and publication are tested
against isolated local Git fixtures and fake MCP contracts; live GitHub
credential verification and live Jira transition-tool scopes remain outstanding.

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
http://localhost:8000/test
```

The page provides local login/logout, Atlassian connect/disconnect plus issue
lookup, GitHub connect/disconnect plus repository lookup, and an LLM readiness
check. It logs in automatically as the configured local user on load; the button
remains for manual retry. Same-origin local login is accepted automatically, so
the page works on any host/port. It opens the provider consent screen in a popup
and polls the status endpoint, closing the popup when the connection completes.

Use `localhost`, **not** `127.0.0.1`, so the OAuth callback and session cookie
share a host (`localhost:8000`). Cookies ignore ports, so the UI on
`http://localhost:5173` also shares the session with the callback. If you use a
different origin, set the Atlassian/GitHub redirect URIs to that origin. The page
is not served when `CODE_FACTORY_APP_ENV=production`.
It never displays access tokens, refresh tokens, client secrets, or API keys.
