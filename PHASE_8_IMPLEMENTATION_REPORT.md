# Phase 8 — Configuration and Secrets: Implementation Report

**Phase:** 8 — Configuration and Secrets
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `063ab18e5e947e3552de9757862ac8466086deb5` (Phase 7 implementation)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` §12, §14, §16, §17,
§20; `ai-specs/PHASE_8_CONFIGURATION_SECRETS.md`
**Working tree:** Phase 8 changes are present and locally verified. No Git commit
or push was created because the user did not request one.

## Status

Phase 8 is complete and locally verified. Agents can discover configuration
parameter names and request missing values without receiving secret values.
Only the Backend writes values, only into the current Execution Workspace, and
only after an authorized owner submits them. Secret-bearing files are classified
explicitly, kept untracked, excluded from Git, written with restrictive
permissions, and redacted from every agent-facing or durable channel.

The backend suite passes **456 tests**, including **51 new Phase 8 tests**. No
live LLM, Jira, GitHub, or remote Git call was made. Git commit/push and Jira
publication remain Phase 9.

## Delivered

### New package `backend/src/code_factory/configuration/`

| Module | Responsibility |
|---|---|
| `secrets.py` | Explicit secret file/suffix, safe-template, sensitive-key, and file classification rules. |
| `formats.py` | Dotenv, properties, JSON, YAML, and TOML parsing/updating; no invented format. |
| `models.py` | `ConfigField`, `ConfigurationRequest`, statuses, secret-free public representation, and safe errors. |
| `store.py` | Metadata-only request store behind `ConfigurationStore`; JSON adapter. |
| `writer.py` | Workspace path guard (traversal/symlink/`.git` denial), atomic writes, POSIX `0600`, template copy/discovery, `.git/info/exclude`. |
| `service.py` | Blocking request/wait flow, validation, classification, tracked-secret rejection, apply, timeout/cancel/expiry, observer callbacks, dynamic redaction. |
| `tools.py` | `inspect_configuration` (metadata only) and `request_configuration` (blocking, names/status only). |

### Runtime and API integration

- `execution/service.py`: `awaiting_configuration` phase, observer callbacks,
  History events (`configuration_requested`, `configuration_applied`,
  `configuration_failed`, `configuration_cancelled`, `configuration_expired`),
  cancellation/recovery expiry, and the Phase 9 `configuration_failure_notifier`
  hook.
- `api/routes/configuration.py`:
  - `GET /api/executions/{id}/configuration`
  - `POST /api/executions/{id}/configuration/{request_id}`
  - Both enforce session ownership; POST requires CSRF and an allowed origin.
  - The POST response contains metadata only and never echoes values.
- `tools/base.py`: `ToolFatalError`.
- `runtime/agent_runtime.py`: fatal configuration outcomes fail the Execution
  instead of being returned to the model for improvisation.
- `tools/redaction.py`: `SecretRedactor.add_secrets` registers user-submitted
  secrets so later tool results are redacted.
- `workspace/git.py`: `is_tracked` for tracked-secret rejection.
- `agents/roles.py`: `inspect_configuration` for all roles;
  `request_configuration` for Developer, Tester, and E2E Tester.
- All six engineering agent definitions document the configuration/secrecy
  workflow and include the new tools.

### Configuration

New settings (also in `backend/.env.example`):

```text
CODE_FACTORY_CONFIGURATION_REQUEST_TIMEOUT_SECONDS=1800
CODE_FACTORY_CONFIGURATION_MAX_VALUE_CHARS=4096
CODE_FACTORY_CONFIGURATION_MAX_FIELDS=50
```

No new dependencies.

## Data flow

The Mermaid sequence diagram is in `docs/CONFIGURATION_AND_SECRETS.md`.

1. Agent calls `inspect_configuration`; Runtime returns names, types, presence,
   and template candidates. Secret values are omitted.
2. Agent calls `request_configuration` with target, optional template, and field
   metadata.
3. Runtime validates paths/format/fields, classifies the file, persists a
   metadata-only request, sets phase `awaiting_configuration`, and blocks.
4. The owner submits values through the API.
5. Backend rejects tracked secret targets, adds the secret file to
   `.git/info/exclude`, copies a template when needed, writes atomically, applies
   `0600`, and registers the values with the redactor.
6. The tool returns only request ID, applied parameter names, classification, and
   `excluded_from_git`.

If no working file and no template exist, the Execution fails with
`configuration_unavailable`; no format is invented.

## Secret classification and exclusion rules

A target is secret-bearing when any rule applies:

- secret file name/suffix (`.env`, `.env.*`, `credentials.json`, `auth.json`,
  `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`);
- any requested field has `secret: true`;
- an existing target/template key matches the sensitive-key pattern
  (`password`, `secret`, `token`, `api_key`, `client_secret`, `private_key`,
  `credential`, etc.).

`.env.example`, `.env.sample`, and `.env.template` are safe templates by name.

Secret files:

- must be untracked; a secret field targeting a tracked file is rejected before
  any write;
- receive POSIX mode `0600` (best effort on Windows);
- are added to `.git/info/exclude` and recorded as `excluded_from_git: true`;
- are deleted with the Workspace after retention; request metadata/History
  survive;
- are never returned to an agent, log, diagnostic, History event, or report.

Ordinary non-secret configuration remains commit-eligible.

## Tests

### New coverage (51 tests)

```text
backend/tests/test_configuration_secrets.py      17 tests
backend/tests/test_configuration_service.py      12 tests
backend/tests/test_configuration_tools.py         8 tests
backend/tests/test_configuration_routes.py        6 tests
backend/tests/test_configuration_canaries.py      4 tests
backend/tests/test_configuration_integration.py   4 tests
```

Coverage includes:

- secret/non-secret classification; safe templates; sensitive keys;
- dotenv/properties/JSON/YAML/TOML parsing and format-preserving updates;
- template copy, existing-file write, absent-template failure, unsupported
  format, malformed existing file, type mismatch, non-scalar key;
- traversal, absolute path, `.git` denial, symlink escape;
- POSIX `0600` and the chmod call;
- tracked secret rejection and non-secret tracked writes;
- validation sanitization (unknown, missing, oversized, non-string, control
  characters, wrong integer);
- cancellation, timeout, supersession, restart expiry;
- blocked tool behavior and metadata-only results;
- API auth/CSRF/ownership and no value echo;
- a secret canary absent from LLM messages/tool schemas, logs, reports,
  diagnostics, History, storage, API responses, `git diff`, `git show`,
  `git log -p`, and a real local commit tree;
- non-secret changes committed while the secret file remains ignored;
- tool-registry redaction of a submitted secret value;
- full ExecutionManager + workflow integration ending `Completed`, and failure
  paths for missing templates, timeouts, and tracked secret targets.

Existing tests were updated only where tool inventories are asserted:
`test_agent_roles.py` and `test_builtin_tools.py`. `tests/fakes.py` gained
`FakeGitRunner.is_tracked` and config-injection parameters.

## Exact commands and actual results

```powershell
cd backend
uv run ruff check src tests scripts
# All checks passed!

uv run ruff format --check src tests
# 143 files already formatted

uv run pytest -o addopts="" --tb=short -q tests/test_configuration_secrets.py tests/test_configuration_service.py tests/test_configuration_tools.py tests/test_configuration_routes.py tests/test_configuration_canaries.py tests/test_configuration_integration.py
# 51 passed in 5.77s

uv run pytest -o addopts="" --tb=short -q
# 456 passed in 28.92s
```

Frontend was not changed by Phase 8, so no frontend command was required.

No live capability probe, Jira, GitHub, or remote Git operation was run. Canary
tests use temporary directories and real local `git init` repositories only.

## Git diff summary

Against `063ab18`, excluding the new files not yet tracked by Git:

```text
27 modified tracked files: 550 insertions, 47 deletions
16 new files: 4,631 lines
Total: 43 files, approximately 5,181 insertions, 47 deletions
```

New files:

```text
backend/src/code_factory/configuration/{__init__,formats,models,secrets,service,store,tools,writer}.py
backend/src/code_factory/api/routes/configuration.py
backend/tests/test_configuration_{secrets,service,tools,routes,canaries,integration}.py
docs/CONFIGURATION_AND_SECRETS.md
```

Modified files:

```text
.claude/agents/{analyst,codebase-analyst,developer,e2e-tester,reviewer,tester}.md
CLAUDE.md
README.md
backend/.env.example
backend/README.md
backend/src/code_factory/agents/roles.py
backend/src/code_factory/core/config.py
backend/src/code_factory/execution/{models,naming,service}.py
backend/src/code_factory/main.py
backend/src/code_factory/runtime/agent_runtime.py
backend/src/code_factory/tools/{__init__,base,builtin,redaction}.py
backend/src/code_factory/workspace/git.py
backend/tests/{fakes,test_agent_roles,test_builtin_tools}.py
docs/{AGENT_WORKFLOW,TOOL_PERMISSION_MATRIX}.md
```

## Security notes

- The model never receives a submitted value. The request tool returns names and
  status only.
- `POST` accepts `values` as an opaque JSON value and validates manually, so a
  FastAPI validation payload cannot echo a secret-valued input.
- Secret writes fail closed when the target is tracked, when the local Git tree
  is unavailable, or when the Git tracking check fails.
- Dynamic redaction covers later tool output such as command stdout.
- No vault or new credential store was added; OAuth tokens remain encrypted at
  rest by the Phase 2 store.
- No secret value is written to request records, History, logs, diagnostics,
  reports, API responses, or Git.

## Known issues, risks, and deviations

1. **UI scope:** Phase 8 supplies the server-rendered field contract
   (`input_type`, required, secret). The React form is rendered in Phase 10.
   The API is usable without the React UI.
2. **Jira publication:** live Jira comment/On Hold transition is Phase 9. The
   Execution records `configuration_*` failures and invokes the injected
   `configuration_failure_notifier`; production wiring is intentionally absent.
3. **Tracked secret targets are rejected.** This is deliberate: writing a secret
   into a tracked file would expose it in `git diff` and a commit tree.
4. **Secret writes require a local Git tree.** A secret file in a Workspace
   without `.git` is rejected (`git_exclusion_unavailable`) rather than written
   without exclusion. Production Workspaces are ordinary clones and always have
   `.git`.
5. **Format support:** dotenv, properties, top-level JSON/YAML/TOML scalar keys.
   Nested TOML tables, floats, and non-scalar values are rejected explicitly.
6. **Dynamic redactor memory:** submitted secret values live in process memory
   for the redactor's lifetime (not persisted). This is intentional defense in
   depth, not a durable store.
7. **Blocking HTTP launch:** the existing launch route awaits the workflow; a
   configuration request therefore keeps that request pending until submit,
   cancel, or timeout. The configuration API is a separate concurrent request.
   This matches the existing Phase 4–7 launch behavior.
8. **No live external verification** was performed. Deterministic provider and
   local Git fixtures were used.

## Acceptance criteria

| Criterion | Result |
|---|---|
| Backend alone handles secret values | Yes — tool returns names/status only; API never echoes values. |
| No secret reaches the model or Git | Yes — canary tests over LLM messages, storage, `git diff`, and commit tree. |
| No config structure or format is invented | Yes — absent file/template fails with `configuration_unavailable`. |
| User receives actionable missing-config errors | Yes — explicit message plus diagnostics and notifier hook. |
| Non-secret configuration remains commit-eligible | Yes — tested with a tracked JSON change. |
| Template copy and existing-file writes | Yes. |
| Path traversal, symlink escape, `.git` denial | Yes. |
| Secret file permissions | Yes — POSIX `0600` and chmod call. |
| Secret request lifecycle | Yes — timeout, cancellation, supersession, restart expiry. |
| Agent tool boundaries | Yes — inspect for all; request only Developer/Tester/E2E. |

## Handover package

`PHASE_8_HANDOVER.zip` contains this report, `PHASE_HANDOVER.md`, the new
`docs/CONFIGURATION_AND_SECRETS.md`, the changed source/tests/docs/config, the
agent definitions, and the unchanged supporting repository documentation. It
excludes `.git`, `.env`, virtual environments, `node_modules`, build output,
caches, bytecode, logs, and ZIP archives. No secret value is included.
