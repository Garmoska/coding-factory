# Phase 5 — Stage 2 OAuth and Authentication Security

Date: 2026-12-29
Status: **PASSED** — no unresolved Critical or High findings

## 1. MCP OAuth flow reviewed and tested

Protected Resource Metadata (RFC 9728), Authorization Server Metadata
(RFC 8414), Dynamic Client Registration, Authorization Code + PKCE S256,
browser login/consent against the Code Factory local account, redirect URI
validation, token issuance, refresh rotation, reuse detection, revocation,
resource/audience binding, scopes, expiry, and RFC 9207 issuer parameter.

### Positive flow evidence

- Full browser-style flow + MCP tool call over real localhost HTTP:
  `test_mcp_oauth.py::test_full_browser_oauth_flow_and_mcp_tool_call`.
- Two independent users authorize independently and receive separate token
  families; Execution ownership follows the token subject.
- Metadata: PRM `resource={base}/mcp`, AS issuer/endpoints, `S256`, no CIMD
  advertisement, `authorization_response_iss_parameter_supported: true`.
- 401 challenge includes `WWW-Authenticate: Bearer ... resource_metadata=...`.

### OAuth negative test matrix

All executed in `tests/test_phase5_security.py` unless noted:

| Negative case | Observed result |
|---|---|
| Missing PKCE challenge | authorization error redirect, no `code` |
| Short PKCE challenge | `invalid_request`, no `code` |
| PKCE method `plain` | rejected, no `code` |
| Wrong/unregistered redirect URI | `400` direct error, no redirect/code |
| Redirect URI with userinfo | DCR `400` |
| Redirect URI with fragment | DCR `400` |
| Redirect URI with non-loopback HTTP | DCR `400` |
| >10 redirect URIs | DCR `400` |
| Invalid scope at DCR / authorize | `400` / `invalid_scope`, no code |
| Missing `authorization_code` grant / `code` response type | DCR `400` |
| `private_key_jwt` registration | DCR `400` |
| `javascript:` redirect URI | DCR `400` |
| Invalid/missing state handling | state echoed by server; Web OAuth state mismatch tests remain (existing suite); no code on errors |
| Replayed authorization code | `400 invalid_grant` |
| Expired authorization code | `400 invalid_grant` |
| Wrong PKCE verifier | `400 invalid_grant`; code not consumed; correct verifier then succeeds |
| Redirect URI changed at token endpoint | `400 invalid_request`; code not consumed |
| Invalid client secret | `401 invalid_client` |
| Malformed authorization request (missing `client_id`) | `400`, no code |
| Unsupported `response_type` | `unsupported_response_type`, no code |
| Unknown `client_id` | `400`, no code |
| Token intended for another resource | `401` at `/mcp`; authorize request `invalid_target` |
| Insufficient scope token | `403` + `insufficient_scope` challenge |
| Reused refresh token | `400 invalid_grant`; token family revoked; new access token `401` |
| Concurrent refresh with same token | exactly one `200`, one `400`; family revoked on reuse (intentional OAuth 2.1 behaviour) |
| Cross-client refresh token | `400 invalid_grant` |
| Revoked refresh token | `400 invalid_grant` |
| Disabled user access/refresh tokens | `401` on `/mcp`, `400 invalid_grant` on refresh |
| Expired access token | `401` (existing HTTP test) |
| Unauthenticated approval attempt | redirect to login / no code |

## 2. Web authentication review and changes

Reviewed password hashing, login, sessions, expiry, logout, revocation, CSRF,
origin validation, cookie flags, brute-force resistance, user enumeration, and
policy for password recovery (not implemented; accounts created by operator CLI).

Findings and resolutions:

| ID | Severity | Finding | Resolution |
|---|---|---|---|
| F1 | Medium | No application-level login throttling (password guessing and spraying) | Added `LoginThrottle` (sliding window, default 5 failures / 15 min per normalized username, 50 per peer address, configurable via `CODE_FACTORY_LOGIN_MAX_FAILURES`, `..._PER_CLIENT`, `..._WINDOW_SECONDS`). Shared by Web `/api/auth/account-login` and OAuth `/oauth/authorize/login`. Returns `429 login_rate_limited` with `Retry-After`; success clears subject bucket; window expiry restores access. Tests cover web, OAuth, reset, per-client bucket, window expiry. |
| F2 | Medium | Disabled account kept existing Web sessions | `require_session` now verifies the account is active; invalidates the session and returns `401 account_disabled`. Tested with Web session + MCP token + refresh. |
| F3 | Medium | DCR confidential client secrets persisted in plaintext JSON | `McpOAuthStore` optionally encrypts `client_secret` with Fernet (`client_secret_encrypted`); confidential registration is refused (`RegistrationError`) when token encryption is unavailable; public `none` clients unaffected. Existing DCR flow still works. Tested at rest and in exchange. |
| F4 | Medium | Origin check trusted client-supplied `X-Forwarded-Proto`; could also reject valid HTTPS origins behind TLS proxy that forwarded `http` | Rewrote `check_origin` to never consult forwarded headers, reject `null`/credentialed/path origins, and compare same host (explicit ports when pinned), tolerating default scheme/port differences from TLS termination. Tested proxy-origin acceptance, spoofed header rejection, evil/null/credential/path origins. |
| F5 | Low | Unknown-username login timing differed | Dummy PBKDF2 work now executes for unknown users. |
| F6 | Low | Missing browser security headers / cache controls | Added middleware: `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`, CSP `default-src 'none'; frame-ancestors 'none'; base-uri 'none'` on non-HTML responses, `Cache-Control: no-store`/`Pragma: no-cache` for `/api/auth*`, `/api/mcp/*`, `/oauth/*`. Consent pages already had strict CSP/no-store/deny/nosniff/no-referrer. nginx now adds X-Frame-Options, Permissions-Policy and a UI CSP; production `.env.example` CORS origin list is empty for same-origin deployments. |
| F7 | Low | RFC 9207 `iss` missing from authorization responses | Metadata advertises support; approve/deny redirects include `iss` equal to metadata issuer. Tested. |

## 3. Browser security checks

| Control | Status / evidence |
|---|---|
| Consent page CSP | `default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'` |
| Consent page cache/frame/referrer/content type | `Cache-Control: no-store`, `Pragma: no-cache`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff` (tested) |
| Session cookie flags | `HttpOnly`, `Secure` in production, `SameSite=lax` (configurable), `Max-Age` = absolute timeout (tested) |
| CSRF | Web mutations require session CSRF token; consent decision requires session CSRF; tested (existing + new) |
| Origin validation | Same-host origin accepted, foreign/null/credentialed/path origins rejected; CORS list explicit; tested |
| Open redirect | Redirect URIs are exact registered values; DCR restricts https/loopback; `javascript:` rejected; tested |
| Cache-Control | Auth/MCP/consent responses `no-store`; tested |
| CORS | `allow_credentials=True` with explicit configured origins only; production template empty |
| Session expiry | Idle + absolute timeouts enforced in `SessionStore` (existing tests) |
| Password storage | PBKDF2-HMAC-SHA256, 600k iterations, per-user 16-byte salt, constant-time compare |
| User enumeration | Same error message and equalized PBKDF2 work; rate limit applies to unknown usernames too |

## 4. Tooling results

```text
uv run --with pip-audit pip-audit          → No known vulnerabilities found
npm audit --audit-level=low               → found 0 vulnerabilities
uv run --with bandit bandit -q -r src -ll → no findings at Medium/High
uv run ruff check src tests               → All checks passed!
```

## 5. Accepted / residual notes

- **Login throttle is in memory** for the supported single-process deployment;
  counters reset on restart. Distributed/multi-instance deployments should
  additionally rate-limit at the reverse proxy/IdP. Peer address is the direct
  socket address (never a spoofable header); behind a reverse proxy all users
  share the proxy address, so the per-username limit (5) is the primary control
  and the per-client limit is deliberately higher (50).
- **CIMD is not advertised**, avoiding server-side fetches of client metadata
  URLs (SSRF); DCR is the compatibility path (deprecated by 2026-07-28 but
  supported and required by legacy clients). Future CIMD must apply strict
  public-address validation.
- **Strict refresh reuse detection** revokes the token family on a race, as
  required by OAuth 2.1 rotation guidance; clients should serialize refresh.
  Concurrent-refresh test documents this.
- **Revocation endpoints** follow RFC 7009 (200 for unknown token); local
  provider revocation on disconnect remains best effort.
- Password reset/recovery is not implemented; accounts are operator-managed via
  CLI.

## 6. Gate 5.2

| Criterion | Status |
|---|---|
| OAuth negative tests pass | PASSED |
| PKCE and resource binding verified | PASSED |
| Refresh rotation is secure | PASSED |
| Revocation works (access + refresh + family + UI) | PASSED |
| Session isolation enforced | PASSED |
| Browser security controls verified | PASSED |
| No unresolved Critical/High findings | PASSED |
| Security tests pass | PASSED (12 new Stage 2 tests + existing suites) |

**Gate 5.2: PASSED**
