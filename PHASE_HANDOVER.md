# Phase 11 Handover — End-to-End Validation, Hardening, and MVP Release

**Phase:** 11 — End-to-End Validation, Hardening, and MVP Release
**Date:** 2026-12-09
**Branch:** `create-initial-code`
**HEAD:** `a3830eb3b210ae7e80ce7c7b711f0b06861e5850` (“the whole workflow completed”; live-pilot hardening in the working tree)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` and
`ai-specs/PHASE_11_E2E_HARDENING_RELEASE.md`

## Status

Phase 11 is complete and locally verified, including a **live end-to-end pilot**
on Jira `CALC-4` and the real GitHub repository
`Garmoska/coding-factory-calculator`. The pilot completed on the seventh
Execution: the Reviewer approved the work, Runtime published one commit, and
Jira received the comment and the **In Review** transition. The 21 required
scenarios were validated, the security/recovery invariants were audited, and
release/operations documentation was produced. Dependency audits found no known
vulnerabilities.

Two production changes were made in Phase 11:

1. **Scenario 9 defect fixed.** A mandatory test failure reported by a completed
   Tester or E2E Tester now returns to the Developer through the same bounded
   Review-Fix cycle. Previously the Execution failed immediately with
   `quality_gate_failed`.
2. **Origin-check hardening.** Atlassian/GitHub connect, disconnect, and Jira
   comment mutation routes now enforce the same `check_origin` used by every
   execution/configuration/publication mutation, in addition to CSRF.

The live pilot then added the Planner-contract, LLM completion/truncation,
retry-budget, transition-discovery, and Jira transition-policy fixes listed in
`PHASE_11_RELEASE_REPORT.md` §10. Phases 8–11 are committed as `a3830eb`
(“the whole workflow completed”); the 14 live-pilot files remain in the working
tree because no commit of them was requested.

Detailed evidence, the full 21-scenario matrix, the security review, the live
pilot evidence, and the release checklist are in `PHASE_11_RELEASE_REPORT.md`.
Operational procedures are in `docs/OPERATIONS_RUNBOOK.md`; accepted limitations
are in `docs/KNOWN_LIMITATIONS.md`.

## Live pilot (2026-12-09)

- **Execution:** `a5719a49-8da2-4859-a4c8-1180b1c715aa` — **Completed**.
- **Workflow:** INIT → Analyst → Codebase Analyst → Planner → Developer →
  Tester → E2E Tester → Reviewer **approved** (1 review round).
- **Git:** commit `6d47ef3b7e35a3fb66373acaa56a415d02b07b20` on
  `feature/CALC-4-initialize-calculator-web-application`; remote SHA verified;
  `main` unchanged at `293993e...`.
- **Published code:** full FastAPI/Uvicorn/Jinja2 SPA; an independent clone of
  the published branch passed **73 tests**.
- **Jira:** one comment (branch, commit, base SHA, tests, review, 6 stages);
  transition **In Review** (id 32) applied; no duplicate comment.
- **Live fixes:** Planner contract examples, Markdown-only role outputs,
  `max_tokens=8192` + truncation errors, LLM retry budgets, safe transition
  lister selection, `discover`/`executeRead` listing, In Review → Done → other
  policy, and a bounded object-shape transition fallback.

## Delivered

- **Consolidated E2E tests** (`backend/tests/test_phase11_e2e_release.py`):
  - Full ticket → fresh Workspace → INIT → plan → workflow → one Runtime commit
    → real local push → Jira comment/Review, with owner-authorized History.
  - HTTP login → launch → monitor → publication → History over real local Git.
  - Cancellation during development preserves uncommitted files and never
    commits or publishes.
- **Hardening tests** (`backend/tests/test_phase11_hardening.py`):
  - Exhaustive authorization matrix over all 32 route functions; runtime 401
    matrix for every protected GET route.
  - Cross-user configuration/publication denial.
  - Symlink and traversal escape denial in tools.
  - Adversarial branch/repository input rejection.
  - Five-thread launch race: exactly one admitted, four `worker_busy`, one record.
  - Git token absent from persisted storage and Workspaces.
  - Git surface excludes merge/rebase/PR, uses `shell=False`, and creates
    branches create-only.
- **Scenario-9 workflow repair** in `backend/src/code_factory/workflow/service.py`
  with tests for success, no-Reviewer plans, and five-round exhaustion.
- **Origin-check hardening** in `backend/src/code_factory/api/routes/integrations.py`.
- **Documentation:** `docs/OPERATIONS_RUNBOOK.md`, `docs/KNOWN_LIMITATIONS.md`,
  updated `docs/AGENT_WORKFLOW.md`, `README.md`, and this handover.

## Exact commands and actual results

```powershell
cd backend
uv run ruff check src tests scripts
# All checks passed!

uv run ruff format --check src tests
# 160 files already formatted

uv run pytest -o addopts="" --tb=short -q tests/test_phase11_e2e_release.py
# 3 passed

uv run pytest -o addopts="" --tb=short -q tests/test_phase11_hardening.py
# 29 passed

uv run pytest -o addopts="" --tb=short -q tests/test_workflow_service.py tests/test_workflow_integration.py
# 21 passed

uv run pytest -o addopts="" --tb=short -q
# 555 passed in 48.37s

uv run --with pip-audit pip-audit
# No known vulnerabilities found

cd ../frontend
npm run lint          # clean
npm run typecheck     # clean
npm test -- --run     # 4 files / 12 tests passed
npm run build         # 31 modules; 273.59 kB JS (81.52 kB gzip); built
npm audit --audit-level=low
# found 0 vulnerabilities
```

Baseline was 506 backend tests; the suite now has 555, including the Phase 11
E2E/hardening tests and the live-pilot Planner, LLM, authorization, and Jira
transition regression tests.

## Git diff and changed files

Phases 8–11 are committed as `a3830eb3b210ae7e80ce7c7b711f0b06861e5850`
(“the whole workflow completed”). The live pilot added 14 modified files:

```text
git status --porcelain: 14 entries
git diff --stat: 14 files changed, 681 insertions(+), 22 deletions(-)
```

```text
backend/.env.example
backend/src/code_factory/core/config.py
backend/src/code_factory/integrations/atlassian/adapter.py
backend/src/code_factory/integrations/atlassian/transitions.py
backend/src/code_factory/integrations/llm/base.py
backend/src/code_factory/integrations/llm/openai_compatible.py
backend/src/code_factory/integrations/mcp/tools.py
backend/src/code_factory/planner/service.py
backend/src/code_factory/publication/jira_publisher.py
backend/tests/test_atlassian_adapter.py
backend/tests/test_config.py
backend/tests/test_llm_provider.py
backend/tests/test_planner_service.py
backend/tests/test_publication_jira.py
```

The Phase 11 E2E/hardening tests, docs, workflow repair loop, and origin checks
are part of the `a3830eb` commit.

## Configuration inventory

Phase 11 adds `CODE_FACTORY_LLM_MAX_TOKENS` (default `8192`; validated 1–65536)
and an explicit `finish_reason: length` error so truncated agent output is not
reported as invalid JSON. The live pilot used these deployment settings in
`backend/.env` (excluded from the ZIP):

```text
CODE_FACTORY_TOOL_COMMAND_ALLOWLIST=python;pytest;uv;pip
CODE_FACTORY_AGENT_RUNTIME_MAX_TOOL_ROUNDS=60
CODE_FACTORY_AGENT_TOOL_TIMEOUT_SECONDS=120
CODE_FACTORY_LLM_MAX_RETRIES=5
CODE_FACTORY_LLM_MAX_TOKENS=8192
```

The operations runbook documents the required settings, the SQL-free
filesystem/JSON storage layout, backup/restore, recovery, retention, and
incident actions.

## Security notes

- Every one of the 32 route functions is covered by the authorization matrix;
  all protected routes call `require_session`, and all mutations except
  `local_login`/`logout` call `require_csrf` and `check_origin`.
- Cross-user execution resources return `404`; ownership is never inferred from
  request input.
- Workspace tool paths reject traversal and symlink escape; the configuration
  writer has its own guard.
- Secrets are redacted, OAuth tokens are encrypted at rest, and a full storage/
  Workspace scan for the test Git token found no persistence.
- Git uses argument lists with `shell=False`; branch/repository inputs are
  validated before any Git call; no merge, rebase, PR, or force-push surface
  exists.
- Reference to `--force-with-lease` is confined to create-only branch creation
  with an empty expected value.

## Known issues, risks, and deviations

1. **Live MCP transition contract mismatch.** The Atlassian Remote MCP server
   advertises string `transitionId`/`transitionName` inputs but validates object
   `transition`/`targetStatus` fields. The bounded object-shape fallback
   (`targetStatus: {"name": ...}`) applied CALC-4's In Review transition; it is
   used only for that specific validation error.
2. **Live-pilot changes remain uncommitted.** Phases 8–11 are committed as
   `a3830eb`; the 14 live-pilot files are in the working tree because no commit
   of them was requested.
3. **Dependency audits are clean but no upgrades were applied.** The resolved
   graph remains pinned by `uv.lock` and `package-lock.json`.
4. **Scenario-9 repair semantics** reuse the five-review-round bound; a
   non-test gate failure is reported normally rather than repaired.
5. The consolidated limitations register is in `docs/KNOWN_LIMITATIONS.md`.

## Acceptance criteria

| Criterion | Result |
|---|---|
| 21 scenario matrix executed | Yes (21/21) |
| Full workflow with real local commit/push | Yes |
| Live E2E on CALC-4 | Yes: Git published, 73 tests, Reviewer approved |
| Live Jira comment and In Review transition | Yes: comment posted once; In Review applied |
| No credential exposure | Yes |
| No automatic rollback/PR/merge/rebase | Yes |
| One global Worker; no queued execution | Yes |
| Deterministic, documented recovery | Yes |
| History survives Workspace cleanup | Yes |
| No unresolved high-severity defect | Yes (scenario-9 fixed) |
| Installation/configuration/health/operations documented | Yes |
| Architecture review and user acceptance | Pending |

## Handover package

`PHASE_11_HANDOVER.zip` contains this handover, `PHASE_11_RELEASE_REPORT.md`,
`docs/`, the Phase 11 tests and changed sources, the 14 live-pilot files, the
updated READMEs/CLAUDE.md, and the prior phase reports. It excludes `.git`,
`.env`, virtual environments, `node_modules`, build output, caches, bytecode,
logs, and ZIP archives. No secret value is included.

**Stop here. Phase 11 is complete; do not start a further phase automatically.**
