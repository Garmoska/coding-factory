# Jira Setup (Atlassian OAuth 2.0 3LO)

Code Factory supports two per-user Jira authentication modes:

- `CODE_FACTORY_ATLASSIAN_AUTH_MODE=mcp` (default, unchanged): OAuth 2.1 +
  DCR against Atlassian Remote MCP (`mcp.atlassian.com`).
- `CODE_FACTORY_ATLASSIAN_AUTH_MODE=3lo`: Atlassian OAuth 2.0 three-legged
  OAuth (3LO) with Jira REST operations per user (recommended for per-user Jira
  accounts and multi-site selection).

## 1. Create an Atlassian OAuth 2.0 (3LO) app

1. Go to <https://developer.atlassian.com/console/myapps/> and create an OAuth
   2.0 integration.
2. Under **Permissions**, enable:
   - Jira platform REST API: `read:jira-work`, `write:jira-work`.
   - (Optional) `offline_access` is requested in the authorization URL scope so
     Atlassian issues a refresh token.
3. Under **Authorization**, add the callback URL:
   - Local: `http://localhost:8000/api/integrations/atlassian/callback`
   - Remote: `https://<public-base>/api/integrations/atlassian/callback`
4. Copy the Client ID and Secret into the backend environment (never commit):

```env
CODE_FACTORY_ATLASSIAN_AUTH_MODE=3lo
CODE_FACTORY_ATLASSIAN_3LO_CLIENT_ID=<client-id>
CODE_FACTORY_ATLASSIAN_3LO_CLIENT_SECRET=<client-secret>
CODE_FACTORY_ATLASSIAN_3LO_REDIRECT_URI=http://localhost:8000/api/integrations/atlassian/callback
CODE_FACTORY_ATLASSIAN_3LO_SCOPES=read:jira-work write:jira-work offline_access
```

## 2. Token lifecycle

- Authorization URL: `https://auth.atlassian.com/authorize` with `audience=api.atlassian.com`,
  `client_id`, `scope`, `redirect_uri`, `state`, `response_type=code`,
  `prompt=consent`.
- State is generated per attempt, stored in the user's server-side session, and
  compared in constant time at callback.
- Code exchange: JSON POST to `https://auth.atlassian.com/oauth/token` with the
  client credentials.
- **DCR client reuse**: Atlassian binds refresh tokens to the dynamically
  registered OAuth client. The public DCR `client_id` is persisted per exact
  redirect URI (`var/storage/integrations/atlassian/oauth_clients.json`, no
  secret stored) so a restarted backend or MCP server keeps refreshing with
  the client that authorized the tokens. A refresh rejected with
  `unauthorized_client` is treated as reauthentication required.
- **Rotating refresh tokens**: Atlassian may invalidate the previous refresh
  token on every refresh. Code Factory serializes refresh per
  `(provider, user)` with an in-process async lock plus a cross-process lock
  file under `var/storage/locks/tokens/`, re-reads the stored pair after
  acquiring the lock, and persists the new pair atomically through the encrypted
  token store. Concurrent requests therefore perform one refresh and share the
  rotated token.
- `invalid_grant` on refresh deletes the stored tokens and requires
  reconnection.
- Disconnect revokes the access token at Atlassian (best effort) and deletes
  stored tokens and site metadata.

## 3. Accessible resources and site selection

After callback, Code Factory calls
`https://api.atlassian.com/oauth/token/accessible-resources` with the user's
token and stores the accessible sites (cloud ID, URL, name, scopes) as non-secret
metadata.

- One accessible site: selected automatically.
- Multiple sites: Jira operations fail with
  `atlassian_site_selection_required` until the user chooses a site in
  Settings → Integrations (or `POST /api/integrations/atlassian/sites/select`).
- `GET /api/integrations/atlassian/sites` refreshes and lists sites.
- `GET /api/integrations/overview` shows the selected site and connection time.
- `CODE_FACTORY_ATLASSIAN_CLOUD_ID` can still provide a deployment-wide default
  when no per-user site is selected.

## 4. Jira operations

`JiraRestAdapter` uses
`https://api.atlassian.com/ex/jira/{cloudId}/rest/api/3/...` with the user's
own bearer token:

- issue read (`summary, description, status, issuetype, priority, assignee,
  reporter, created, updated`; ADF description converted to text),
- issue status (launch gate),
- comment creation (ADF document),
- transition listing and execution (IDs discovered from the issue; no hardcoded
  transition IDs),
- error mapping: 401 reauth + stored token removal, 403 permission denied,
  404 not found, 429 rate limited, 5xx/unreachable unavailable; response bodies
  are never exposed.

## 5. Connecting from the local MCP server

In local STDIO MCP mode the Web UI/backend is not required to connect Jira:
when `create_from_ticket` finds no Atlassian connection (or reauthentication
is required, for example after `invalid_grant`), the MCP server binds the
configured loopback callback URI, opens the system browser, validates the
OAuth state, exchanges the code, and persists the encrypted tokens in the
shared token store before retrying the launch. In `mcp` mode without a fixed
`atlassian_client_id`, dynamic client registration is used and an ephemeral
loopback port is chosen when the configured callback port is busy; in `3lo`
mode the pre-registered redirect URI must be free. The wait limit is
`CODE_FACTORY_MCP_CONNECT_TIMEOUT_SECONDS` (default 300 s). Remote HTTP MCP
deployments still connect through the Web UI.

## 6. Testing without live credentials

All tests use `httpx.MockTransport` to simulate Atlassian token, accessible
resource, and Jira REST endpoints (see `tests/test_jira_3lo.py`). Live
Atlassian credentials are **not** required for automated tests; configure the
values above and connect from the UI to verify a live account.
