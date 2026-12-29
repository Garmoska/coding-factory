# Phase 5 — Stage 0 Baseline and Checkpoint

Date: 2026-12-29
Repository: `C:\Leonov\coding-factory`
Branch: `develop`
Initial HEAD: `5b3223c0e0e7752c95bec6415101a2b2825ab1f0` (`updated`)
Checkpoint commit: `27e63d1dd8bdb306975dc87f8e9e998421a75fe5`
Checkpoint subject: `checkpoint: complete Code Factory MCP phases 1-4`

## 1. Git state at Stage 0

- Branch `develop`, working tree contained the completed Phases 1–4 MCP work
  from `HOLISTIC_REPORT.md`:
  - 23 modified tracked files (backend, frontend, docs, `.env.example`).
  - 65 untracked files (new MCP/identity/provider modules, tests, deployment
    artifacts, `docs/mcp/`, frontend account/MCP UI + tests, an infographic SVG).
- Staging area was empty before the checkpoint.
- No user-unrelated work was identified: every modification maps to the Phase 1–4
  MCP deliverable inventory in `HOLISTIC_REPORT.md`.
- All Phase 1–4 files were staged with `git add -A` and committed as
  `27e63d1dd8bdb306975dc87f8e9e998421a75fe5` (88 files changed,
  13,394 insertions, 142 deletions). Nothing was pushed.

## 2. Secret scan of the baseline

Scan covered all tracked and untracked (non-ignored) files for AWS keys, GitHub
tokens, `sk-` API keys, private key PEM blocks, Slack tokens, and Google API
keys, plus a placeholder-aware check of local `.env` values (values were never
printed).

Results:

- No real secret is tracked or staged.
- `docs/mcp/GITHUB_SETUP.md` contains only a placeholder example
  (`-----BEGIN RSA PRIVATE KEY-----\n...`), not a real key.
- `backend/.env` exists locally, is ignored by `.gitignore` (`.env`), and was
  **not** committed. It contains uncommitted local values for a Fernet token
  encryption key, GitHub OAuth App client ID/secret, and LLM API key. Because
  these are legitimate local configuration, they were left untouched and
  excluded from Git; they were not exposed by this phase. If that file was ever
  shared, rotate those values.
- Root `.env.example` and `backend/.env.example` contain placeholders only.

## 3. Baseline verification results (before any Phase 5 change)

Backend (`cd backend`):

```text
uv run ruff check src tests                  → All checks passed!
uv run ruff format --check src tests         → 200 files already formatted
uv run pytest --tb=no                        → 719 passed, 2 skipped in 99.15s
```

Frontend (`cd frontend`):

```text
npm run lint                                 → passed
npm run typecheck                            → passed
npm test -- --run                            → 13 files passed, 69 tests passed
npm run build                                → passed (dist built)
```

Dependency / static checks:

```text
uv run --with pip-audit pip-audit            → No known vulnerabilities found
npm audit --audit-level=low                  → found 0 vulnerabilities
uv run --with bandit bandit -q -r src -ll    → no Medium/High findings reported
```

Runtime/tool availability:

- Python 3.13, `mcp==2.3.0`, `mcp-types==2.3.0`, FastAPI 0.165.2,
  Starlette 1.10.0, httpx 0.29.0, cryptography 51.0.1.
- Latest stable MCP specification available at execution time: **2026-07-28**
  (SDK `LATEST_PROTOCOL_VERSION` also `2026-07-28`).
- `claude` CLI (Claude Code 2.1.358) is installed on PATH.
- `docker` and `nginx` are **not** installed in this environment.

## 4. Pre-existing problems carried into Phase 5

1. No application-level login throttling (documented as a limitation).
2. Production remote deployment template/docs omitted
   `CODE_FACTORY_LOCAL_AUTH_ENABLED=true`, so production local-account login
   returned 403 and readiness reported identity not configured/misconfigured,
   while the OAuth login page still accepted passwords.
3. Disabled user accounts were blocked from new logins and OAuth tokens, but
   existing Web sessions stayed valid.
4. DCR confidential client secrets were persisted in plaintext JSON.
5. Origin validation trusted client-supplied `X-Forwarded-Proto`, which both
   weakened the trust boundary and could reject legitimate HTTPS origins behind
   a TLS-terminating proxy that forwarded `X-Forwarded-Proto: http`.
6. Production readiness stayed `ready` when MCP OAuth was misconfigured.
7. `McpTicketService` timeout/cancellation could miss a late-created Execution
   record, leaving a Runner holding the global Worker.
8. Windows JSON storage could fail under concurrent writes to the same key
   (`os.replace` sharing violation) and `Path.resolve()` intermittently returned
   an extended-length `\\?\` path that failed the path-escape check.
9. GitHub App repository URLs were not path-quoted and pagination `Link` URLs
   were followed without origin validation.
10. GitHub App inaccessible-repository failures were mapped to
    `github_not_connected` instead of `github_repository_not_accessible`.
11. OAuth authorization responses did not emit/advertise RFC 9207 `iss`.
12. Web/API security headers (nosniff/referrer/frame/CSP/no-store) were
    incomplete, and the production CORS template still allowed localhost.
13. Unknown-username login timing was not equalized.

All thirteen were addressed during Phase 5 (see the stage reports and
`PHASE_5_IMPLEMENTATION_REPORT.md`).

## 5. Checkpoint verification

After the checkpoint commit:

- Working tree clean.
- `git status --short` empty.
- Checkpoint commit hash: `27e63d1dd8bdb306975dc87f8e9e998421a75fe5`.
- No push performed.
