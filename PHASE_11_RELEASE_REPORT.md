# Phase 11 — End-to-End Validation, Hardening, and MVP Release Report

**Date:** 2026-12-09  
**Branch:** `create-initial-code`  
**HEAD:** `a3830eb3b210ae7e80ce7c7b711f0b06861e5850` (“the whole workflow completed”; the live-pilot hardening is in the working tree)  
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md`,
`ai-specs/PHASE_11_E2E_HARDENING_RELEASE.md`, and the Phase 10 handover.

## 1. Release decision

Phase 11 is complete and locally verified, including a **live end-to-end pilot**
on Jira `CALC-4` and the real GitHub repository
`Garmoska/coding-factory-calculator`. The pilot completed on the seventh
Execution: the Reviewer approved the work, Runtime published one commit, and
Jira received the comment and the **In Review** transition. Six failed
iterations exposed and closed live Planner, LLM, tool-budget, and Jira-transition
issues; all are documented in §10. The Phase 11 hardening (scenario-9 repair
loop, integration origin checks, authorization/path/concurrency/Git audits,
555 backend tests) passes. Dependency audits found no known vulnerabilities.

## 2. Defects and hardening changes

| # | Finding | Resolution |
|---|---|---|
| 1 | Phase 7 failed an Execution with `quality_gate_failed` when the Tester reported `tests_passed: false`; Phase 11 scenario 9 requires the failure to return to the Developer. | `workflow/service.py` now routes a failed mandatory test/e2e gate through the same bounded Review-Fix cycle. The five-round bound is preserved; exhaustion reports `review_attempts_exhausted`. Works with and without a planned Reviewer. |
| 2 | `POST /api/integrations/{atlassian,github}/*` mutation routes enforced CSRF but not `check_origin`, unlike every execution/configuration/publication mutation. | Added `check_origin` to connect, disconnect, and Jira comment routes. Verified by the route-authorization matrix. |

No other production behavior changed in Phase 11.

## 3. Verification results (actual)

### Backend

```text
uv run ruff check src tests scripts
All checks passed!

uv run ruff format --check src tests
160 files already formatted

uv run pytest -o addopts="" --tb=short -q
555 passed in 48.37s
```

Baseline was 506 tests; the suite now has **555** tests, including the Phase 11
E2E/hardening tests and the live-pilot regression tests for the Planner contract,
LLM completion limits/truncation, authorization, and Jira transition discovery.

### Frontend

```text
npm run lint          oxlint: clean
npm run typecheck     tsc -b: clean
npm test -- --run     Test Files 4 passed (4); Tests 12 passed (12); 1.92 s
npm run build         31 modules; dist JS 273.59 kB (gzip 81.52 kB);
                      CSS 10.00 kB (gzip 2.61 kB); built in 134 ms
```

### Dependency audits

```text
uv run --with pip-audit pip-audit
No known vulnerabilities found
(code-factory-backend itself is not on PyPI and is skipped, as expected)

npm audit --audit-level=low
found 0 vulnerabilities
```

Resolved direct versions: fastapi 0.165.2, uvicorn 0.56.0, httpx 0.29.0,
jsonschema 4.26.0, mcp 2.3.0, pydantic 2.14.4, pydantic-settings 2.16.4,
cryptography 51.0.1, pyyaml 6.0.4, pytest 9.2.0, ruff 0.17.6; react 19.3.1,
vite 8.4.1, vitest 5.1.2, typescript 7.0.2, oxlint 1.97.0. Lockfiles:
`backend/uv.lock`, `frontend/package-lock.json`.

## 4. End-to-end scenario matrix

Every scenario was executed in this phase via the full backend suite, including
the new consolidated tests, or is explicitly marked as covered by an existing
test. All results below are from the 555-test run.

| # | Scenario | Evidence | Result |
|---|---|---|---|
| 1 | Ticket → Workspace → INIT → Analysis → Plan → Development → Testing → Review → one commit → Push → Jira | `test_phase11_e2e_release.py::test_full_ticket_to_publication_end_to_end` (real local remote) and `::test_api_launch_reaches_publication_and_monitor` (HTTP launch/monitor) | Pass |
| 2 | Fresh `CODE_FACTORY.md` skips INIT | `test_phase5_integration.py::test_fresh_profile_is_not_regenerated_by_init` | Pass |
| 3 | Missing/stale profile invokes INIT | `test_phase5_integration.py::test_stale_profile_is_regenerated_without_a_commit`; `test_project_profile.py` | Pass |
| 4 | INIT failure prevents Ticket Execution | `test_phase5_integration.py::test_init_failure_prevents_ticket_execution` | Pass |
| 5 | Busy Worker rejects a second launch without a record | `test_execution_service.py`, `test_execution_routes.py`; new `test_concurrent_launches_admit_exactly_one` | Pass |
| 6 | Cancellation during development preserves local changes | `test_phase11_e2e_release.py::test_cancellation_during_development_preserves_uncommitted_changes`; controller tests | Pass |
| 7 | LLM temporary error retries | `test_llm_provider.py::test_retry_on_rate_limit_then_success`; `test_agent_runtime.py::test_transient_error_is_retried`; `test_planner_service.py::test_transient_llm_error_is_retried` | Pass |
| 8 | Invalid plan corrected or fails after five attempts | `test_planner_service.py::test_five_invalid_plans_exhaust_with_standard_delays` | Pass |
| 9 | Mandatory test failure returns to Developer | New `test_mandatory_test_failure_returns_to_developer_then_passes`, `..._without_reviewer_repairs_and_completes`, `test_exhausted_mandatory_test_repairs_fail_the_workflow` | Pass (fixed) |
| 10 | Review–Fix cycle and five-attempt exhaustion | `test_workflow_service.py::test_review_fix_loop_runs_fix_retest_and_recheck`, `::test_review_fix_exhaustion_fails_after_five_attempts` | Pass |
| 11 | Git transient push failure retries | `test_publication_git.py::test_transient_push_retries_then_succeeds` | Pass |
| 12 | Uncertain push reconciles by remote SHA/ancestry | `test_publication_git.py::test_uncertain_push_reconciled_by_remote_sha`, `::test_uncertain_push_reconciled_by_ancestry` | Pass |
| 13 | Auth failure/conflict is not retried | `test_publication_git.py::test_auth_failure_is_not_retried`, `::test_conflict_is_not_retried` | Pass |
| 14 | Jira outage after Push does not undo Git | `test_publication_service.py::test_jira_failure_after_push_keeps_git_published` | Pass |
| 15 | Transition discovery and missing-transition handling | `test_atlassian_adapter.py::test_transition_listing_and_execution_are_discovered_dynamically`; `test_publication_jira.py::test_missing_suitable_transition_is_recorded_not_guessed` | Pass |
| 16 | Missing config template fails without inventing config | `test_configuration_integration.py::test_missing_template_fails_and_notifies`; `test_configuration_tools.py` | Pass |
| 17 | Secrets absent from model, logs, reports, History, Git | `test_configuration_canaries.py`; `test_agent_runtime.py` redaction tests; new `test_git_token_is_never_persisted` | Pass |
| 18 | Restart marks Running `Interrupted`; no auto-resume | `test_execution_service.py::test_recovery_marks_running_interrupted_and_skips_corrupt_records`, `::test_shutdown_releases_lock_and_restart_marks_interrupted` | Pass |
| 19 | Workspace cleanup preserves History | `test_execution_service.py::test_cleanup_preserves_active_workspace_and_history`; `test_phase10_ui_contracts.py::test_history_survives_workspace_cleanup` | Pass |
| 20 | Cross-user access denied everywhere | `test_execution_routes.py::test_cross_user_execution_access_is_denied`; new config/publication cross-user cases; new exhaustive route-authorization matrix | Pass |
| 21 | LLM unavailable: server/UI/history usable, launches disabled | `test_execution_routes.py::test_unavailable_llm_prevents_launch`; `test_phase10_ui_contracts.py` | Pass |

## 5. Hardening review

| Area | Validation | Result |
|---|---|---|
| Authorization on every endpoint | AST matrix over all **32** route functions: every non-public endpoint calls `require_session`; every mutation except `local_login`/`logout` calls `require_csrf` **and** `check_origin`. Runtime GET matrix asserts `401 authentication_required` on every protected GET route. | Pass |
| Cross-user access | Execution, History, INIT, plan, workflow, cancellation, configuration, and publication are owner-scoped and return `404` for another user. | Pass |
| Filesystem path safety / symlinks | New tool tests reject symlink escape and `../` traversal for read/write; existing configuration `SafeWorkspacePath` symlink test; Workspace remove/path guards. | Pass |
| Atomic writes / lock recovery / concurrency | Existing atomic JSON storage tests and Worker lock tests; new 5-thread launch race admits exactly one Execution and four `worker_busy` rejections with one record. | Pass |
| Process termination and child cleanup | `test_builtin_tools.py::test_command_timeout_and_cancellation` runs a real child process and kills it; `test_cancellation.py` covers terminate/kill/timeout and post-cancel registration. | Pass |
| Token encryption, refresh, revocation, redaction | `test_oauth_tokens.py`, session tests, log-redaction tests, and the new persisted-token scan (token absent from storage and Workspaces). Disconnect removes tokens. | Pass |
| Git command construction | Argument-list execution with `shell=False`; adversarial branch/issue/repository inputs rejected before Git; static check that the Git surface exposes no merge/rebase/PR and branch creation is create-only (`--force-with-lease` with an empty expected value). | Pass |
| Backup/recovery expectations | `docs/OPERATIONS_RUNBOOK.md` documents storage, backup, restore, restart recovery, retention, and incident actions. | Documented |
| Known limitations | `docs/KNOWN_LIMITATIONS.md` consolidates Phase 2–11 limitations and explicit non-goals. | Documented |

## 6. Release criteria checklist

| Criterion | Result |
|---|---|
| All critical end-to-end scenarios pass | Yes (21/21) |
| No credential exposure | Yes: canaries, redaction, encrypted tokens, persisted-token scan |
| No automatic rollback after a successful Push | Yes: Git surface and publication tests |
| No automatic PR creation or merge | Yes: no such operation exists in the Git surface |
| No queued execution behavior | Yes: one global Worker, reject-on-busy, no `Queued` state |
| Recovery is deterministic and documented | Yes: startup `Interrupted`, no resume, runbook |
| History survives Workspace deletion | Yes |
| No unresolved critical/high defect without acceptance | Yes: the scenario-9 defect was fixed; remaining items are documented limitations, not unresolved high-severity defects |
| Installation, configuration, startup, health, operations documented | Yes: `docs/OPERATIONS_RUNBOOK.md`, READMEs |

## 7. Git state and changed files

Phases 8–11 are committed as `a3830eb3b210ae7e80ce7c7b711f0b06861e5850`
(“the whole workflow completed”). The live pilot then produced 14 modified
files in the working tree; no commit of them was requested.

```text
git status --porcelain: 14 entries
git diff --stat: 14 files changed, 681 insertions(+), 22 deletions(-)
```

Live-pilot changes:

```text
backend/.env.example                                      LLM max-token setting
backend/src/code_factory/core/config.py                   llm_max_tokens
backend/src/code_factory/integrations/atlassian/adapter.py discovery, name/object transition fallbacks
backend/src/code_factory/integrations/atlassian/transitions.py review → done → other policy
backend/src/code_factory/integrations/llm/base.py         explicit truncation error
backend/src/code_factory/integrations/llm/openai_compatible.py max_tokens, finish_reason
backend/src/code_factory/integrations/mcp/tools.py        lister safety, discover/executeRead, tolerant JSON
backend/src/code_factory/planner/service.py               explicit Planner contract examples
backend/src/code_factory/publication/jira_publisher.py    safe transition re-evaluation
backend/tests/test_atlassian_adapter.py                   discovery/fallback tests
backend/tests/test_config.py                              max-token config tests
backend/tests/test_llm_provider.py                        payload/truncation tests
backend/tests/test_planner_service.py                     contract regression test
backend/tests/test_publication_jira.py                    transition policy/retry tests
```

## 8. Risks and deviations

1. **Live MCP transition contract mismatch.** The Atlassian Remote MCP server
   advertises `transitionJiraIssue` string inputs (`transitionId`/
   `transitionName`) but validates object `transition`/`targetStatus` fields.
   Code Factory now retries the specific object-validation failure with
   `targetStatus: {"name": <transition>}`; the live pilot applied CALC-4's
   In Review transition this way. The fallback is bounded and only for that
   validation error.
2. **Live-pilot changes are uncommitted.** Phases 8–11 are committed as
   `a3830eb`; the 14 live-pilot files remain in the working tree. No commit or
   push of them was requested.
3. **Dependency upgrades not performed.** Audits are clean; the resolved graph
   is locked. Any future upgrade requires a full re-verification.
4. **Scenario 9 semantics.** The fix reuses the Phase 7 five-round bound and
   treats a completed Tester/E2E `tests_passed/passed: false` as a repair
   trigger. If a non-test blocking gate also fails, the workflow reports the
   gate failure rather than attempting a test-only repair.
5. **Operator settings used by the pilot.** The live `.env` set the command
   allowlist, 60 tool rounds, a 120 s tool timeout, five LLM retries, and an
   8192-token completion limit. These are deployment settings, not committed
   secrets.

## 9. Release checklist

- [x] Master architecture and prior handovers reviewed.
- [x] Preflight plan approved by the user.
- [x] Scenario-9 workflow defect fixed and tested.
- [x] Integration origin-check hardening applied and tested.
- [x] Backend lint, format, and 555 tests pass.
- [x] Frontend lint, typecheck, 12 tests, and production build pass.
- [x] Python and npm vulnerability audits clean.
- [x] Authorization, path, concurrency, process, credential, and Git audits pass.
- [x] Live E2E on CALC-4: Reviewer approved, Git published, `main` unchanged.
- [x] Published branch independently cloned and 73 tests passed.
- [x] Jira comment verified; In Review transition applied (one comment).
- [x] Planner, LLM completion, tool-budget, and transition regressions covered.
- [x] Operations runbook and known-limitations register authored.
- [x] Handover report, updated handover, and portable ZIP prepared.
- [ ] Architecture review and user acceptance (next step).

## 10. Live pilot on CALC-4 (2026-12-09)

The user approved a live end-to-end pilot against Jira `CALC-4` and
`Garmoska/coding-factory-calculator`. It completed on the seventh Execution
after six failed iterations exposed and closed live integration issues.

**Final Execution:** `a5719a49-8da2-4859-a4c8-1180b1c715aa` — **Completed**.

| Result | Evidence |
|---|---|
| Workflow | INIT → Analyst → Codebase Analyst → Planner → Developer → Tester → E2E Tester → Reviewer **approved** (1 review round) |
| Git | one Runtime commit `6d47ef3b7e35a3fb66373acaa56a415d02b07b20` on `feature/CALC-4-initialize-calculator-web-application`; remote SHA verified; `main` unchanged at `293993e...` |
| Published code | Full FastAPI/Uvicorn/Jinja2 SPA, static CSS/JS, requirements.txt, README, CODE_FACTORY.md; **73 tests passed** from an independent clone of the published branch |
| Jira | one comment (branch, commit, base SHA, tests, review, 6 stages); transition **In Review** (id 32) applied; no duplicate comment |
| Worker | idle; Execution History retained |

**Live issues found and fixed during the pilot:**

1. Planner retry-policy/input-source prompt ambiguity → explicit examples.
2. Developer tool-budget/command-allowlist failure → 60 rounds, 120 s tool
   timeout, `python;pytest;uv;pip`.
3. Planner inventing JSON outputs for fixed role contracts → Markdown-only rule
   for MVP roles.
4. LLM output truncation at the default completion cap →
   `CODE_FACTORY_LLM_MAX_TOKENS=8192` and explicit `finish_reason: length`
   errors.
5. A transient LLM endpoint outage → provider retries 5 and a five-attempt
   Planner retry policy.
6. Jira transition listing selected `editJiraIssue` (a write tool); the live
   server also rejected the advertised string transition inputs with
   object-shape errors → write-tool rejection, `discover`/`executeRead`
   fallback to `listJiraIssueTransitions`, In Review → Done → other policy, and a
   bounded object-shape fallback (`targetStatus: {"name": ...}`) that the live
   server accepted.

**Operator settings used:** `CODE_FACTORY_TOOL_COMMAND_ALLOWLIST=python;pytest;uv;pip`,
`CODE_FACTORY_AGENT_RUNTIME_MAX_TOOL_ROUNDS=60`,
`CODE_FACTORY_AGENT_TOOL_TIMEOUT_SECONDS=120`,
`CODE_FACTORY_LLM_MAX_RETRIES=5`, `CODE_FACTORY_LLM_MAX_TOKENS=8192`.
These are local `.env` values; the ZIP excludes `.env`.

**Remaining live-contract note:** the Atlassian Remote MCP server advertises
`transitionId`/`transitionName` as strings but validates object
`transition`/`targetStatus` fields. The bounded object-shape fallback is
documented in `docs/GIT_JIRA_PUBLICATION.md`; it is used only for that specific
validation error.

The live pilot added 14 modified files (681 insertions, 22 deletions) on top of
the committed `a3830eb` workflow. They are recorded in the handover; no commit
or push of them was requested.

## 11. Handover

`PHASE_11_HANDOVER.zip` contains this report, `PHASE_HANDOVER.md`, `docs/`, the
Phase 11 tests, the changed backend sources/tests, the updated READMEs/CLAUDE.md,
and the prior phase reports. It excludes `.git`, `.env`, virtual environments,
`node_modules`, build output, caches, bytecode, logs, and ZIP archives. No secret
value is included.

**Stop here. Phase 11 is complete; no further phase starts automatically.**
