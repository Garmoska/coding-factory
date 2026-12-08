# Phase 4 Implementation Report — LLM Provider, Tool Registry, and Agent Runtime Foundation

**Phase:** 4 — LLM Provider, Tool Registry, and Agent Runtime Foundation
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `b188dd5` ("phase 3 completion")
**Phase 4 commit:** none (working tree uncommitted; no commit was explicitly authorized)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` and
`ai-specs/PHASE_4_LLM_TOOL_RUNTIME.md`

## Status

Phase 4 is implemented and locally verified. The live capability probe was
approved by the user and executed successfully against the configured DeepSeek
endpoint on 2026-12-08. No Jira mutation, GitHub API mutation, Git clone, or Git
push was performed. The full engineering agent workflow is not implemented and
Phase 5 has not started.

## Scope delivered

- Structured OpenAI-compatible request/response types from Phase 2, extended
  with the full capability check and persisted system readiness.
- Live-verified reachability, native Tool Calling, JSON Schema arguments,
  structured tool calls, multiple tool calls, tool-result follow-up, and a safe
  end-to-end sample.
- System-level readiness state (`ok` / `unavailable` / `unknown` /
  `not_configured`) persisted at `system/llm_readiness.json`, refreshed in the
  background, never stored in the project profile.
- Honest launch gate: new Executions are rejected with `409 llm_unavailable`
  until readiness is `ok`; server, UI, history, and cancellation remain usable.
- Tool Registry with per-agent allowlists, JSON Schema validation, execution
  context validation, timeouts, result redaction, bounded results, and
  audit-safe errors.
- Closed System Operations boundary: Worker/lifecycle, Workspace, secrets, Git
  commit/push, Jira publication/transitions, and privileged persistence are not
  registrable or callable agent tools.
- Coarse agent tools: `list_files`, `read_file`, `search_text`, `write_file`,
  and `run_command` (no shell, empty-by-default argv-prefix allowlist).
- Claude Code Agent Registry loading only `.claude/agents/*.md`, with schema
  v1 validation and non-fatal reporting of invalid definitions.
- Sequential Agent Runtime foundation: explicit artifact context, validated
  output envelope, bounded tool loop, max 5 attempts with 2/4/8/16-second
  delays, permanent auth/config failures not retried, and minimal persistence.
- 69 new tests (261 total, all passing) and three handover documents.

## Architecture and data flow

```
POST /api/executions
  -> GitHub credential check
  -> LLM readiness gate (state.status == "ok")
  -> Phase 3 Worker claim + fresh clone (unchanged)

Server startup
  -> load persisted system readiness
  -> background LlmCapabilityChecker against the one configured endpoint
     (reachability + registry-supplied no-op probe tools)
  -> persist system/llm_readiness.json
  -> periodic refresh (default 300 s)

AgentRuntime.run (later phases)
  -> ContextAssembler (explicit artifacts only, redacted, size-capped)
  -> LlmProvider.complete with the agent's allowlisted tool schemas
  -> model requests a tool
  -> ToolRegistry validates context + allowlist + JSON Schema + timeout
  -> Runtime executes the tool and feeds a redacted result back
  -> model returns one JSON AgentOutputEnvelope
  -> persist final envelope/result/error only
```

The Runtime is not invoked by launch in Phase 4. Phase 6 (Planner) and Phase 7
(role definitions and workflow) consume this foundation.

## LLM protocol and configuration

- OpenAI-compatible Chat Completions over HTTPS:
  `POST {base_url}{chat_path}`; `messages`, `tools`, `tool_choice`; response
  `choices[0].message.content` / `tool_calls`.
- Authentication is configurable by header and scheme; default
  `Authorization: Bearer <key>`. The key is a `SecretStr`, never logged,
  persisted, returned, or included in capability evidence.
- Base URL, chat path, model, header, scheme, key, timeout, retries, TLS
  verification, and an optional corporate CA bundle are configuration.
- DeepSeek development defaults remain `https://api.deepseek.com`,
  `/chat/completions`, `deepseek-chat`.
- Unconfigured providers are never called. `llm_base_url` rejects non-http(s)
  values and embedded credentials.
- Transport retries remain bounded in the Phase 2 adapter; the Runtime applies
  its own agent-attempt policy (max 5, 2/4/8/16 s) and does not retry permanent
  authentication/configuration failures.

## Capability evidence

Command:

```powershell
cd backend
uv run python scripts/llm_capability_probe.py
```

Actual result on 2026-12-08T13:55:19Z: `status: ok`; every check `ok`
(`reachability`, `tool_calling`, `json_schema_arguments`,
`structured_tool_calls`, `multiple_tool_calls`, `tool_result_follow_up`,
`sample_end_to_end`). The provider reported the served model as
`deepseek-flash` while the configured identifier is `deepseek-chat`.

A real startup smoke also completed the background check through
`create_app`/`TestClient`: `/api/readiness` returned
`integrations.llm.status = "ok"`, `execution_launch.status = "enabled"`, and
the state was persisted under the temporary storage root. Full evidence is in
`docs/LLM_CAPABILITY_EVIDENCE.md`.

## Readiness behavior

- `LlmReadinessService` starts non-blocking and refreshes periodically.
- The test environment disables the live check by default; an explicit
  `CODE_FACTORY_LLM_CAPABILITY_CHECK_ENABLED` overrides.
- A disabled check reports `unknown`, never a fabricated `ok`.
- `/api/integrations/llm/readiness` returns the cached state; it does not call
  the endpoint from a GET.
- `/api/readiness` keeps the server `ready` for storage/identity but reports the
  LLM state and `execution_launch: enabled|disabled`.
- Invalid or stale states degrade safely: only `ok` enables new Executions.

## Tool Registry and permission matrix

Full matrix: `docs/TOOL_PERMISSION_MATRIX.md`.

Enforcement order: execution context (IDs, Workspace confinement, cancellation),
agent/tool identity match, System Operation rejection, per-agent allowlist,
registration lookup, probe-only rejection, Draft 2020-12 JSON Schema
validation, timeout, redaction, bounded result, audit log without arguments.

`run_command` is disabled unless
`CODE_FACTORY_TOOL_COMMAND_ALLOWLIST` contains exact argv prefixes. It never
uses a shell, runs in the Workspace, receives a minimal environment without
application secrets, and has a timeout/output cap. Windows `.cmd`/`.bat`/`.ps1`
launchers are not supported in Phase 4.

Residual risk: an explicitly allowlisted command can itself read and print
unexpected files. Operators must curate the allowlist; the default is empty.
The command tool is intended for test/lint/build invocations, not arbitrary
shell work.

## Agent Registry

Schema: `docs/AGENT_DEFINITION_SCHEMA.md`.

- Only `.claude/agents/*.md` with YAML frontmatter is loaded. No `.github`
  loader, command framework, or alternative platform exists.
- Schema v1 requires `name` and `description`; optional `tools`, `model`,
  `schema_version`.
- Omitted `tools` means **no tools** (deny-all), deliberately stricter than
  native Claude Code's "all tools" default.
- `model` must be absent, `inherit`, or exactly the one configured model.
- Invalid definitions, duplicates, unknown/system/probe tools, malformed YAML,
  and unsupported schema versions are reported and excluded. Startup is not
  blocked.
- The repository has no `.claude/agents` directory yet. That is intentional:
  the supplied CRTKU/VS Code library was reviewed, but role definitions are
  adapted in Phase 7. The empty registry is honest and does not claim agents
  exist.

## Runtime foundation

- One in-process `asyncio.Lock` per Runtime; `run_sequence` holds it across the
  sequence, so agents run strictly one at a time.
- Context is assembled from explicit `ContextArtifact` objects; there is no
  conversation-history input. Instructions and artifacts are redacted and the
  total size is capped.
- The model must return exactly one JSON envelope (schema v1). Fenced JSON is
  accepted; extra fields are rejected.
- Malformed output and transient provider errors retry up to 5 attempts total
  with delays 2, 4, 8, 16 seconds. Authentication/configuration failures are
  persisted and raised without retry.
- Tool calls are executed sequentially; disallowed tools and invalid arguments
  are fed back as structured errors, never executed.
- Persisted `runtime/<owner_hash>/<execution_id>/<run_id>.json` contains only
  run ID, Execution ID, owner key, agent ID, status, timestamps, attempts,
  final envelope, error, usage, and model. No prompts, messages, private
  reasoning, or tool-call transcripts.

## Configuration added

`CODE_FACTORY_LLM_CAPABILITY_CHECK_ENABLED`,
`CODE_FACTORY_LLM_READINESS_REFRESH_SECONDS`, `CODE_FACTORY_LLM_CA_BUNDLE`,
`CODE_FACTORY_AGENTS_ROOT`, `CODE_FACTORY_AGENT_TOOL_TIMEOUT_SECONDS`,
`CODE_FACTORY_AGENT_TOOL_MAX_RESULT_CHARS`,
`CODE_FACTORY_AGENT_CONTEXT_MAX_CHARS`,
`CODE_FACTORY_AGENT_RUNTIME_MAX_TOOL_ROUNDS`,
`CODE_FACTORY_TOOL_COMMAND_ALLOWLIST`.

Direct dependencies added: `jsonschema>=4.26.0` and `pyyaml>=6.0.4`. Both were
already installed transitively via `mcp`; declaring them directly removes an
implicit dependency. No LangChain and no new infrastructure.

## Tests

New test files:

- `tests/test_llm_capability.py` — full probe sequence, no tool call,
  authentication failure, unreachable endpoint, unconfigured endpoint, invalid
  schema arguments, empty follow-up, missing parallel calls, missing probe tool.
- `tests/test_llm_readiness.py` — persistence, load, disabled check,
  not-configured, unavailable, unexpected failure, background start/stop,
  corrupt state.
- `tests/test_tool_registry.py` — allowlists, unknown/system/probe tools,
  invalid schema, timeout, context, cancellation, redaction, truncation, audit
  log without arguments, duplicate/invalid registration.
- `tests/test_builtin_tools.py` — path confinement, secret denial, listing,
  search, writes, command allowlist/no shell/no application secrets, timeout,
  cancellation.
- `tests/test_agent_registry.py` — native minimal definitions, tool forms,
  missing fields, malformed frontmatter, schema version, model settings,
  duplicates, unavailable/system/probe tools, missing directory.
- `tests/test_agent_runtime.py` — valid envelope, context minimization and
  redaction, tool call/follow-up, disallowed/invalid tools, malformed-output
  retry timing, exhaustion, auth non-retry, transient retry, sequential
  invocation, oversized context, agent mismatch, persisted-result redaction.
- `tests/test_config_phase4.py` — agents root, capability defaults, CA bundle,
  command-prefix parsing, URL and limit validation.

Updated tests: launch gating (`llm_unavailable`), cached readiness route, and
readiness/launch reporting.

Exact commands and results:

```powershell
cd backend
uv run ruff check src tests scripts
# All checks passed!

uv run ruff format --check src tests
# 104 files already formatted

uv run pytest -o addopts="" --tb=short -q
# 261 passed in 14.13s
```

Earlier full-suite runs after the same code changes were 261 passed in 26.94s
and 27.01s (warm/cold cache variance). The live probe and startup smoke were
executed separately and are recorded above.

## Security review

- No key/token appears in logs, readiness state, runtime records, or evidence.
- Readiness persistence contains only status, reason, checks, model timestamp.
- Tool results are redacted for configured secret values, Authorization values,
  secret-like assignments, and Bearer tokens; results are size-capped.
- Secret-bearing files are denied to read/write/search/list; `.git` is denied.
- Workspace path resolution blocks absolute paths, `..` escapes, and symlink
  escapes; tool context must be under the configured workspace root.
- Command execution uses no shell, an explicit empty-by-default prefix
  allowlist, a minimal environment, and cancellation.
- Agents cannot register or invoke any System Operation; probe tools are not
  agent tools.
- Runtime persistence excludes prompts, messages, private reasoning, and tool
  transcripts, verified by tests.

## Acceptance criteria

| Criterion | Result |
|---|---|
| LLM availability accurately represented | Yes — live `ok`; honest `unknown`/`unavailable`/`not_configured` paths tested |
| Only the configured provider is called | Yes — one injected provider/settings endpoint; no fallback |
| DeepSeek defaults and configurable base URL work | Yes — defaults retained; custom base URL test exists; live DeepSeek verified |
| Tool calls validated and permission checked | Yes — context, allowlist, schema, timeout, redaction |
| System Operations inaccessible to agents | Yes — closed name set, registration/allowlist rejection |
| Agent definitions load from Claude Code files | Yes — registry + fixtures; production role files Phase 7 |
| Runtime invokes one agent at a time | Yes — Runtime lock and sequential tests |
| Secrets/private reasoning not persisted or sent downstream | Yes — redaction and minimal persistence tests |
| Server usable with LLM unavailable | Yes — startup non-blocking, health/history available, launch disabled |

## Known issues, risks, and deviations

1. **No production agent definitions.** `.claude/agents/` is empty by design;
   Phase 7 adapts the reviewed supplied library into approved roles. The
   registry reports this and the server starts.
2. **Runtime not wired to launch.** Phase 4 is a foundation; the Engineering
   workflow, Planner, INIT, and role handoffs are later phases.
3. **Command tool is disabled by default.** Operators must configure exact
   argv prefixes. An allowlisted command can still print unexpected files;
   curation is a deployment responsibility.
4. **Windows script launchers are rejected.** `.cmd`/`.bat`/`.ps1` commands are
   not run by the Phase 4 command tool.
5. **Capability check consumes a few tokens** at startup/refresh. It can be
   disabled, but then readiness is `unknown` and launches stay disabled.
6. **Persisted readiness is last-known** until the background refresh
   completes; with the check disabled, persisted `ok` is ignored and state is
   `unknown`.
7. **Provider-reported model differs** (`deepseek-flash`) from the configured
   request identifier (`deepseek-chat`); evidence records both.
8. **No agent integration-read tools yet.** Jira/GitHub reads are available to
   backend adapters but are not exposed as agent tools in Phase 4. Later phases
   can register coarse read tools through the same registry without weakening
   the System Operations boundary.
9. **No live Git/GitHub/Jira mutation verification** was performed, unchanged
   from Phase 3.
10. **No Phase 5 start.** The phase stops at handover.

## Git state

Base commit `b188dd5`; branch `create-initial-code`; working tree contains the
Phase 4 changes and is uncommitted. The handover ZIP contains the working tree
contents. No secrets, `.env`, virtual environments, dependency trees, caches,
build output, or previous ZIPs are included.
