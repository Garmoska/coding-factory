# Security Review — MCP Integration

Scope: MCP OAuth 2.1, user/session model, token storage and rotation, Jira 3LO,
GitHub App, MCP input handling, deployment defaults, logging. Reviewed
2026-12-29 against the implementation and automated tests.

## Summary

No critical or high-severity findings remain unresolved in the reviewed scope.
External live provider credentials were unavailable, so provider flows are
verified with mocked HTTP tests; cryptographic protocol verification beyond the
SDK is deferred to the official SDK and `cryptography` library.

## Controls and evidence

| Area | Control | Evidence |
|---|---|---|
| OAuth implementation | Official MCP SDK authorization-server framework; Authorization Code + PKCE S256 required; exact registered redirect URI; state echoed; authorize errors via redirect; resource indicator validated (`invalid_target`) | `tests/test_mcp_oauth.py` browser flow, PKCE/pkce-required, resource rejection |
| OAuth discovery | RFC 9728 PRM + RFC 8414 AS metadata; 401 `WWW-Authenticate` with `resource_metadata` | `test_discovery_metadata_and_401_challenge` |
| Token storage | Opaque random access/refresh/code tokens persisted only as SHA-256 hashes; client secrets only from DCR validation; no plaintext at rest | `test_store_hashes_tokens_at_rest`, `test_store_persists_no_plaintext_oauth_tokens` |
| Token audience binding | Tokens record `resource={base}/mcp`; provider and bearer backend enforce exact resource (`validate_token_resource=True`); other-resource tokens rejected | `test_access_token_expiry_revocation_and_audience` |
| Token lifecycle | Expiry enforced; refresh rotation; reuse detection revokes family; RFC 7009 revocation; disabled user tokens rejected; foreign/unknown tokens rejected | `test_refresh_rotation_and_reuse_detection`, `test_refresh_revocation_and_expired_tokens_over_http` |
| Sessions | Opaque random session ID in HttpOnly cookie; CSRF token; origin check; idle/absolute expiry; listing exposes non-secret refs only | `tests/test_identity_sessions.py`, `tests/test_users_sessions.py` |
| Session revocation | Owner-only revoke via non-secret ref; cross-user 404; revoke-all keep/current; cookie cleared | `test_account_login_and_multiuser_sessions` |
| User isolation | Every API/MCP identity from verified session/token; ownership checks 404; per-user token store keys; per-user MCP token families | `test_two_users_remote_mcp_oauth_isolated_executions`, `test_authorization_management_api_cross_user_isolation` |
| Jira 3LO | State validation; PKCE-free confidential code flow per Atlassian; rotating refresh serialized with async + file lock and re-read; atomic encrypted persistence; reauth deletes tokens; site selection persisted per user; error bodies not exposed | `tests/test_jira_3lo.py`, `tests/test_token_refresh.py` |
| GitHub App | RS256 JWT via `cryptography`; minimal permissions (`contents`, `metadata`) and single-repository scoping; repository access verified through the user's own installations; installation tokens in memory only; encrypted user tokens; best-effort revocation | `tests/test_github_app.py` (including persisted-storage token scan) |
| MCP request validation | Tool schema exactly `ticket` + `repository`; unknown arguments rejected with JSON-RPC `-32602` before schema validation; strict regex; URLs/paths/`..` rejected | `tests/test_mcp_protocol.py`, `test_mcp_tool_service.py`, `test_mcp_http.py` |
| SSRF / unsafe URLs | Repository input can never form a URL/path; clone base URL fixed by config; OAuth redirect URIs restricted to HTTPS or loopback HTTP, no credentials/fragments, max 10; CIMD not advertised so the server never fetches arbitrary client metadata URLs | `test_dcr_redirect_uri_restrictions`, `test_mcp_public_base_url_validation`, `test_parse_repository_rejects_paths_urls_and_injection` |
| Secret exposure | Tool results and logs contain no tokens/secrets/passwords; redactor includes new provider secrets; registration/provider logs omit tokens; STDIO stdout protocol-only | `test_oauth_tokens_and_secrets_never_appear_in_logs`, `test_real_stdio_entrypoint_starts_and_lists_tool`, `test_local_stdio_mode_reaches_real_execution_manager` |
| Provider secret injection | `.env.example` templates use placeholders only; GitHub App private key supports file path or secret env; no secrets committed | `test_env_examples_have_placeholders_and_required_keys` |
| Browser security | Consent page `Cache-Control: no-store`, strict CSP (`default-src 'none'`, `form-action 'self'`, `frame-ancestors 'none'`), no-referrer, nosniff, DENY framing; CSRF required for approval/revocation; origin checks on POSTs | `test_login_consent_csrf_and_deny_paths`, `test_session_management_requires_csrf_and_origin` |
| HTTPS requirement | `mcp_public_base_url` rejects non-HTTPS outside loopback; production does not expose unauthenticated `/mcp` | `test_mcp_public_base_url_validation`, `test_production_without_public_url_does_not_expose_http_mcp` |
| Localhost binding | Local non-production HTTP MCP uses SDK DNS-rebinding guard (loopback hosts/origins only); Compose publishes frontend on `127.0.0.1` only; backend port not published | `test_local_development_mode_reports_local_only`, `test_docker_compose_structure_and_healthcheck` |
| Concurrency | Per-tool-key idempotency lock; per-user token refresh single-flight + cross-process lock; OAuth refresh rotation lock; Worker global lock unchanged | `test_token_refresh.py`, `test_idempotent_replay...` |
| Error handling | Expected failures use safe messages; unexpected exceptions mapped to generic internal errors; provider HTTP bodies never echoed | `test_rest_error_mapping_and_no_body_leak`, `test_mcp_tool_service.py` |

## Threat model notes / accepted decisions

1. **CIMD not implemented.** Advertising CIMD would require the authorization
   server to fetch arbitrary client metadata URLs, creating SSRF and
   availability risks. DCR is enabled with redirect-URI and scope validation.
   Clients fall back to DCR. Recommended future work: CIMD with strict
   HTTPS/public-address validation and caching.
2. **Local accounts are not enterprise SSO.** They are clearly labeled local;
   OIDC/ISSUO remains the enterprise adapter path. Shared deployments should
   enable accounts and disable one-click login, terminate TLS, and place the
   instance behind appropriate network controls. There is no built-in login
   rate limiting; use a reverse-proxy/IdP rate limit for internet-exposed
   deployments (future improvement).
3. **Single-process assumptions.** The global Worker lock, MCP OAuth store, and
   token refresh locks support single deployment instance (the architecture's
   one-Worker invariant). Run one uvicorn process per deployment; do not scale
   horizontally without externalizing storage/locks.
4. **MCP session token verification** reads user status and token records from
   storage on each verification; revocation takes effect immediately.
5. **Refresh token reuse detection** revokes the whole family; a client that
   races two refreshes with the same token will be forced to re-authorize.
   This is intentional OAuth 2.1 rotation behavior.
6. **Jira 3LO token revocation** and **GitHub token revocation** are best effort
   on disconnect; local encrypted credentials and metadata are always deleted.
7. **Local STDIO** trusts the local machine and configured local identity; file
   permissions should protect `var/storage` and `.env`.
