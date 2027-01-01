# Git and Jira Publication (Phase 9)

Runtime-owned publication boundary. Agents prepare changes; only the Runtime
creates the commit, pushes it, and publishes to Jira.

## Invariants

- One common commit per Ticket Execution, including `CODE_FACTORY.md`.
- No per-agent commits. No PR creation, merge, rebase, or force push.
- Successful Push is the publication boundary: never automatically revert it.
- Git publication and Jira publication are separate durable states.
- A Jira failure after Push never rolls back Git.
- Secret-bearing files and known secret values never enter the commit.

## Execution flow

```mermaid
stateDiagram-v2
    [*] --> AgentWorkflow
    AgentWorkflow --> PublishingGit: all quality gates pass
    AgentWorkflow --> FailedWorkflow: gates/review/config fail
    FailedWorkflow --> JiraOnHold: config/requirements blocker
    JiraOnHold --> Failed: Execution Failed
    PublishingGit --> GitPublished: commit + verified push
    PublishingGit --> FailedGit: commit/push refused or failed
    FailedGit --> Failed: workspace + local commit preserved
    GitPublished --> PublishingJira
    PublishingJira --> Completed: comment/transition success or unavailable
    PublishingJira --> CompletedJiraFailed: Jira failed after Push
    CompletedJiraFailed --> Completed: safe Jira retry later
```

Top-level Execution states remain exactly `Running`, `Completed`, `Failed`,
`Cancelled`, `Interrupted`. Publication phases are internal
(`publishing_git`, `git_published`, `publishing_jira`).

### Success path

1. Workflow completes and mandatory gates pass.
2. Runtime inspects the Workspace, excludes secret files, validates the staged
   diff, creates the commit, and pushes to the task branch.
3. On verified Push, Runtime posts a Jira comment and attempts the preferred
   review transition (In Review → Done → another review-completion status).
4. Execution becomes `Completed` only after Git publication succeeded. If Jira
   fails, the Execution still becomes `Completed` with `jira_publication=failed`
   and a safe retry operation; development is never rerun.

### Blocked path

Configuration/requirements failures keep Execution `Failed`. When Jira is
available, Runtime comments the explanation and attempts an On Hold transition.
The Blocked state is never used.

### Failed agent workflow path

Other failed agent-workflow attempts (for example `agent_retry_exhausted`,
`review_attempts_exhausted`, or a failed quality gate) also keep Execution
`Failed` and post a **comment-only** Jira report: failure code, bounded
explanation, diagnostics/blocking findings, and the Execution ID so the attempt
can be found in History. No Jira transition is attempted for this mode. If the
comment fails, the publication record is retryable through
`POST /api/executions/{id}/publication/jira/retry` without rerunning the
workflow. Cancellations and Git-publication failures do not post Jira comments.

## Git commands and commit exclusions

```text
git -C <ws> status --porcelain=v1 -z --untracked-files=all
git -C <ws> add --all -- .
git -C <ws> diff --cached --name-only -z
git -C <ws> reset --quiet HEAD -- <secret paths>     # exclude secret files
git -C <ws> diff --cached --no-color --no-ext-diff --unified=0
git -C <ws> -c user.name=<name> -c user.email=<email> commit -m "<KEY>: <summary>"
git -C <ws> rev-parse HEAD
git -C <ws> push origin HEAD:refs/heads/<task_branch>
git -C <ws> ls-remote <clone_url> refs/heads/<task_branch>
git -C <ws> fetch --no-tags origin <branch>:refs/remotes/origin/<branch>
git -C <ws> merge-base --is-ancestor <local_sha> origin/<branch>
```

Secret handling:

1. Phase 8 first adds secret targets to `.git/info/exclude`.
2. The publisher independently classifies staged paths (`configuration.secrets`)
   and unstages secret-bearing files before committing.
3. The staged patch is scanned for every value registered with the shared
   `SecretRedactor`. A known secret fails publication closed.
4. No secret path or value is recorded in the commit, History, or Jira comment.

An empty change set fails with `git_publication_no_changes`.

## Git push retry matrix

| Attempt | Delay before | Notes |
|---|---|---|
| 1 | — | initial Push |
| 2 | 2 s | reconcile remote SHA first |
| 3 | 4 s | reconcile remote SHA first |
| 4 | 8 s | reconcile remote SHA first |
| 5 | 16 s | reconcile remote SHA first |

| Classification | Examples | Retry |
|---|---|---|
| Transient | timeout, DNS, connection reset/refused, TLS/RPC failure, HTTP 5xx, remote hung up | yes |
| Auth | 401/403, authentication failed, could not read Username/Password, repository not found | no |
| Conflict | non-fast-forward, `[rejected]`, fetch first, stale info | no |
| Other | any other Git failure | no |

Uncertain push reconciliation: after any failed Push and before every retry,
Runtime reads the remote branch SHA. Exact equality with the intended commit is
success. Otherwise it fetches the branch and uses `merge-base --is-ancestor` to
detect a remote that already contains the commit. A reconciled push is recorded
once, without a duplicate commit or Push.

On exhaustion (`git_push_exhausted`): Execution `Failed`, Workspace and local
commit preserved, no automatic rerun of the task.

## Jira publication

- Comment as the authenticated user with summary, test results, branch, commit
  SHA, review verdict, and stage count.
- Transition listing and execution tools are selected from the names,
  descriptions, and JSON schemas the MCP server advertises. No tool name,
  transition ID, or status name is hardcoded. Write/edit tools are never treated
  as listers. When the primary list has no lister, Runtime uses the server's
  `discover` → `executeRead` operation path to call `listJiraIssueTransitions`.
- Semantic selection: the success path prefers **In Review**, then **Done**,
  then another review-completion status (QA/verification); `on hold`/`hold` for
  On Hold. A destination named `Blocked` is never selected. Ambiguous or missing
  matches are recorded as `transition_status=unavailable`, and the comment still
  publishes.
- Live contract fallback: if the server rejects the advertised string
  `transitionId`/`transitionName` with an object-validation error
  (`transition`/`targetStatus`), Runtime retries the specific object shape
  (`targetStatus: {"name": ...}`) a bounded number of times.
- Comment and transition are idempotent: a retry skips an already-posted comment
  and an already-applied transition; a retry may re-evaluate a previously
  unavailable transition without reposting the comment.

### Jira retry matrix

| Attempt | Delay before |
|---|---|
| 1 | — |
| 2 | 2 s |
| 3 | 4 s |

| Classification | Retry |
|---|---|
| Timeout, rate limit, unavailable, upstream 5xx | yes |
| Not connected, reauthentication required, permission denied, not found | no (manual retry after fixing) |

Retries are bounded and persisted with attempts, last error, and
`next_action=retry_jira_publication`. `POST
/api/executions/{id}/publication/jira/retry` retries only Jira; it never reruns
development or Git publication.

## Persistence and API

```text
storage/publications/git/<execution_id>.json
storage/publications/jira/<execution_id>.json
```

Git record: status, branch, base SHA, commit SHA, remote SHA, commit message,
excluded paths, attempt log, error.

Jira record: status, mode, comment posted/tool, transition status/name/id/tool,
attempt log, error, next action. The comment body is persisted only to make a
retry possible and is not returned by the API.

API:

```text
GET  /api/executions/{id}/publication
POST /api/executions/{id}/publication/jira/retry
```

Both enforce session ownership; the POST also requires CSRF and an allowed
origin. The Execution public view carries compact `git_publication` and
`jira_publication` summaries in addition to the five-state status.

## Failure semantics

| Failure | Execution | Git | Jira |
|---|---|---|---|
| Secret path/value staged | `Failed` | no commit/push | none |
| Empty change set | `Failed` | no commit/push | none |
| Auth/conflict/exhausted Push | `Failed` | local commit preserved | none |
| Jira outage after Push | `Completed` | published | failed/pending, retryable |
| Jira transition unavailable | `Completed` | published | succeeded, transition unavailable |
| Configuration/requirements blocker | `Failed` | none | comment + On Hold if available |
| Other agent-workflow failure | `Failed` | none | comment-only report with Execution ID and diagnostics (retryable) |
| Cancellation before Push | `Cancelled` | no push | none |
| Cancellation after Push | status unchanged by publication | published | not rolled back |
