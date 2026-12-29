# Remote / Shared Deployment

Model B: one Code Factory deployment serves multiple users over HTTPS with
OAuth-protected MCP, local accounts, per-user Jira/GitHub connections, isolated
Executions, and encrypted credential storage. The same application code and
business logic are used as in local mode.

## Required configuration

```env
CODE_FACTORY_APP_ENV=production
CODE_FACTORY_SECRET_KEY=<long-random-secret>
CODE_FACTORY_TOKEN_ENCRYPTION_KEY=<fernet-key>
CODE_FACTORY_LOCAL_AUTH_ENABLED=true
CODE_FACTORY_LOCAL_ACCOUNTS_ENABLED=true
CODE_FACTORY_LOCAL_LOGIN_ONE_CLICK_ENABLED=false
CODE_FACTORY_SESSION_COOKIE_SECURE=true

# Public HTTPS origin; issuer + resource ({base}/mcp) derive from it.
CODE_FACTORY_MCP_PUBLIC_BASE_URL=https://factory.example.com
CODE_FACTORY_MCP_AUTH_ENABLED=true
CODE_FACTORY_MCP_REQUIRED_SCOPES=mcp:tools

CODE_FACTORY_LLM_BASE_URL=...
CODE_FACTORY_LLM_MODEL=...
CODE_FACTORY_LLM_API_KEY=...

# Jira 3LO (see JIRA_SETUP.md) and GitHub App (see GITHUB_SETUP.md)
CODE_FACTORY_ATLASSIAN_AUTH_MODE=3lo
CODE_FACTORY_ATLASSIAN_3LO_CLIENT_ID=...
CODE_FACTORY_ATLASSIAN_3LO_CLIENT_SECRET=...
CODE_FACTORY_ATLASSIAN_3LO_REDIRECT_URI=https://factory.example.com/api/integrations/atlassian/callback
CODE_FACTORY_GITHUB_AUTH_MODE=github_app
CODE_FACTORY_GITHUB_APP_ID=...
CODE_FACTORY_GITHUB_APP_CLIENT_ID=...
CODE_FACTORY_GITHUB_APP_CLIENT_SECRET=...
CODE_FACTORY_GITHUB_APP_PRIVATE_KEY_PATH=/run/secrets/github-app-private-key.pem
CODE_FACTORY_GITHUB_APP_SLUG=...
CODE_FACTORY_GITHUB_APP_REDIRECT_URI=https://factory.example.com/api/integrations/github/callback
```

Notes:

- Production requires `CODE_FACTORY_LOCAL_AUTH_ENABLED=true` for local account
  sign-in; without it `/api/auth/methods` reports local auth disabled and
  readiness reports identity as not configured/misconfigured.
- Production without `CODE_FACTORY_MCP_PUBLIC_BASE_URL` reports MCP HTTP as
  `not_configured`, is not ready, and does **not** expose unauthenticated `/mcp`.
- `http://` public URLs are rejected outside localhost.
- Keep session cookies `Secure` and terminate TLS at a reverse proxy.

## TLS reverse proxy

Place an HTTPS-terminating proxy (Caddy, Traefik, nginx, cloud LB) in front of
the Compose frontend (or directly the backend). It must forward:

- `/api/` — Web UI API
- `/mcp` — MCP Streamable HTTP (SSE-capable; disable buffering, long read
  timeout)
- `/oauth/` — human login/consent pages
- `/authorize`, `/token`, `/register`, `/revoke` — OAuth 2.1 authorization server
- `/.well-known/` — Protected Resource Metadata and Authorization Server Metadata

Example nginx snippet for the TLS terminator:

```nginx
location /api/ { proxy_pass http://127.0.0.1:8080; }
location = /mcp {
    proxy_pass http://127.0.0.1:8080;
    proxy_buffering off;
    proxy_read_timeout 3600s;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto https;
}
location /oauth/ { proxy_pass http://127.0.0.1:8080; }
location ~ ^/(authorize|token|register|revoke)$ { proxy_pass http://127.0.0.1:8080; }
location /.well-known/ { proxy_pass http://127.0.0.1:8080; }
```

For a public deployment, change the Compose port binding from `127.0.0.1` to
the proxy's internal network and never expose backend port 8000 directly.

## Users and sessions

1. Create accounts on the server (passwords hidden, stored as PBKDF2 hashes):

```powershell
docker compose exec backend uv run --no-sync python -m code_factory.identity.cli create-user alice
```

2. Users sign in from the Web UI or during MCP authorization consent.
3. Each user connects Jira and GitHub in Settings → Integrations.
4. Users can review/revoke their Web sessions and MCP client authorizations in
   Settings.

## Isolation and operational properties

- Every API and MCP operation derives the user from the verified session/token;
  ownership checks return 404 for another user's Execution or token family.
- Per-user tokens are encrypted with Fernet under
  `integrations/<provider>/<sha256(user_id)>`; MCP OAuth tokens are stored only
  as hashes.
- Executions still follow the single global Worker invariant: at most one runs
  at a time instance-wide; a launch is rejected with `worker_busy` rather than
  queued. Isolation is about identity, credentials, workspaces, and ownership —
  not parallel execution.
- Graceful shutdown and restart recovery are provided by the FastAPI lifespan
  and `ExecutionManager.recover()` (Running → Interrupted, no auto-resume).
- Structured JSON logs with secret redaction cover authentication, OAuth events,
  integration connections, and MCP tool invocations (no tokens/passwords).
- Storage migrations run at startup and via
  `python -m code_factory.storage.migrations --root /app/backend/var/storage`.
  The MVP uses the JSON store; the migration contract and startup runner are
  ready for a database adapter replacement.

## Docker Compose

```powershell
docker compose up --build -d
```

Health: `GET /api/health` (liveness, used by Compose), `GET /api/readiness`
(identity/LLM/MCP state). Monitor with your platform's log/metric collector on
structured JSON logs; never log request bodies or tokens.

## External dependencies still required for live use

- Real HTTPS domain + certificate.
- LLM endpoint/model/API key.
- Atlassian 3LO client ID/secret and callback registration.
- GitHub App ID/client ID/client secret/private key and callback registration.
- User accounts created by an operator.
