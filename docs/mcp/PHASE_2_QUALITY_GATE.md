# Phase 2 — Quality Gate Report (MCP Authentication & Authorization)

Status: **PASSED**

## Implemented

- **Specification baseline:** official SDK `mcp==2.3.0` OAuth authorization-server
  framework; OAuth 2.1 Authorization Code + PKCE (S256), RFC 9728 PRM, RFC 8414
  AS metadata, RFC 8707 resource indicators, RFC 7591 DCR, RFC 7009 revocation.
  CIMD intentionally not advertised (DCR fallback). Exact baseline documented in
  `AUTHENTICATION.md`.
- **User model:** internal user ID, auth identity, status, created/last login,
  password hash (PBKDF2-HMAC-SHA256, 600k, salted), policies, non-secret
  integration metadata; operator CLI; local accounts.
- **Session management:** own-session listing via non-secret refs, revoke one,
  revoke-all (keep current), cross-user denial, CSRF/origin enforcement.
- **OAuth endpoints:** `/.well-known/oauth-protected-resource/mcp`,
  `/.well-known/oauth-authorization-server`, `/register`, `/authorize`,
  `/token`, `/revoke`, human `/oauth/authorize` + `/oauth/authorize/login` +
  `/oauth/authorize/decision`.
- **Token security:** opaque tokens/codes stored hashed; audience/resource
  binding enforced (`validate_token_resource=True`); expiry; rotating refresh
  with reuse detection and family revocation; disabled-user rejection; app
  revocation; management API + Settings UI.
- **UI:** account login form, session list/revoke, MCP clients card with revoke
  access, Sign out; existing local login preserved.

## Gate checks and evidence

| # | Requirement | Evidence |
|---|---|---|
| 1 | Remote MCP auth works through a browser | `test_mcp_oauth.py::test_full_browser_oauth_flow_and_mcp_tool_call` runs `/authorize` → `/oauth/authorize` login page → login POST → consent CSRF POST → callback code → `/token` → authenticated Streamable HTTP MCP call |
| 2 | OAuth discovery endpoints correct | `test_discovery_metadata_and_401_challenge` verifies PRM fields, AS metadata endpoints/issuer, `S256`; `test_remote_oauth_metadata_does_not_advertise_cimd` |
| 3 | Authenticated harness accesses MCP tools | Same full-flow test uses the official `streamable_http_client` + Bearer token to list and call `create_from_ticket` |
| 4 | Unauthenticated harness gets correct challenge | 401 with `WWW-Authenticate: Bearer ... resource_metadata=".../oauth-protected-resource/mcp"` asserted |
| 5 | Invalid/expired/revoked tokens rejected | `test_access_token_expiry_revocation_and_audience`, `test_refresh_revocation_and_expired_tokens_over_http` (invalid bearer → 401; family reuse revocation → 401; `/revoke` → 401; clock-advanced expiry → 401) |
| 6 | Audience validation enforced | Provider rejects tokens whose stored resource ≠ configured resource; SDK bearer backend receives `resource_server_url` with validation enabled; unit test inserts other-resource token and asserts rejection |
| 7 | Identity resolved securely | HTTP principal resolver uses only `get_access_token().subject` → active `UserStore` record; never tool arguments; tool rejects extras; disabled user rejected on token verify |
| 8 | Cross-user access prevented by tests | `test_authorization_management_api_cross_user_isolation` (Bob cannot revoke/list Alice's authorization; 404); `test_two_users_remote_mcp_oauth_isolated_executions` (execution ownership/history/API isolation); `test_user_isolation_of_authorizations_and_revocation` |
| 9 | STDIO works without remote OAuth | `test_mcp_stdio.py` (fixture + real entry point) and `test_mcp_phase4_e2e.py::test_local_stdio_mode_reaches_real_execution_manager` |
| 10 | Existing Web UI operational | Full backend + frontend suites pass; new login form preserves one-click fallback; Settings UI tests pass |
| 11 | Relevant automated tests pass | `uv run pytest tests/test_mcp_oauth.py tests/test_users_sessions.py tests/test_mcp_security.py -q` passed; full suite 721 collected (719 passed, 2 skipped) |

## OAuth flow summary

```text
401 challenge → PRM → AS metadata → DCR /register → /authorize (PKCE+resource+state)
→ /oauth/authorize browser login (session cookie) → consent (CSRF)
→ redirect with single-use code + state → /token (code_verifier) → Bearer tokens
→ POST /mcp (resource-bound) → refresh rotation / /revoke / management API
```

## Known limitations

- CIMD not advertised (SSRF avoidance; DCR supported).
- OIDC/SSO is still not implemented and is honestly reported as not configured;
  local accounts are explicitly local.
- No built-in login rate limiting (documented for reverse-proxy controls).
