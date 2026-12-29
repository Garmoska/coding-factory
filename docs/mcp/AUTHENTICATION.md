# Authentication and Authorization

## Specification baseline

- Official Python MCP SDK: `mcp==2.3.0` (declared `mcp>=2.3.0`), used for
  standard transports, tool protocol, and its OAuth authorization-server
  framework. Its authorization models align with MCP Authorization (latest
  stable 2026-07-28 specification as referenced by the project brief) and use:
  OAuth 2.1 Authorization Code + PKCE (S256), RFC 9728 Protected Resource
  Metadata, RFC 8414 Authorization Server Metadata, RFC 8707 Resource
  Indicators, RFC 7591 Dynamic Client Registration, and RFC 7009 Revocation.
- The implementation was built against the installed SDK and the cited RFCs; no
  external network documentation fetch was performed in this environment.
- **Client ID Metadata Documents (CIMD):** not advertised
  (`client_id_metadata_document_supported` omitted). This deliberately avoids a
  server-side fetch of arbitrary client URLs (SSRF surface). DCR remains enabled
  by default as the compatibility path; standard MCP clients fall back to DCR
  when CIMD is not advertised. This decision is documented in `SECURITY.md`.

## User model

`code_factory.identity.users.User`:

- `user_id` — stable internal key for ownership, sessions, token store keys,
  Execution history, and MCP token subject.
- `auth_identity` — identity that authenticated the account (e.g. `local:alice`).
- `provider`, `username`, `display_name`, `status` (`active`/`disabled`),
  `created_at`, `last_login_at`, password hash (local accounts only),
  `policies`, non-secret `integrations` metadata.

The configured local user (`CODE_FACTORY_LOCAL_USER_ID`) is bootstrapped on
startup. Additional local accounts are created by the operator CLI:

```powershell
cd backend
uv run python -m code_factory.identity.cli create-user alice --display-name Alice
uv run python -m code_factory.identity.cli list-users
uv run python -m code_factory.identity.cli disable-user alice
```

Passwords are read interactively (hidden) or piped via stdin, and stored as
PBKDF2-HMAC-SHA256 (600,000 iterations, random 16-byte salt, constant-time
comparison). They are never logged or returned by any API.

## Web UI authentication

- Open-source default: `POST /api/auth/local-login` creates a session for the
  configured local user. Enabled in development/test; off in production unless
  `CODE_FACTORY_LOCAL_AUTH_ENABLED=true`.
- Multi-user local accounts: `CODE_FACTORY_LOCAL_ACCOUNTS_ENABLED=true` enables
  `POST /api/auth/account-login` (username/password). One-click local login is
  disabled while accounts are enabled unless
  `CODE_FACTORY_LOCAL_LOGIN_ONE_CLICK_ENABLED=true`.
- `GET /api/auth/methods` reports available local methods (used by the login UI).
- Sessions are opaque random IDs in an HttpOnly cookie (`SameSite`, `Secure`
  as configured); server-side records carry CSRF tokens and idle/absolute
  expiry.
- Session management: `GET /api/auth/sessions` lists only the caller's sessions
  using non-secret 24-hex refs (never cookie values); `POST
  /api/auth/sessions/revoke` revokes one owned session (clearing the cookie if
  current); `POST /api/auth/sessions/revoke-all` revokes all or keeps current.
  Mutations require session + CSRF + origin checks. Cross-user revocation
  returns 404.
- `POST /api/auth/logout` deletes the current session and clears the cookie.
- OIDC/SSO remains unimplemented and is reported honestly as `not_configured`;
  local identity is never presented as SSO.

## Remote MCP OAuth 2.1 flow

Configured by `CODE_FACTORY_MCP_PUBLIC_BASE_URL` (issuer = base URL, resource =
`{base}/mcp`; HTTPS required outside localhost).

1. **Challenge**: unauthenticated `POST /mcp` → `401` with
   `WWW-Authenticate: Bearer error="invalid_token", error_description=...,
   resource_metadata="{base}/.well-known/oauth-protected-resource/mcp"`.
2. **Protected Resource Metadata** (`GET
   /.well-known/oauth-protected-resource/mcp`): resource, authorization
   server, supported scopes (`mcp:tools` by default).
3. **Authorization Server Metadata** (`GET
   /.well-known/oauth-authorization-server`): issuer, authorization/token/
   registration/revocation endpoints, `S256` PKCE support.
4. **Dynamic Client Registration** (`POST /register`): client metadata validated
   (redirect URIs must be HTTPS, or HTTP only for loopback hosts; no
   credentials/fragments; max 10 URIs; scopes limited to configured scopes).
5. **Authorization** (`GET /authorize`): SDK validates client, registered
   redirect URI (exact match), scope, and PKCE challenge; provider validates the
   RFC 8707 `resource` equals this MCP server, then creates a short-lived
   single-use pending request and redirects the browser to
   `/oauth/authorize?request_id=...`.
6. **Browser login and consent** (`code_factory.mcp_server.authorize_routes`):
   - Reuses an existing Code Factory session cookie when present; otherwise
     shows a login page for local accounts (requires
     `local_accounts_enabled`). Successful login creates a server-side session
     cookie and redirects back to consent.
   - Consent page shows the client name, user ID, resource, and scopes;
     `Cache-Control: no-store`, strict CSP, `frame-ancestors 'none'`,
     `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`.
   - Approval requires the session CSRF token and a POST decision; denial
     redirects with `error=access_denied` and the client's `state`.
7. **Authorization code**: single-use opaque code (5-minute TTL), bound to
   client, redirect URI, PKCE challenge, scope, resource, and user; stored hashed.
8. **Token exchange** (`POST /token`, `authorization_code`): SDK verifies
   client authentication, redirect URI, PKCE verifier; provider consumes the
   code atomically and issues an opaque access token (1h default) and rotating
   refresh token (30 days default). Tokens are returned once and stored only as
   SHA-256 hashes.
9. **Refresh** (`POST /token`, `refresh_token`): rotates both tokens; the
   previous refresh token is marked used. Reuse of a used refresh token is
   rejected and revokes the entire token family (reuse detection).
10. **Revocation** (`POST /revoke`) revokes the token family; the UI
    (`/api/mcp/authorizations`, `POST /api/mcp/authorizations/{id}/revoke`)
    lists and revokes the caller's own MCP client connections (cross-user
    returns 404).

Access tokens record `resource = {base}/mcp`, and verification enforces exact
resource binding both in the provider and in the SDK bearer backend
(`validate_token_resource=True`). Verification also rejects unknown, expired,
revoked, or wrong-resource tokens, tokens whose user is missing/disabled, and
foreign tokens (only Code Factory-issued tokens exist in the store — arbitrary
external JWTs are never accepted).

## STDIO authentication

STDIO does not use remote OAuth. It authenticates the configured local user via
`LocalIdentityProvider` (honest failure if local auth is disabled) and uses the
local encrypted token store / environment configuration. Stdout carries only MCP
protocol messages; logs go to stderr. Local HTTP mode (development only,
loopback-restricted by the SDK transport guard) uses the same local identity.
