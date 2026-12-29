# Phase 1 — Quality Gate Report (MCP Server)

Status: **PASSED**

## Implemented

- `ExecutionLaunchService` extracted as the shared launch application service;
  `POST /api/executions` and the MCP tool both call it.
- MCP server package (`code_factory.mcp_server`):
  - one tool `create_from_ticket(ticket, repository)` with a strict schema,
  - middleware rejecting any unknown argument (e.g. `jira_token`) with JSON-RPC
    invalid params before schema validation,
  - structured result model (`McpExecutionResult`),
  - progress notifications from Execution phases,
  - per-user active-execution idempotency,
  - timeout (cancels the Execution it started) and cancellation propagation,
  - credential-free structured errors.
- STDIO entry point: `python -m code_factory.mcp_server.stdio` (stdout
  protocol-only; logs on stderr; local identity and local encrypted tokens).
- Streamable HTTP `/mcp` wired into FastAPI with the SDK session-manager
  lifespan and transport settings (no deprecated HTTP+SSE).
- Local development mode and OAuth remote mode both mount `/mcp`.

## Gate checks and evidence

| # | Requirement | Evidence |
|---|---|---|
| 1 | Existing Web UI works | Full existing backend suite passed; frontend 13 files / 69 tests passed; launch route refactored to the shared service with unchanged response contracts (`test_execution_routes.py`, `test_phase10_ui_contracts.py`, `test_phase11_e2e_release.py`) |
| 2 | Local STDIO starts | `tests/test_mcp_stdio.py::test_real_stdio_entrypoint_starts_and_lists_tool` spawns the real entry point and completes MCP initialize + tools/list |
| 3 | Remote Streamable HTTP starts | `tests/test_mcp_http.py` runs the FastAPI app on a real localhost port and performs initialize/list/call over the official Streamable HTTP client; OAuth-protected `/mcp` covered in Phase 2 |
| 4 | Harness discovers `create_from_ticket` | `test_mcp_protocol.py::test_tool_discovery_exposes_exactly_one_tool_with_two_inputs`, `test_mcp_http.py`, `test_mcp_stdio.py` assert exactly `["create_from_ticket"]` |
| 5 | Tool accepts exactly two business inputs | Schema properties/required exactly `{ticket, repository}`; `StrictToolArgumentsMiddleware` rejects extras; tested over STDIO, HTTP, and protocol (`test_mcp_http.py`, `test_mcp_stdio.py`, `test_mcp_protocol.py`) |
| 6 | Mocked execution reaches the existing application service | `test_mcp_http.py::test_streamable_http_lists_and_calls_tool` invokes the real `ExecutionLaunchService` + `ExecutionManager` (with injected Git/LLM/Jira doubles) and returns a real Execution ID, owner, phase, and derived branch; `test_mcp_phase4_e2e.py::test_local_stdio_mode_reaches_real_execution_manager` completes a full STDIO Execution |
| 7 | Relevant automated tests pass | `uv run pytest tests/test_mcp_tool_service.py tests/test_mcp_protocol.py tests/test_mcp_http.py tests/test_mcp_stdio.py -q` → all passed; full backend suite 721 collected (719 passed, 2 skipped) |
| 8 | No credentials in tool arguments or logs | Extra credential arguments rejected; result model has no token fields; `test_mcp_security.py::test_oauth_tokens_and_secrets_never_appear_in_logs`; STDIO stderr assertions |

## Commands run

```text
cd backend
uv run pytest tests/test_mcp_tool_service.py tests/test_mcp_protocol.py tests/test_mcp_http.py tests/test_mcp_stdio.py -q
uv run pytest -q
uv run ruff check src tests
uv run ruff format --check src tests
```

All passed at the time of this gate.

## Known limitations

- No pull request references are produced (MVP architecture does not create
  PRs).
- Tool timeout defaults to 3600 seconds and is configurable via
  `CODE_FACTORY_MCP_TOOL_TIMEOUT_SECONDS`.
- Remote OAuth is enabled in Phase 2; Phase 1 remote transport was verified in
  local mode and with the full OAuth flow in Phase 2.
