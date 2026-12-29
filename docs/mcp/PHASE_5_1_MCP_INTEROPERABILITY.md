# Phase 5 — Stage 1 MCP Protocol Interoperability

Date: 2026-12-29
Status: **PASSED** (third-party harness live test: NOT TESTED — see §5)

## 1. Specification and versions actually used

- Official specification reviewed at execution time:
  `https://modelcontextprotocol.io/specification/` → latest stable revision
  **2026-07-28** (schema `2026-07-28/schema.ts`).
- Authorization requirements reviewed at
  `https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization`.
- SDK: `mcp==2.3.0` (`LATEST_PROTOCOL_VERSION = "2026-07-28"`), with
  `mcp-types==2.3.0`.
- Transports verified:
  - STDIO: `python -m code_factory.mcp_server.stdio` as a real subprocess.
  - Streamable HTTP: `/mcp` on a real local uvicorn server, with both the
    official Python SDK client and raw JSON-RPC over `httpx`.
- Legacy stateful sessions use protocol `2025-06-18`/handshake versions; the
  `2026-07-28` path is the SDK's modern handled request flow. Both were exercised.

No dependency upgrade was made.

## 2. Implementation conformance checks

| Requirement | Evidence |
|---|---|
| STDIO starts, initializes, negotiates, lists tool, shuts down cleanly | `test_phase5_interop.py::test_stdio_stdout_contains_only_json_rpc_and_shuts_down_cleanly` (raw JSON-RPC, `returncode == 0` on stdin close) |
| STDOUT contains only JSON-RPC | Same test parses every stdout line as JSON-RPC 2.0; no banner/log/debug/traceback contamination; stderr has JSON logs only and no secret canary |
| Exact tool contract | `create_from_ticket` with schema properties exactly `ticket`, `repository`; both required strings; no `ctx`; verified over HTTP and STDIO |
| Unknown arguments rejected | Middleware returns JSON-RPC `-32602` for `jira_token`, `user_id`, `token` (HTTP + STDIO) |
| Malformed identifiers rejected | Structured `invalid_ticket` / `invalid_repository`; missing/mistyped inputs rejected by tool validation with `is_error` |
| Invalid argument types | `ticket: 123` rejected (no Execution created) |
| Auth enforced (remote HTTP) | Missing/invalid bearer → `401` with `WWW-Authenticate` including `resource_metadata`; local STDIO fails closed when local auth/user disabled |
| Tool discovery | Exactly one tool, `code-factory` server identity, `2026-07-28` initialize accepted |
| Resource protection | Wrong-audience token → `401`; insufficient-scope token → `403` + `WWW-Authenticate: ... insufficient_scope` |
| JSON-RPC errors | Unknown method / parse error `-32700`, session not found `-32600`, invalid params `-32602` |
| Session management | Stateful session created by `initialize`, unknown/expired session `404`, `DELETE /mcp` terminates session, subsequent request `404` |
| Client session isolation | User B's token using user A's stateful session ID → `404` (SDK principal binding verified); read response never leaks the other user |
| Concurrent clients | Two independent authenticated SDK clients initialize/list concurrently |
| Progress notifications | Existing HTTP progress test (`test_mcp_http.py`) and new STDIO flow still pass |
| Cancellation | Existing `test_mcp_tool_service.py` cancellation/timeout tests plus new late-record timeout test |
| RFC 9207 issuer | AS metadata advertises `authorization_response_iss_parameter_supported: true`; approve/deny redirects include `iss` byte-identical to metadata `issuer` |
| Failure modes | Missing credentials → structured `github_not_connected`; LLM unavailable → `llm_unavailable`; Jira disconnected → `jira_not_connected`; Worker busy → structured `worker_busy` and Worker released after cancel |

### Implementation adjustments made in Stage 1

- Added RFC 9207 `iss` to approval/denial redirects and advertised
  `authorization_response_iss_parameter_supported` in authorization-server
  metadata (`oauth_wiring.py`, `authorize_routes.py`). The value matches the
  serialized metadata `issuer` exactly (origin URL with trailing slash).
- Confirmed the SDK already enforces principal ownership of stateful sessions;
  no application change was needed.

## 3. Commands and results

```text
cd backend
uv run pytest -q tests/test_phase5_interop.py   → 10 passed
uv run pytest -q tests/test_mcp_protocol.py tests/test_mcp_http.py \
  tests/test_mcp_stdio.py tests/test_mcp_tool_service.py → passed (in full suite)
uv run pytest --tb=no                            → 756 passed, 2 skipped
```

Note on SDK behaviour observed and accepted:

- Missing or mistyped required tool arguments are returned as a tool-validation
  error (`isError: true`) by the SDK rather than a JSON-RPC `-32602`; unknown
  arguments are rejected at the protocol layer with `-32602`. Both prevent
  execution.
- `POST /mcp` with `MCP-Protocol-Version: 2026-07-28` requires the SDK's
  `_meta` plus `Mcp-Method` routing headers; the official SDK client supplies
  them. The legacy stateful session path (`2025-06-18`) was used to verify
  session ownership/cleanup.

## 4. STDIO edge behaviour verified

| Scenario | Result |
|---|---|
| Fresh local storage, no provider credentials | `create_from_ticket` returns structured `Rejected` / `github_not_connected`; no crash |
| Local authentication disabled (`CODE_FACTORY_LOCAL_AUTH_ENABLED=false`) | Tool call fails closed (`isError: true`, "Local authentication is disabled") |
| Configured local user disabled in UserStore | Tool call fails closed (`isError: true`, disabled account) |
| Unknown argument over STDIO | JSON-RPC `-32602` |
| Secret in env/config | Secret canary absent from stdout and stderr |
| EOF on stdin | Clean exit status 0 within timeout |

## 5. Harness interoperability status

- **Claude Code CLI 2.1.358** was detected and invoked against an isolated
  `CLAUDE_CONFIG_DIR` (no user configuration modified) with a real STDIO server
  entry for `python -m code_factory.mcp_server.stdio`.
  - `claude mcp add-json ... --scope user` succeeded.
  - `claude mcp list` reported:
    `Not checked (folder not trusted; run claude here)` — the non-interactive
    harness refused to launch the server in an untrusted temporary folder.
  - Granting trust was deliberately **not** forced; the harness trust gate is a
    user consent control.
  - **Status: NOT TESTED / BLOCKED for a real Claude Code harness tool call.**
- No other independent MCP-compatible harness application was installed.
- Practical standalone interoperability was verified with:
  1. The official MCP Python SDK clients (`stdio_client`, `streamable_http_client`)
     over real subprocess and real localhost HTTP.
  2. A raw JSON-RPC 2.0 subprocess client for STDIO (independent of SDK client
     parsing), confirming stdout purity and schema.
  3. Raw `httpx` JSON-RPC calls for HTTP (challenge, initialize, follow-up,
     session ownership, cleanup, malformed JSON).
- Reproducible harness configuration is documented in
  `docs/mcp/HARNESS_CONFIGURATION.md`; the same environment and command were
  used in the isolated CLI attempt above.

## 6. Gate 5.1

| Criterion | Status |
|---|---|
| Both transports work | PASSED |
| MCP protocol behaviour is correct | PASSED |
| STDIO output is clean | PASSED |
| Tool schema is exact (`create_from_ticket(ticket, repository)`) | PASSED |
| Invalid input is rejected | PASSED |
| Authentication is enforced where required | PASSED |
| Client sessions are isolated | PASSED |
| All automated tests pass | PASSED (756 passed, 2 skipped) |
| Real third-party harness tool call | NOT TESTED / BLOCKED (trust gate, isolated config) |

**Gate 5.1: PASSED** for protocol, transport, contract, and isolation criteria;
real-harness execution is recorded as NOT TESTED/BLOCKED.
