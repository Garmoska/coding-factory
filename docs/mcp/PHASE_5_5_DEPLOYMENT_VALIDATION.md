# Phase 5 — Stage 5 Deployment and Recovery Validation

Date: 2026-12-29
Status: **BLOCKED (container/reverse-proxy runtime)** — local startup, static
artifacts, proxy simulation, readiness, and restart recovery **PASSED**

## 1. Local deployment

### Live startup probe (real uvicorn subprocess)

Started `python -m uvicorn --factory code_factory.main:create_app` on a free
loopback port with temporary storage/workspaces, development env, local auth,
LLM capability check disabled, and freshly generated keys. Observed:

```text
GET /api/health      → 200 {"status":"ok","service":"code-factory-backend","version":"0.1.0","environment":"development"}
GET /api/readiness   → 200 ready, identity {local, ok}, mcp.http {status: local_only, endpoint: null, local_endpoint: /mcp, auth: local}
POST /api/auth/local-login → 200 authenticated=true user=local-user
GET /api/auth/session (cookie) → 200 authenticated=true
storage schema file created at <storage>/meta/storage_schema.json
stderr contained no configured secret
```

(On Windows `Popen.terminate()` is `TerminateProcess`, so its exit code is not
used as graceful-shutdown evidence; graceful ASGI lifespan shutdown is covered
by the TestClient/RunningServer tests below and in Stage 5 restart recovery.)

### Local mode contract tests (`test_phase5_deployment.py`)

- Local development startup without any remote OAuth configuration:
  health 200, readiness 200 `ready`, `mcp.http` = `local_only`, STDIO
  `available`, one-click local login/session works, local storage migrated.
- Remote OAuth authorization-server endpoints (`/authorize`, `/token`,
  `/register`, `/.well-known/oauth-authorization-server`) are absent (`404`) in
  local mode; no remote OAuth dependency is imposed.
- Real local STDIO entrypoint start/initialize/list/tool invocation tests pass
  (Stage 1); local HTTP `/mcp` works (Stage 1; existing `test_mcp_http.py`).
- Harness configuration for STDIO and remote HTTP is documented in
  `HARNESS_CONFIGURATION.md`.

## 2. Remote deployment artifacts (static validation)

`docker-compose.yml`:

- Backend has `env_file: .env`, no published `ports` (`expose: 8000` only),
  persistent named volumes for storage and workspaces, healthcheck against
  `/api/health`, `stop_grace_period: 30s`.
- Frontend depends on backend healthy and publishes only
  `127.0.0.1:${CODE_FACTORY_HTTP_PORT:-8080}:80`.

Dockerfiles:

- Backend runs as non-root `USER factory`, has `HEALTHCHECK`, copies `.claude`
  agent definitions, uses locked sync, no secrets baked in.
- No private key/API token literals in Compose or Dockerfile (static scan).

`frontend/nginx.conf`:

- Proxies `/api/`, `/mcp` (buffering and cache off, 3600s read/send timeouts for
  long-running MCP streams), `/oauth/`,
  `^/(authorize|token|register|revoke)$`, `/.well-known/`, SPA fallback.
- Adds `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
  `X-Frame-Options: DENY`, `Permissions-Policy`, and a CSP for the UI.
- `client_max_body_size 2m`.

Environment templates:

- Root `.env.example` uses placeholders only, now sets
  `CODE_FACTORY_LOCAL_AUTH_ENABLED=true`,
  `CODE_FACTORY_LOCAL_ACCOUNTS_ENABLED=true`, secure session cookie, MCP auth,
  and leaves `CODE_FACTORY_CORS_ORIGINS=` empty for same-origin reverse-proxy
  deployments.
- `docs/mcp/REMOTE_DEPLOYMENT.md` required configuration includes
  `CODE_FACTORY_LOCAL_AUTH_ENABLED=true` and documents that production local
  accounts require it.

## 3. HTTPS / reverse proxy behaviour

No Docker engine or nginx binary is installed in this environment
(`docker`/`nginx` not found), so a live container stack and live TLS proxy
could **not** be run. **Status: BLOCKED for runtime container/proxy validation.**

Compensating application-level tests (`test_phase5_security.py`,
`test_phase5_deployment.py`):

- **Trusted forwarded headers:** `check_origin` no longer reads
  `X-Forwarded-Proto`/`X-Forwarded-Host`. Browser requests from
  `https://factory.example.com` are accepted even when the TLS terminator
  forwards `X-Forwarded-Proto: http` (previously rejected); spoofed
  `X-Forwarded-Proto`/`X-Forwarded-Host` cannot change the decision.
- **Host spoofing:** readiness/MCP/OAuth metadata always use the configured
  `CODE_FACTORY_MCP_PUBLIC_BASE_URL`; a spoofed `Host`/`X-Forwarded-Host` did
  not change `mcp.http.endpoint`, PRM resource, or AS issuer.
- **Endpoint routing over the ASGI app:** `/.well-known/oauth-protected-resource/mcp`,
  `/.well-known/oauth-authorization-server`, `/register`, `/authorize`,
  `/token`, `/revoke`, `/oauth/authorize*`, `/api/*`, `/mcp` all respond as
  documented on the production configuration.
- **Challenge metadata URL** uses the configured public HTTPS origin.
- **Backend port exposure:** static Compose check confirms backend is not
  published; frontend binds loopback by default.
- **Streaming/long-running MCP:** nginx sets `proxy_buffering off` and long
  read/send timeouts for `/mcp`.

## 4. Restart and recovery (`test_restart_recovery_marks_running_interrupted_and_preserves_state`)

With two application instances sharing one storage root:

1. App instance 1 launches an Execution (`Running`), stores encrypted provider
   tokens, and shuts its lifespan down (Worker lock released; durable record
   still `Running`).
2. App instance 2 starts against the same storage:
   - startup recovery marks the Execution `Interrupted` with
     `error.code = server_restart` and appends a `status_changed` History event
     with `reason = server_restart`;
   - no duplicate or auto-resumed Execution is created (list has exactly 1);
   - encrypted credentials remain decryptable;
   - storage migrations are not reapplied destructively (`applied_at`
     unchanged);
   - the Worker is `idle` and accepts a new Execution.
3. Existing MCP OAuth tokens/sessions persist in the same storage and obey
   their TTL checks; `prune_expired` and session idle/absolute expiry remain
   unchanged (existing tests).

## 5. Readiness honesty

`/api/readiness` (`test_phase5_deployment.py`):

| Configuration | Result |
|---|---|
| Production defaults (no local auth, no public MCP URL) | `503 not_ready`; identity `sso/not_configured`; `mcp.http.status=not_configured`; `checks.mcp_http.status=not_configured`; `/mcp` 404 |
| Production local accounts enabled but local auth disabled | `503 not_ready`; identity `local/misconfigured`; MCP HTTP `not_configured`; OAuth login page refuses credentials and sets no session |
| Production local auth + local accounts enabled, MCP disabled | `200 ready`; identity local ok; MCP disabled honestly |
| Production local auth + HTTPS public base URL + MCP auth | `200 ready`; `mcp.http = configured / https://factory.example.com/mcp / oauth`; PRM/AS metadata served; `/mcp` 401 challenge |
| Development/test local mode | `200 ready`; `mcp.http.status=local_only`; no OAuth routes |

Overall readiness now requires storage, identity, and (when relevant) valid MCP
configuration; a missing production OAuth configuration is never reported as a
ready production deployment.

## 6. Gate 5.5

| Criterion | Status |
|---|---|
| Local startup works | PASSED (live uvicorn probe + tests) |
| Remote test deployment works (Compose containers) | **BLOCKED** — Docker engine unavailable in this environment |
| Reverse proxy routing works (live nginx/TLS) | **BLOCKED** — nginx unavailable; static + app-level proxy tests PASSED |
| Persistent storage works | PASSED (restart test, volumes static check) |
| Restart recovery works | PASSED |
| Readiness reporting is correct | PASSED |
| No secrets embedded in deployment artifacts | PASSED |

**Gate 5.5: BLOCKED** for container/TLS-proxy runtime validation; all
offline/local/application-level criteria PASSED.
