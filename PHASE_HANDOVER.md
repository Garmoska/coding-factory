# Phase 4 Handover — LLM Provider, Tool Registry, and Agent Runtime Foundation

**Phase:** 4 — LLM Provider, Tool Registry, and Agent Runtime Foundation
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `b188dd5` ("phase 3 completion")
**Phase 4 commit:** none (working tree uncommitted; no commit was explicitly authorized)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` and
`ai-specs/PHASE_4_LLM_TOOL_RUNTIME.md`

## Status

Phase 4 is complete and locally verified. The user approved a full live
capability probe; it succeeded against the configured DeepSeek endpoint. No
Jira, GitHub, or Git mutation was performed. The full engineering agent workflow
is not implemented, Phase 5 has not started, and production agent role
definitions remain Phase 7 work.

Detailed design, decisions, and evidence are in
`PHASE_4_IMPLEMENTATION_REPORT.md`.

## Delivered

- **Capability check:** reachability, native Tool Calling, JSON Schema
  arguments, structured tool calls, multiple calls, tool-result follow-up, and a
  safe end-to-end sample using registry-supplied no-op tools.
- **System readiness:** persisted at `system/llm_readiness.json`, refreshed in
  the background, never stored in `CODE_FACTORY.md`; honest `ok` /
  `unavailable` / `unknown` / `not_configured`.
- **Honest launch gate:** `409 llm_unavailable` for new Executions until
  readiness is `ok`; server, UI, history, and cancellation remain usable.
- **Tool Registry:** per-agent allowlists, Draft 2020-12 JSON Schema validation,
  execution-context checks, timeouts, redaction, bounded results, and audit-safe
  errors.
- **Coarse agent tools:** `list_files`, `read_file`, `search_text`,
  `write_file`, and allowlisted `run_command` (no shell, empty default
  allowlist, minimal environment, cancellation).
- **System Operations boundary:** Worker/lifecycle, Workspace, secrets, Git
  commit/push, Jira publication/transitions, and privileged persistence can
  never be registered or called as agent tools.
- **Agent Registry:** loads only `.claude/agents/*.md`; schema v1 requires
  `name` and `description`; omitted tools mean no tools; model must be
  inherit/configured; invalid definitions are reported without blocking startup.
- **Runtime foundation:** sequential-only, explicit artifact context, validated
  JSON envelope, bounded tool loop, max 5 attempts with 2/4/8/16-second delays,
  no retry for permanent auth/config errors, and minimal persistence of final
  result/error only.
- 69 new tests (261 total, all passing), three handover documents, and a
  reproducible live-probe script.

## Live capability evidence

```powershell
cd backend
uv run python scripts/llm_capability_probe.py
```

Result on 2026-12-08T13:55:19Z: `status: ok`; all seven checks `ok`
(reachability, tool calling, JSON Schema arguments, structured tool calls,
multiple tool calls, tool-result follow-up, safe end-to-end sample). Endpoint
`https://api.deepseek.com/chat/completions`; configured model `deepseek-chat`;
provider-reported model `deepseek-flash`. The fixed probe text contained no
repository, Jira, GitHub, user, or credential data. Full output is in
`docs/LLM_CAPABILITY_EVIDENCE.md`.

A startup smoke through `create_app`/`TestClient` completed the background
check, persisted readiness, and reported `execution_launch: enabled` while
`/api/health` remained available.

## Exact commands and actual results

```powershell
cd backend
uv run ruff check src tests scripts
# All checks passed!

uv run ruff format --check src tests
# 104 files already formatted

uv run pytest -o addopts="" --tb=short -q
# 261 passed in 14.13s
```

Targeted commands used during development (all passed):

```powershell
uv run pytest -o addopts="" tests/test_llm_capability.py -q       # 9 passed
uv run pytest -o addopts="" tests/test_llm_readiness.py -q        # 8 passed
uv run pytest -o addopts="" tests/test_tool_registry.py -q        # 11 passed
uv run pytest -o addopts="" tests/test_builtin_tools.py -q        # 8 passed
uv run pytest -o addopts="" tests/test_agent_registry.py -q       # 12 passed
uv run pytest -o addopts="" tests/test_agent_runtime.py -q        # 13 passed
uv run pytest -o addopts="" tests/test_config_phase4.py -q        # 6 passed
```

## Git diff and changed files

Tracked changes (base `b188dd5`): **17 files changed, 595 insertions, 235
deletions** (the deletions include replacing the Phase 3 handover), plus **28
new untracked Phase 4 files** listed below. See `git diff --stat` for the final
count.

New backend modules:

```text
backend/src/code_factory/agents/{__init__,definition,registry}.py
backend/src/code_factory/tools/{__init__,base,builtin,probes,redaction,registry}.py
backend/src/code_factory/runtime/{__init__,agent_runtime,context,envelope,store}.py
backend/src/code_factory/integrations/llm/{capability,readiness}.py
backend/scripts/llm_capability_probe.py
```

New tests:

```text
backend/tests/{test_llm_capability,test_llm_readiness,test_tool_registry,
  test_builtin_tools,test_agent_registry,test_agent_runtime,
  test_config_phase4}.py
```

New documents:

```text
docs/AGENT_DEFINITION_SCHEMA.md
docs/TOOL_PERMISSION_MATRIX.md
docs/LLM_CAPABILITY_EVIDENCE.md
PHASE_4_IMPLEMENTATION_REPORT.md
```

Modified: `backend/src/code_factory/core/config.py`, `main.py`,
`api/routes/{health,integrations,executions}.py`,
`integrations/llm/__init__.py`, `backend/pyproject.toml`, `backend/uv.lock`,
`backend/.env.example`, `backend/README.md`, root `README.md`, `CLAUDE.md`,
and the affected test/fake files.

## Dependency inventory

Added direct declarations for `jsonschema>=4.26.0` and `pyyaml>=6.0.4`, both
already present transitively through `mcp`. No LangChain, queue, database,
additional service, or infrastructure was added. `uv.lock` was regenerated and
`uv sync` completed.

## Configuration added (names only)

`CODE_FACTORY_LLM_CAPABILITY_CHECK_ENABLED`,
`CODE_FACTORY_LLM_READINESS_REFRESH_SECONDS`, `CODE_FACTORY_LLM_CA_BUNDLE`,
`CODE_FACTORY_AGENTS_ROOT`, `CODE_FACTORY_AGENT_TOOL_TIMEOUT_SECONDS`,
`CODE_FACTORY_AGENT_TOOL_MAX_RESULT_CHARS`,
`CODE_FACTORY_AGENT_CONTEXT_MAX_CHARS`,
`CODE_FACTORY_AGENT_RUNTIME_MAX_TOOL_ROUNDS`,
`CODE_FACTORY_TOOL_COMMAND_ALLOWLIST`.

Full comments are in `backend/.env.example`.

## Security notes

- Secrets never appear in readiness state, runtime records, logs, errors, or
  capability evidence.
- Tool results, artifacts, instructions, and persisted envelopes are redacted.
- Workspace confinement blocks absolute paths, `..`, symlink escapes, `.git`,
  and secret-bearing files.
- Agents cannot register/call System Operations; probe tools are excluded.
- The command tool is disabled by default, uses no shell, a minimal
  environment, and an exact argv-prefix allowlist.
- Runtime persistence excludes prompts, messages, private reasoning, and tool
  transcripts.

## External verification still required

1. **Live Git/GitHub/Jira mutations:** not performed; unchanged from Phase 3.
2. **Agent role definitions:** none in the repository until Phase 7; the
   supplied library was reviewed but not copied as production definitions.
3. **Runtime workflow:** not invoked by launch; Planner/INIT and role handoffs
   are later phases.
4. **Corporate/self-hosted LLM endpoint:** the configurable path and CA bundle
   are implemented; only the DeepSeek development endpoint was live-tested.

## Decisions and known issues

1. **No production agents in Phase 4.** The user confirmed agents belong to a
   later phase; the registry loads and validates native files, and the empty
   registry is reported honestly.
2. **No Phase 4 commit.** The working tree is uncommitted because no commit was
   explicitly authorized. The ZIP captures the working tree.
3. **Launch gate is route-level** in Phase 4. Later orchestration phases must
   also respect readiness before starting agent work.
4. **Command tool default deny.** Operators must curate the allowlist; an
   allowlisted command can still print unexpected files.
5. **Windows script launchers are rejected.**
6. **Capability probing consumes a few tokens** and can be disabled, in which
   case readiness stays `unknown` and launches are disabled.
7. **Provider-reported model may differ** from the configured identifier.
8. **Integration-read agent tools are not implemented yet**; backend adapters
   remain available for later phases.
9. **No stale-state shortening:** persisted readiness is used until the next
   refresh; disabling the check forces `unknown`.

## Acceptance criteria

| Criterion | Result |
|---|---|
| LLM availability accurately represented | Yes — live `ok`; honest unavailable/unknown/not_configured paths |
| Only configured provider called | Yes |
| DeepSeek defaults + configurable base URL | Yes — live DeepSeek; custom-base URL test |
| Tool calls validated and permission checked | Yes |
| System Operations inaccessible to agents | Yes |
| Agent definitions load from Claude Code files | Yes — loader/schema/tests; role files Phase 7 |
| Runtime invokes one agent at a time | Yes |
| Secrets/private reasoning not persisted or sent downstream | Yes |
| Server usable with LLM unavailable | Yes — startup non-blocking; launch disabled |

## Handover package

`PHASE_4_HANDOVER.zip` contains this handover, the Phase 4 implementation
report, `docs/`, the updated root/backend documentation and `CLAUDE.md`, the
`backend/` source/tests/scripts/config (including `uv.lock` and
`.env.example`), the unchanged `frontend/` source/config, `.github/`, and
`ai-specs/`. It excludes `.git`, `.idea`, `.venv`, `.env`, `node_modules`,
`dist`, `var`, caches, bytecode, logs, and all ZIP archives. No secrets or live
credentials are included.

**Stop here. Phase 5 must not begin until this handover is reviewed and
approved.**
