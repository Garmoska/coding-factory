# Phase 5 — Stage 4 Live Jira and GitHub Integration Validation

Date: 2026-12-29
Status: **BLOCKED (live provider validation)** — mocked validation **PASSED**

## 1. External configuration discovery (names only; no values printed)

Environment and `backend/.env` were inspected without printing values:

| Setting group | Required variables | Present? |
|---|---|---|
| Atlassian 3LO | `CODE_FACTORY_ATLASSIAN_3LO_CLIENT_ID`, `..._CLIENT_SECRET`, `..._REDIRECT_URI` | **MISSING** (commented placeholders only) |
| GitHub App | `CODE_FACTORY_GITHUB_APP_ID`, `..._APP_CLIENT_ID`, `..._APP_CLIENT_SECRET`, `..._APP_PRIVATE_KEY` or `..._PRIVATE_KEY_PATH`, `..._APP_SLUG`, `..._APP_REDIRECT_URI` | **MISSING** |
| GitHub OAuth App (legacy mode, not GitHub App) | `CODE_FACTORY_GITHUB_CLIENT_ID`, `..._CLIENT_SECRET`, `..._REDIRECT_URI` | SET locally (ignored `.env`) |
| LLM | `CODE_FACTORY_LLM_BASE_URL`, `..._MODEL`, `..._API_KEY` | SET locally (ignored `.env`) |
| Remote MCP | `CODE_FACTORY_MCP_PUBLIC_BASE_URL` | MISSING |

No credential was sent to any external service, and no external state was
modified. The existing GitHub OAuth App credentials were **not** used as a
substitute for GitHub App credentials and were not exercised live.

## 2. Live Jira validation

**Status: BLOCKED.**

Not attempted live because Atlassian 3LO client credentials/callback
registration are absent. Exact prerequisites to unblock:

1. Register an Atlassian OAuth 2.0 (3LO) app with callback
   `https://<public-base>/api/integrations/atlassian/callback` and scopes
   `read:jira-work write:jira-work offline_access`.
2. Set `CODE_FACTORY_ATLASSIAN_AUTH_MODE=3lo`,
   `CODE_FACTORY_ATLASSIAN_3LO_CLIENT_ID`,
   `CODE_FACTORY_ATLASSIAN_3LO_CLIENT_SECRET`,
   `CODE_FACTORY_ATLASSIAN_3LO_REDIRECT_URI`, plus the application public base
   URL (HTTPS) for remote mode.
3. Use a disposable Atlassian site/test issue for read-only checks; do not
   transition or comment on real tickets during validation.

Steps not executed live (documented for the follow-up run): browser authorize →
consent → callback → accessible-resource discovery → site selection (auto for a
single site, explicit for multiple) → issue read/status → refresh → disconnect
and reconnect.

## 3. Live GitHub App validation

**Status: BLOCKED.**

Not attempted live because GitHub App credentials are absent. Exact
prerequisites to unblock:

1. Register a GitHub App with App ID, client ID/secret, RSA private key, slug,
   callback `https://<public-base>/api/integrations/github/callback`; minimum
   permissions Contents read/write + Metadata read.
2. Set `CODE_FACTORY_GITHUB_AUTH_MODE=github_app`,
   `CODE_FACTORY_GITHUB_APP_ID`, `..._APP_CLIENT_ID`, `..._APP_CLIENT_SECRET`,
   `..._APP_PRIVATE_KEY_PATH` (or inline key), `..._APP_SLUG`,
   `..._APP_REDIRECT_URI`.
3. Install the App on a disposable repository accessible to the test account.

Steps not executed live: user authorization → callback → installation
discovery → repository discovery/selection → repository-scoped installation
token creation → expiry/refresh → disconnect/reconnect. No branches, commits,
or PRs were created.

## 4. Mocked provider validation performed

All provider HTTP interactions below used `httpx.MockTransport` (clearly
mocked); real transport tests are separately labelled in Stage 1/5.

Existing mocked suites (all green in the full run):

- `tests/test_jira_3lo.py`: authorization URL/state, code exchange, refresh
  rotation persisted encrypted, invalid refresh → reauth, accessible resources,
  revocation, REST read/comment/transitions, multi-site selection flow,
  single-site auto-select, error mapping without body leakage, disconnect,
  expired-without-refresh, 3LO HTTP routes.
- `tests/test_github_app.py`: RS256 App JWT signature/structure, invalid key,
  user OAuth exchange/refresh/revoke, installations/repository discovery,
  suspended installation ignored, access checks, installation token cache and
  expiry/refresh, minimal permissions and single-repo scoping, error mapping,
  user-token 401 → reauth, disconnect/revoke, route flow and storage scan.
- `tests/test_token_refresh.py`: single-flight, atomic rotation, reauth,
  temporary outage, cross-thread + file-lock serialization, missing/expired.
- `tests/test_phase5_multiuser.py`: 8-way concurrent refresh for both
  providers with exactly one upstream call and rotated persistence.

New Phase 5 cross-provider test (`tests/test_phase5_providers.py`):

- Real `JiraRestAdapter` + real `GitHubAppAdapter` behind `create_app`, real
  `ExecutionLaunchService`, mocked provider HTTP:
  - Alice and Bob each use their own encrypted Jira 3LO token against their own
    selected Atlassian cloud site (`cloud-alice` vs `cloud-bob`); Jira REST
    reads observe the matching bearer token only.
  - Alice and Bob each use their own GitHub App user token against their own
    installation (`101` vs `202`); installation access tokens are requested per
    repo with `{"permissions":{"contents":"write","metadata":"read"}}` and
    `{"repositories":["repo"]}`; tokens stay in memory only.
  - Bob launching a repository that exists only in Alice's installation is
    rejected as `github_repository_not_accessible` (not `github_not_connected`).
  - `revoke_and_disconnect` for Alice calls provider revocation and removes only
    Alice's credentials; Bob's tokens remain usable.
  - Storage files and public Execution representation contain none of the
    Jira/GitHub user tokens, installation tokens, client secrets, or private
    app secret canaries.

### Defect fixed during Stage 4

`ExecutionLaunchService._resolve_github_token` mapped
`IntegrationResourceNotFound` / `IntegrationPermissionDenied` (raised by
GitHub App repository-scoped token resolution) to `github_not_connected`.
It now maps them to `github_repository_not_accessible` (403), fixing both the
error semantics and permission reporting.

## 5. Credential leak checks

- Provider tokens persisted only encrypted (Fernet); MCP OAuth tokens/codes
  stored as SHA-256 hashes; DCR client secrets now encrypted (see Stage 2).
- Logs redact configured secrets and sensitive keys; existing log-exposure
  tests plus provider canary scans pass.
- Tool results (`McpExecutionResult`) and `record.to_public_dict()` contain no
  credentials; tested.
- GitHub installation tokens are memory-only and cleared on disconnect for the
  user's installations.

## 6. Gate 5.4

| Criterion | Status |
|---|---|
| Mocked Jira and GitHub tests pass | PASSED |
| Real provider tests pass where credentials are available | **BLOCKED** — no Atlassian 3LO or GitHub App credentials available; not executed |
| Provider test status honestly reported | PASSED |
| Repository permission enforcement works (mocked) | PASSED |
| Jira site selection works (mocked) | PASSED |
| Refresh and revocation behaviour works (mocked) | PASSED |
| No credentials leak into logs, prompts, results, storage | PASSED |

**Gate 5.4: BLOCKED** for live provider validation; mocked scope PASSED.
