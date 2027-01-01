# Local / Personal Deployment

Model A: everything runs on the user's machine or private server. There is no
mandatory dependency on a central Code Factory service or remote authentication
service.

## Option 1 — Native (uv + Vite)

### Backend

```powershell
cd backend
uv sync
Copy-Item .env.example .env
# Generate the token encryption key once and place it in .env:
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
uv run uvicorn --factory code_factory.main:create_app --reload --reload-dir src --host 127.0.0.1 --port 8000
```

Storage schema migrations run automatically at startup; they can also be run
explicitly:

```powershell
uv run python -m code_factory.storage.migrations --root var/storage
```

### Frontend

```powershell
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173` (use `localhost`, not `127.0.0.1`, so the session
cookie host matches OAuth callbacks). Vite proxies `/api` to the backend. For
the optional local HTTP MCP endpoint, point the harness at
`http://127.0.0.1:8000/mcp`.

### Local MCP STDIO

```powershell
cd backend
uv run python -m code_factory.mcp_server.stdio
```

- Uses `backend/.env` / environment variables and the local encrypted token
  store.
- Identity is the configured local user (`CODE_FACTORY_LOCAL_USER_ID`, default
  `local-user`); no remote OAuth flow is imposed.
- Stdout is reserved for MCP protocol messages; logs go to stderr.
- The STDIO tool resolves Jira/GitHub credentials from the local encrypted
  token store. If the configured user is not connected (or reauthentication is
  needed), `create_from_ticket` starts a browser OAuth connect itself: it
  listens on the loopback redirect URI, opens the system browser, validates
  the single-use state, exchanges the code, and stores the tokens in the same
  store the Web UI uses, then retries the launch. Tokens and codes are never
  logged or included in the tool result. The wait limit is
  `CODE_FACTORY_MCP_CONNECT_TIMEOUT_SECONDS` (default 300 s);
  `CODE_FACTORY_MCP_BROWSER_CONNECT_ENABLED=false` disables the automatic
  browser connect.
- Atlassian `mcp` mode (dynamic client registration) uses an ephemeral
  loopback callback port if the configured port is busy. Atlassian `3lo` mode
  and GitHub OAuth App mode use the pre-registered redirect URI
  (`http://localhost:8000/...` by default), so stop a backend on that port
  before connecting from MCP. Connecting through the Web UI remains available
  in every mode.

### Optional local HTTP MCP (no OAuth)

In development/test without `CODE_FACTORY_MCP_PUBLIC_BASE_URL`, the backend
mounts `/mcp` on loopback with local identity. The SDK DNS-rebinding guard
restricts Host/Origin to `127.0.0.1`/`localhost`/`[::1]`. Bind the server to
`127.0.0.1` only. Production never enables this unauthenticated mode.

If you want OAuth locally, set
`CODE_FACTORY_MCP_PUBLIC_BASE_URL=http://localhost:8000`, enable
`CODE_FACTORY_LOCAL_ACCOUNTS_ENABLED=true`, create a user with the CLI, and
connect using the remote flow from `HARNESS_CONFIGURATION.md`.

## Option 2 — Docker Compose (personal)

```powershell
Copy-Item .env.example .env
# Fill in secrets/placeholders in .env; generate a Fernet key with:
#   docker compose run --rm backend uv run --no-sync python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
docker compose up --build -d
```

- UI: `http://127.0.0.1:8080` (Compose publishes the frontend nginx port on
  loopback only; backend port 8000 is not published).
- nginx serves the built frontend and proxies `/api/`, `/mcp`, `/oauth/`,
  `/authorize`, `/token`, `/register`, `/revoke`, and `/.well-known/`.
- Persistent volumes: `code_factory_storage` (`var/storage`) and
  `code_factory_workspaces` (`var/workspaces`).
- Health check: backend `/api/health` (Compose waits for it before starting the
  frontend); you can also check `GET /api/readiness`.
- Graceful shutdown: `docker compose stop` sends SIGTERM; uvicorn closes the
  lifespan (readiness stopped, ExecutionManager shutdown, HTTP clients closed).
  Running Executions are marked `Interrupted` on the next startup; History is
  preserved and retries are new Executions.

## Local accounts (optional)

For a trusted single-user machine, one-click local login is the default in
development. For a shared local machine:

```powershell
cd backend
uv run python -m code_factory.identity.cli create-user alice --display-name Alice
```

Set `CODE_FACTORY_LOCAL_ACCOUNTS_ENABLED=true`,
`CODE_FACTORY_LOCAL_LOGIN_ONE_CLICK_ENABLED=false`, and (in production)
`CODE_FACTORY_LOCAL_AUTH_ENABLED=true`.
