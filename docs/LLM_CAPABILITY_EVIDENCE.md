# LLM Capability Evidence — Phase 4

**Date:** 2026-12-08
**Configured endpoint:** `https://api.deepseek.com/chat/completions` (OpenAI-compatible Chat Completions)
**Configured model:** `deepseek-chat`
**Authentication:** server-side `Authorization: Bearer <configured key>`; the key is never printed, stored in evidence, or sent to the model.
**TLS:** verified (`CODE_FACTORY_LLM_VERIFY_TLS=true`).
**Approval:** the user approved the full live probe on 2026-12-08.

## Exact command

```powershell
cd backend
uv run python scripts/llm_capability_probe.py
```

The script uses the same `LlmCapabilityChecker` and registry-supplied no-op probe tools as startup:

1. `GET https://api.deepseek.com/models` — reachability.
2. `POST https://api.deepseek.com/chat/completions` — forced `cf_probe_echo` tool call with a strict JSON Schema argument.
3. A follow-up request carrying the assistant tool call and a fixed tool result.
4. A second probe asking for both `cf_probe_echo` and `cf_probe_note` to assess multiple calls.

Fixed probe payload only: `probe="code-factory-probe"` and `note="code-factory"`. No repository, Jira, GitHub, user, or credential data was sent. The only external data was the configured API key in the authentication header. Effects: a small number of billed DeepSeek tokens; no external writes or mutations.

## Actual result (2026-12-08T13:55:19Z)

```json
{
  "endpoint": "https://api.deepseek.com/chat/completions",
  "model": "deepseek-chat",
  "capability": {
    "status": "ok",
    "reason": null,
    "model": "deepseek-flash",
    "checked_at": "2026-12-08T13:55:19.600797+00:00",
    "checks": {
      "reachability":              {"status": "ok", "detail": null},
      "tool_calling":              {"status": "ok", "detail": null},
      "json_schema_arguments":     {"status": "ok", "detail": null},
      "structured_tool_calls":     {"status": "ok", "detail": null},
      "multiple_tool_calls":       {"status": "ok", "detail": null},
      "tool_result_follow_up":     {"status": "ok", "detail": null},
      "sample_end_to_end":         {"status": "ok", "detail": null}
    }
  }
}
```

The endpoint reported the served model as `deepseek-flash` while the configured identifier is `deepseek-chat`; Code Factory records the provider-reported model in the capability evidence and keeps the configured identifier for requests.

## Startup smoke

A real `create_app`/`TestClient` startup (development settings, temporary
storage root) completed the background probe through the application lifecycle.
`GET /api/readiness` returned `integrations.llm.status = "ok"`,
`execution_launch.status = "enabled"`, and `GET /api/health` returned `200`.
The system state was persisted at `system/llm_readiness.json`. This confirms the
non-blocking startup check and the readiness/launch wiring, not only the
standalone probe script.

No live capability result is fabricated when the endpoint is unreachable,
unconfigured, or the check is disabled. In those cases readiness is
`unavailable`, `not_configured`, or `unknown`, and new Executions are rejected
with `409 llm_unavailable`.
