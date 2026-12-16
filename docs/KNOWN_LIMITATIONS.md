# Code Factory — Known Limitations and Deferred Features

**Baseline:** Phase 11 MVP release, 2026-12-09.

This register consolidates the limitations accepted in Phases 2–10 and the
findings of the Phase 11 validation. It is the authoritative list of what the
MVP deliberately does **not** do.

## Identity and deployment

1. **Local identity only; OIDC/SSO is not implemented.** The open-source default
   authenticates a configured local user. Readiness reports SSO as not
   configured, and the UI never presents local identity as SSO. An instance
   exposed beyond a trusted network must sit behind an authenticating proxy or
   use a future OIDC adapter.
2. **Single process, single global Worker.** There is no queue, no second
   Worker, and no horizontal scaling. The atomic file lock assumes a filesystem
   that honors OS locks; network filesystems may not.
3. **Filesystem/JSON persistence.** Storage is behind interfaces, but there is
   no database adapter in the MVP. Multi-instance deployment is unsupported.
4. **No background cleanup scheduler.** Workspace cleanup runs at startup and
   through the service method; a long-running process does not sweep on a timer.
5. **Abandoned session files are not swept by a background job.** Expired
   sessions are removed when accessed.

## External integrations

6. **Live external behavior was verified on one pilot, not a production fleet.**
   On 2026-12-09 the live pilot on Jira `CALC-4` exercised real GitHub OAuth, a
   real push, a real Jira comment, and the In Review transition. The Phase 4
   DeepSeek capability probe remains the LLM evidence. Other repositories,
   sites, and workflows may behave differently.
7. **The live Atlassian MCP transition tool has a contract mismatch.** It
   advertises string `transitionId`/`transitionName` inputs but validates object
   `transition`/`targetStatus` fields. Code Factory discovers transitions via
   the primary lister or `discover`/`executeRead`, never selects a write tool as
   a lister, prefers In Review → Done → other review-completion statuses, and
   uses a bounded object-shape fallback only for that validation error. If the
   server rejects every shape, the comment still publishes and the transition is
   recorded `unavailable`.
8. **An uncertain Jira comment may duplicate on retry.** Comment listing is not
   implemented. The live pilot posted once and the safe retry skips a posted
   comment, but an ambiguous comment failure can still duplicate. Git push is
   reconciled by exact SHA or ancestry; Jira comments are not.
9. **Git publication has no API retry.** Only Jira publication has a safe retry;
   a failed Git publication requires a new Execution.
10. **GitHub metadata uses the backend-only REST adapter by default.** The MCP
    metadata mode is optional and its tool surface varies. GitHub API rate
    limits and repository permissions apply.
11. **OAuth token persistence requires the encryption key.** Without
    `CODE_FACTORY_TOKEN_ENCRYPTION_KEY`, integration connection flows cannot
    persist tokens and are refused.

## Execution and workflow

12. **Launch is synchronous over HTTP.** The launch request performs clone,
    INIT, planning, workflow, and publication inline; long operations can hold
    the request open. A configuration request keeps it pending until submit,
    cancel, or timeout.
13. **One LLM model for all agents.** There is no per-agent model mapping.
14. **The command tool is disabled until an operator configures an exact argv
    allowlist.** Agents must report that they cannot run tests/builds otherwise.
    The live pilot used `python;pytest;uv;pip`, 60 tool rounds, a 120 s tool
    timeout, `CODE_FACTORY_LLM_MAX_TOKENS=8192`, and five LLM retries for a
    multi-file scaffold. Windows `.cmd`/`.bat`/`.ps1` launchers are rejected.
15. **Configuration formats are deliberately narrow:** dotenv, properties, and
    top-level JSON/YAML/TOML scalar keys. Nested TOML tables, floats, and
    non-scalar values are rejected; no format is invented when no working file
    or template exists.
16. **Submitted secret values live in process memory for redaction** and are
    not persisted as a durable secret store. They disappear with the process.
17. **Five review/repair rounds total.** A mandatory test failure now returns to
    the Developer (Phase 11), but exhaustion still fails the Execution.
18. **Cancelled/Interrupted Executions cannot resume.** A retry is a new
    Execution with a new ID and a fresh clone.

## UI and observability

19. **Live per-stage progress shows stage boundaries, not tool-level activity.**
    The workflow record is persisted while running with completed stages and
    the active stage; detailed tool-call progress remains internal to the Agent
    Runtime until the stage finishes.
20. **History grouping is client-side.** `GET /api/executions` returns a flat
    owner-scoped list.
21. **Retry delay display is computed from attempt timestamps.** The fixed
    publication retry policy is not stored per attempt.
22. **No screenshots or browser automation.** UI verification is by
    component/contract tests and a production build.
23. **The development test page is not served in production.**

## Explicit non-goals (by architecture)

24. No automatic pull-request creation.
25. No automatic merge or rebase of task branches.
26. No automatic rollback after a successful Push.
27. No queued or `Queued` Execution state.
28. No multiple concurrent Workers.
29. No analytics dashboards or graphical plan editor.
30. No Docs Agent or DevOps Agent.

## Dependency policy

31. `pyproject.toml` and `package.json` declare minimum/ranged versions; the
    resolved graph is pinned by `backend/uv.lock` and
    `frontend/package-lock.json`. Dependency upgrades require review and a
    re-run of the full verification suite.
