# GitHub Setup (GitHub App preferred)

Code Factory supports two per-user GitHub modes selected by
`CODE_FACTORY_GITHUB_AUTH_MODE`:

- `github_app` (preferred): GitHub App user authorization + installation tokens.
- `oauth_app`: the existing GitHub OAuth App flow (still supported).
- `auto` (default): uses GitHub App when its credentials are configured,
  otherwise OAuth App.

## 1. Create and configure a GitHub App

1. GitHub → Settings → Developer settings → **GitHub Apps** → New GitHub App.
2. Homepage URL: your Code Factory URL. Callback URL:
   - Local: `http://localhost:8000/api/integrations/github/callback`
   - Remote: `https://<public-base>/api/integrations/github/callback`
3. Set **Request user authorization (OAuth) during installation** enabled
   (or install separately). Optionally enable **Expire user authorization
   tokens** to require rotating refresh-token handling (supported).
4. **Repository permissions** — only what the existing workflow needs:
   - **Contents: Read and write** (clone, branch push, Runtime commit push).
   - **Metadata: Read-only** (mandatory).
   - No Pull Requests permission is needed because the MVP never opens PRs.
   - No organization/account-wide permissions are requested.
5. Subscribe to no webhooks (none required).
6. Create the App and generate a **private key** (PEM). Store it as a secret or
   mounted file; never commit it.
7. Note the **App ID**, **Client ID**, **Client secret**, and App slug.

```env
CODE_FACTORY_GITHUB_AUTH_MODE=github_app
CODE_FACTORY_GITHUB_APP_ID=<app-id>
CODE_FACTORY_GITHUB_APP_CLIENT_ID=<client-id>
CODE_FACTORY_GITHUB_APP_CLIENT_SECRET=<client-secret>
# Either inline PEM (escape newlines as \n) or a file path:
# CODE_FACTORY_GITHUB_APP_PRIVATE_KEY="-----BEGIN RSA PRIVATE KEY-----\n..."
CODE_FACTORY_GITHUB_APP_PRIVATE_KEY_PATH=/run/secrets/github-app-private-key.pem
CODE_FACTORY_GITHUB_APP_SLUG=<app-slug>
CODE_FACTORY_GITHUB_APP_REDIRECT_URI=https://<public-base>/api/integrations/github/callback
```

## 2. User flow

1. User clicks **Connect GitHub** in Code Factory; the browser is sent to
   GitHub's authorization page with state (no scopes; App permissions govern
   access). The callback validates state, exchanges the code for a user access
   token (with refresh token when enabled), and fetches `/user`.
2. Code Factory discovers the user's installations via
   `GET /user/installations` (personal and organization accounts; suspended
   installations are ignored) and stores non-secret account/installation
   metadata on the user.
3. If the user has no installation, status is `installation_required`; the UI
   links to `https://github.com/apps/<slug>/installations/new` with the App's
   selected-repository install flow. After installing, Refresh/reload shows the
   new installation.
4. Repository metadata and access are derived from the user's installations
   (`GET /user/installations/{id}/repositories`). A repository is usable only if
   it appears in an active installation accessible to that user.
5. Before a Ticket Execution starts, `ExecutionLaunchService` verifies access to
   the requested `owner/name` repository for that user; inaccessible repositories
   are rejected with `github_repository_not_accessible`.
6. Git operations use a short-lived **installation access token** minted with a
   signed RS256 App JWT (`POST /app/installations/{id}/access_tokens`), scoped to
   the single repository and minimal permissions:
   - metadata reads: `contents: read`, `metadata: read`;
   - Git clone/push: `contents: write`, `metadata: read`.
   Installation tokens are cached in memory until shortly before expiry and are
   never persisted or logged.
7. User access tokens are encrypted at rest and refresh through the shared
   single-flight coordinator (rotating refresh tokens supported).
8. Disconnect revokes the user token at GitHub (best effort), clears cached
   installation tokens, deletes stored credentials, and removes metadata.

## 3. Permissions rationale

| Permission | Level | Why |
|---|---|---|
| Contents | Read and write | Fresh clone, task branch creation push, single Runtime commit push |
| Metadata | Read | Mandatory for every GitHub App installation/repository request |

Code Factory does not create PRs, merge, rebase, access Actions, issues, or
organization administration in the MVP.
