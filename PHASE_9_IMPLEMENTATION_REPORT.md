# Phase 9 — Git Publication and Jira Workflow: Implementation Report

**Phase:** 9 — Git Publication and Jira Workflow
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**Base commit:** `063ab18e5e947e3552de9757862ac8466086deb5` (Phase 7 implementation)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` §12, §16, §17, §18,
§20; `ai-specs/PHASE_9_GIT_JIRA_PUBLICATION.md`
**Working tree:** Phase 8 and Phase 9 changes are present. Phase 8 was still
uncommitted when Phase 9 began, so the working tree contains both. No Git commit
or push was created for this phase because the user did not request one.

## Status

Phase 9 is complete and locally verified. After all mandatory quality gates pass,
the Runtime creates exactly one common commit from the Workspace, excludes and
validates secrets, pushes to the task branch with the fixed five-attempt policy,
and reconciles uncertain pushes by remote SHA. Jira publication is a separate,
independently persisted and retryable state: a comment as the authenticated user,
dynamic semantic transition discovery (Review/On Hold), and a safe retry that
never reruns development. A Jira failure after Push never rolls back Git.

The backend suite passes **500 tests**, including **44 new Phase 9 tests** (plus
the rewritten Atlassian transition test). No live LLM, Jira, GitHub, or remote
Git call was made. The real-bare-remote test uses local Git only.

## Delivered

### New package `backend/src/code_factory/publication/`

| Module | Responsibility |
|---|---|
| `models.py` | Separate `GitPublicationRecord` and `JiraPublicationRecord`, attempt logs, statuses, public views. |
| `store.py` | `PublicationStore` protocol + JSON adapter for independent Git/Jira records. |
| `git_publisher.py` | One commit, secret exclusion/validation, five-attempt push, transient/auth/conflict classification, exact-SHA and ancestry reconciliation. |
| `jira_publisher.py` | Comment, semantic transition discovery/selection, Review/On Hold, bounded retries, idempotent retry. |
| `messages.py` | Safe success/blocked comment text (no secrets or private reasoning). |
| `service.py` | Coordination plus the safe Jira-only retry and record reads. |

### Jira transition discovery

- New selectors in `integrations/mcp/tools.py` choose a transition-listing tool
  and a transition-execution tool from advertised names/descriptions/schemas.
- `map_transition_options` maps the discovered listing without assuming a fixed
  shape.
- `integrations/atlassian/transitions.py` matches Review and On Hold
  semantically and never selects a destination named `Blocked`.
- `AtlassianJiraAdapter` implements `list_transitions` and `transition_issue`
  (replacing the Phase 2 "unsupported" stubs); comment listing remains
  intentionally unsupported until a live contract is verified.

### Runtime integration

- `execution/models.py`: publication phases (`publishing_git`, `git_published`,
  `publishing_jira`) and `git_publication` / `jira_publication` summaries on the
  Execution record and public view. The five top-level states are unchanged.
- `execution/service.py`:
  - completed workflow → Git publication → Jira publication → `Completed`;
  - Git failure → `Failed`, no Jira publication, Workspace and local commit
    preserved;
  - Jira failure after Push → `Completed` with `jira_publication=failed` and
    retry action;
  - configuration/requirement blocker → comment + On Hold attempt;
  - `publication_for_user` and `retry_jira_publication`.
- `main.py`: constructs the publication store/service and injects it into the
  production workflow path. Existing Planner/Workflow test seams keep their
  historical behavior unless they inject publication explicitly.
- `workspace/git.py`: status, staging, unstaging, staged paths/diff, commit,
  normal push, remote branch SHA, and ancestry check.
- `tools/redaction.py`: `contains_any` for staged-secret detection without
  exposing values.

### API

- `GET /api/executions/{id}/publication` — separate Git/Jira states.
- `POST /api/executions/{id}/publication/jira/retry` — CSRF + origin + owner;
  retries only Jira.

Both enforce session ownership. The Jira public view never returns the persisted
comment body.

### Configuration

```text
CODE_FACTORY_GIT_COMMIT_AUTHOR_NAME=Code Factory
CODE_FACTORY_GIT_COMMIT_AUTHOR_EMAIL=code-factory@localhost
CODE_FACTORY_JIRA_PUBLICATION_MAX_ATTEMPTS=3
CODE_FACTORY_JIRA_PUBLICATION_RETRY_DELAYS_SECONDS=2,4
```

No new dependencies. Git push delays remain fixed at 2/4/8/16 seconds.

## Git publication design

### Exact commands

```text
git -C <ws> status --porcelain=v1 -z --untracked-files=all
git -C <ws> add --all -- .
git -C <ws> diff --cached --name-only -z
git -C <ws> reset --quiet HEAD -- <secret paths>
git -C <ws> diff --cached --no-color --no-ext-diff --unified=0
git -C <ws> -c user.name=<name> -c user.email=<email> commit -m "<KEY>: <summary>"
git -C <ws> rev-parse HEAD
git -C <ws> push origin HEAD:refs/heads/<task_branch>
git -C <ws> ls-remote <clone_url> refs/heads/<task_branch>
git -C <ws> fetch --no-tags origin <branch>:refs/remotes/origin/<branch>
git -C <ws> merge-base --is-ancestor <local_sha> origin/<branch>
```

Credentials remain in the child environment (`http.extraheader`, terminal prompt
disabled), never in argv. There is no PR, merge, rebase, or force push.

### Commit exclusions and validation

1. Phase 8 secret targets are already in `.git/info/exclude`; files therefore
   stay untracked.
2. Independently, every staged path is classified with
   `configuration.secrets.is_secret_file` and the applied configuration request
   paths. Secret paths are unstaged before commit and recorded as excluded.
3. The staged patch is scanned against every value in the shared
   `SecretRedactor`; a known secret fails closed with
   `git_publication_secret_detected` before any commit.
4. Empty change sets fail with `git_publication_no_changes`.

### Push retry matrix

| Attempt | Delay before |
|---|---|
| 1 | — |
| 2 | 2 s |
| 3 | 4 s |
| 4 | 8 s |
| 5 | 16 s |

| Outcome | Retry |
|---|---|
| Timeout, DNS/connection failure, TLS/RPC failure, HTTP 5xx, remote hung up | yes |
| Auth failure (401/403, authentication failed, credentials unreadable, repository not found) | no |
| Conflict (non-fast-forward, `[rejected]`, fetch first, stale info) | no |
| Any other Git failure | no |

Uncertain push: after a failure and before each retry, the remote branch SHA is
read. Exact SHA equality or `merge-base --is-ancestor` proves the commit landed;
publication is recorded once with a `reconciled` attempt and no duplicate
commit/push. Exhaustion records `git_push_exhausted`, fails the Execution, and
preserves the Workspace and local commit.

## Jira publication design

- Comment contains issue key/summary, test outcome, review verdict/rounds, branch,
  commit SHA, and base SHA. It is redacted before persistence/posting.
- Transition tools are discovered from advertised MCP names/descriptions/schemas.
  Transition IDs and status names are never hardcoded.
- Semantic selection: Review for names/destinations containing `review`; On Hold
  for `on hold`/`hold`; `Blocked` is never selected. Missing or ambiguous matches
  are recorded as `transition_status=unavailable`; the comment still publishes.
- Bounded retry: 3 attempts, delays 2 s / 4 s. Transient errors retry; auth,
  permission, and not-found errors are non-retryable but still offer a manual
  retry after the user fixes them.
- Idempotency: a retry skips an already-posted comment and an already-applied
  transition. The persisted comment body enables retry after a restart.

## Persistence

```text
storage/publications/git/<execution_id>.json
storage/publications/jira/<execution_id>.json
```

Git: status, branch, base SHA, commit SHA, remote SHA, commit message, excluded
paths, attempt log, error. Jira: status, mode, comment posted/tool, transition
status/id/name/tool, attempt log, error, next action. No credentials or secret
values are stored.

## Tests

### New coverage (44 tests)

```text
backend/tests/test_publication_git.py               18 tests
backend/tests/test_publication_git_integration.py    2 tests
backend/tests/test_publication_jira.py              13 tests
backend/tests/test_publication_service.py            5 tests
backend/tests/test_publication_routes.py             3 tests
backend/tests/test_atlassian_adapter.py              3 new/rewritten transition tests
```

Coverage includes:

- one commit and verified push; secret file exclusion by classification and by
  explicit configuration path; known-secret staged-diff refusal; empty change
  set; real local bare remote commit/push and remote tree verification;
- transient retry with exact delays; auth and conflict non-retry; uncertain push
  reconciled by exact SHA and by ancestry; five-attempt exhaustion preserving
  the local commit; already-published and local-commit reuse idempotency;
- semantic Review/On Hold selection; missing/ambiguous transition recorded as
  unavailable; `Blocked` never selected; comment transient retry; auth failure;
  transition transient retry without reposting the comment; partial result;
  comment retry exhaustion; retry idempotency; retry ownership;
- full Runtime integration: success (Git then Jira), Git failure blocking Jira,
  Jira failure after Push keeping Git published and retrying separately,
  configuration failure posting On Hold, and retry requiring Git publication;
- API auth, CSRF, separate states, no comment-body echo, and safe Jira retry.

Existing tests were updated only where behavior intentionally changed:
`test_atlassian_adapter.py` now expects implemented transition discovery.
`tests/fakes.py` gained publication-capable Git/Jira doubles and a publication
harness seam.

## Exact commands and actual results

```powershell
cd backend
uv run ruff check src tests scripts
# All checks passed!

uv run ruff format --check src tests
# 157 files already formatted

uv run pytest -o addopts="" --tb=short -q tests/test_publication_git.py tests/test_publication_git_integration.py tests/test_publication_jira.py tests/test_publication_service.py tests/test_publication_routes.py tests/test_atlassian_adapter.py
# 58 passed in 6.48s

uv run pytest -o addopts="" --tb=short -q
# 500 passed in 49.95s
```

No live capability probe, Jira, GitHub, or remote Git operation was run. The
real-Git test uses a temporary local bare repository only.

## Git diff summary

Against `063ab18`, the working tree includes Phase 8 and Phase 9 because Phase 8
was not committed:

```text
31 modified tracked files: 2,110 insertions, 314 deletions
32 untracked files (Phase 8 + Phase 9), including the new publication package
```

Phase 9 new files (2,867 lines, excluding the ZIP):

```text
backend/src/code_factory/publication/{__init__,models,store,git_publisher,jira_publisher,messages,service}.py
backend/src/code_factory/api/routes/publication.py
backend/src/code_factory/integrations/atlassian/transitions.py
backend/tests/test_publication_{git,git_integration,jira,service,routes}.py
docs/GIT_JIRA_PUBLICATION.md
```

Phase 9 modified files:

```text
CLAUDE.md
README.md
backend/.env.example
backend/README.md
backend/src/code_factory/core/config.py
backend/src/code_factory/execution/{models,naming,service}.py
backend/src/code_factory/integrations/atlassian/adapter.py
backend/src/code_factory/integrations/mcp/tools.py
backend/src/code_factory/main.py
backend/src/code_factory/tools/redaction.py
backend/src/code_factory/workspace/git.py
backend/tests/{fakes,test_atlassian_adapter}.py
PHASE_HANDOVER.md
```

## Security notes

- The Runtime alone commits, pushes, comments, and transitions Jira.
- Git credentials are environment-only and sanitized from diagnostics.
- Secret-bearing paths are unstaged and recorded; a known secret value in the
  staged patch fails publication closed before any commit.
- Jira comments contain only metadata and are redacted.
- Publication records and History contain no credentials or secret values.
- The retry API is owner-authorized, CSRF-protected, and origin-checked.

## Known issues, risks, and deviations

1. **Live Jira transition contracts:** tools are discovered dynamically, but the
   live Atlassian Remote MCP transition tool names and OAuth scopes have not been
   verified. If the server advertises no suitable listing/execution tool, the
   comment still publishes and the transition is recorded as `unavailable`.
   This fails explicitly rather than guessing or hardcoding.
2. **Uncertain Jira comment:** an ambiguous comment failure can duplicate the
   comment on retry because comment listing is not implemented. Git push is
   reconciled by SHA; Jira comments are not.
3. **Execution status after Jira failure:** the Execution is `Completed` once
   Git publication succeeds, with the Jira state separately `failed`/`partial`
   and retryable. This keeps the Git publication boundary authoritative.
4. **Empty change set fails** rather than publishing nothing; a completed task
   with no changes is treated as a defect.
5. **Git retry is not exposed via API.** Only Jira publication has a safe retry;
   a failed Git publication requires a new Execution, as specified.
6. **Live verification pending:** GitHub OAuth, live Jira, and a real remote
   GitHub push remain unverified; tests use local Git and fake MCP contracts.
7. **Phase 8 uncommitted:** the working tree also contains the Phase 8 changes;
   `git diff HEAD` therefore includes both phases.
8. **No commit/push for this phase** was created because it was not requested.

## Acceptance criteria

| Criterion | Result |
|---|---|
| One common Runtime commit; agents never commit/push | Yes |
| Push verified; no PR/merge/rebase | Yes |
| Secret files excluded and validated | Yes — classification, unstaging, staged canary scan |
| Five attempts, 2/4/8/16 s, transient only | Yes |
| Auth/conflict non-retryable | Yes |
| Uncertain push reconciled by SHA | Yes — exact SHA and ancestry |
| Exhaustion preserves Workspace/local commit | Yes |
| Jira comment as authenticated user | Yes — adapter fetches/refreshes the user token |
| Transitions discovered dynamically/semantically | Yes — advertised schema; no IDs hardcoded |
| Review transition, On Hold for blockers | Yes |
| Blocked state not used | Yes |
| Jira failure after Push does not roll back Git | Yes |
| Separate persisted Git/Jira states | Yes |
| Bounded Jira retry; safe retry without rerun | Yes |
| Tests: transient/permanent, uncertain push, idempotency, secret exclusion, dynamic transitions, outage, exhaustion | Yes |

## Handover package

`PHASE_9_HANDOVER.zip` contains this report, `PHASE_HANDOVER.md`, the new
`docs/GIT_JIRA_PUBLICATION.md`, the changed source/tests/docs/config, the agent
definitions, and the unchanged supporting repository documentation. It excludes
`.git`, `.env`, virtual environments, `node_modules`, build output, caches,
bytecode, logs, and ZIP archives. No secret value is included.
