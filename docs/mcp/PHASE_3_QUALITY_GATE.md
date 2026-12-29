# Phase 3 — Quality Gate Report (Per-User Jira & GitHub)

Status: **PASSED**

## Implemented

- **Token refresh coordinator** (`integrations/oauth/refresh.py`): per
  (provider, user) async lock + cross-process OS file lock, re-read after lock,
  atomic rotated-token persistence, reauth deletes, temporary failures preserve
  the bundle. Wired into existing GitHub/Atlassian adapters and new adapters.
- **Atlassian 3LO** (`atlassian/auth3lo.py`, `atlassian/rest_adapter.py`):
  authorization URL with state/offline_access, code exchange, rotating refresh,
  accessible-resource discovery, per-user site selection (auto single, explicit
  multiple), Jira REST issue/status/comment/transitions, error mapping, best-effort
  revocation, metadata.
- **GitHub App** (`github/app_jwt.py`, `app_oauth.py`, `app_adapter.py`):
  RS256 App JWT, user authorization with refresh, installation discovery
  (personal/organization; suspended filtered), repository listing/access check,
  repo-scoped installation tokens (read for metadata, write for Git) with
  minimal `contents`/`metadata` permissions, in-memory cache, revoke/disconnect,
  metadata. Modes: `auto` (prefer App), `github_app`, `oauth_app`.
- **Routes/UI:** connect/callback/disconnect adapted; `/api/integrations/atlassian/sites`,
  `/api/integrations/atlassian/sites/select`, `/api/integrations/overview`;
  Settings page shows Jira status/selected site/site selector, GitHub
  status/account/installations/install link/available repositories, last
  authentication; MCP calls resolve credentials internally from the
  authenticated user.

## Gate checks and evidence

| # | Requirement | Evidence |
|---|---|---|
| 1 | Different users connect different Jira accounts | `test_jira_3lo.py` (per-user tokens/metadata); `test_mcp_phase4_e2e.py` distinct Jira tokens and per-user Jira launch-gate identity (Alice's launch reads as Alice, Bob's as Bob; no cross-calls) |
| 2 | Different users connect different GitHub accounts | `test_github_app.py` (per-user token store keys, metadata); `test_mcp_phase4_e2e.py` distinct GitHub tokens resolved per user and recorded in Git auth environment per execution |
| 3 | Jira site selection works | `test_multi_site_selection_flow`, `test_after_connect_auto_selects_single_site`, route test `test_3lo_routes_connect_site_select_and_disconnect`, Settings UI test select → `Use site` |
| 4 | GitHub repository access validated | `test_installations_repository_discovery_and_access_check` (accessible, inaccessible, suspended installation rejected); launch service verification test via GitHub App `get_repository`; `test_installation_required_when_no_installations` |
| 5 | Refresh token rotation works | `test_refresh_rotation_and_reuse_detection`, `test_refresh_rotation_persists_new_pair_and_invalid_refresh_requires_reauth`, `test_expired_user_token_is_refreshed_and_rotated`; concurrent refresh tests (`test_token_refresh.py` asyncio gather + cross-thread/file lock with shared storage) |
| 6 | Credentials encrypted and isolated | Fernet `EncryptedTokenStore`; tests assert plaintext absent from stored files; MCP tokens hashed at rest; GitHub installation tokens not persisted (`test_github_app_routes...` storage scan); `test_mcp_security.py::test_store_persists_no_plaintext_oauth_tokens` |
| 7 | Provider revocation handled | Jira `test_disconnect_and_revoke`; GitHub `test_on_connected_disconnect_and_revoke`; 401 deletes stored tokens and requires reconnect (`test_user_api_401_requires_reauthentication`, Jira error mapping 401) |
| 8 | Existing Web UI integrations continue to work | `test_integration_routes.py` passed unchanged; frontend 13 files/69 tests passed, lint/typecheck clean |
| 9 | MCP execution resolves correct user's integrations | `test_mcp_phase4_e2e.py::test_two_users_remote_mcp_oauth_isolated_executions` asserts per-user provider resolution, Jira identity calls, Git token usage, and isolated results/ownership |
| 10 | Cross-user credential access impossible in tests | Per-user store keys; MCP management API cross-user 404; E2E cross-user execution history access raises `execution_not_found`; Web API cross-user 404; authorization lists only own families |
| 11 | Relevant automated tests pass | `uv run pytest tests/test_token_refresh.py tests/test_jira_3lo.py tests/test_github_app.py tests/test_mcp_phase4_e2e.py tests/test_mcp_security.py -q` passed; full suite 721 collected (719 passed, 2 skipped) |

## Provider setup requirements

- **Atlassian 3LO:** OAuth 2.0 (3LO) app with redirect
  `.../api/integrations/atlassian/callback`, scopes
  `read:jira-work write:jira-work offline_access`. See `JIRA_SETUP.md`.
- **GitHub App:** callback `.../api/integrations/github/callback`, App ID,
  Client ID/secret, RSA private key (file or inline), slug; repository
  permissions **Contents: read/write** and **Metadata: read only**. See
  `GITHUB_SETUP.md`.
- Tests are fully mocked (`httpx.MockTransport`); no live provider credentials
  were available or used. Documentation distinguishes mocked tests from live
  setup steps.

## Token lifecycle

- Jira: access + rotating refresh tokens encrypted at rest; single-flight refresh
  (async + cross-process file lock) re-reads storage to avoid using an
  invalidated refresh token; invalid_grant deletes tokens → reauth.
- GitHub App: user access token (with refresh when GitHub expires tokens)
  encrypted at rest; installation tokens minted on demand, cached in memory
  until near expiry, scoped to one repository and minimal permissions.
