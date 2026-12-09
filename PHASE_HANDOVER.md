# Phase 11 Handover — End-to-End Validation, Hardening, and MVP Release

**Phase:** 11 — End-to-End Validation, Hardening, and MVP Release
**Date:** 2026-12-09
**Branch:** `create-initial-code`
**HEAD:** `063ab18e5e947e3552de9757862ac8466086deb5` (Phase 7 implementation)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` and
`ai-specs/PHASE_11_E2E_HARDENING_RELEASE.md`

## Status

Phase 11 is complete and locally verified. The MVP workflow was exercised
end-to-end against a real local Git bare remote, the 21 required scenarios were
validated, the security/recovery invariants were audited, and release/operations
documentation was produced. Dependency audits found no known vulnerabilities.

Two production changes were made:

1. **Scenario 9 defect fixed.** A mandatory test failure reported by a completed
   Tester or E2E Tester now returns to the Developer through the same bounded
   Review-Fix cycle. Previously the Execution failed immediately with
   `quality_gate_failed`.
2. **Origin-check hardening.** Atlassian/GitHub connect, disconnect, and Jira
   comment mutation routes now enforce the same `check_origin` used by every
   execution/configuration/publication mutation, in addition to CSRF.

No live Jira, GitHub, or remote push was performed. Validation used
deterministic LLM/Jira doubles and a real local Git remote. No production
system was contacted. The user chose the default of no baseline commit, so HEAD
remains `063ab18` and the working tree contains Phases 8–11.

Detailed evidence, the full 21-scenario matrix, the security review, and the
release checklist are in `PHASE_11_RELEASE_REPORT.md`. Operational procedures
are in `docs/OPERATIONS_RUNBOOK.md`; accepted limitations are in
`docs/KNOWN_LIMITATIONS.md`.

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
# 541 passed in 51.74s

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

Baseline was 506 backend tests; Phase 11 adds 35 (3 E2E, 29 hardening, and
3 workflow-scenario tests net of the replaced gate test).

## Git diff and changed files

Against `063ab18`, the working tree includes Phases 8–11:

```text
git status --porcelain: 79 entries
git diff --stat (tracked): 41 files changed, 5,007 insertions(+), 539 deletions(-)
```

Phase 11 production changes:

```text
backend/src/code_factory/workflow/service.py
backend/src/code_factory/api/routes/integrations.py
```

Phase 11 test changes/additions:

```text
backend/tests/test_workflow_service.py
backend/tests/fakes.py
backend/tests/test_phase11_e2e_release.py
backend/tests/test_phase11_hardening.py
```

Phase 11 documentation:

```text
docs/OPERATIONS_RUNBOOK.md
docs/KNOWN_LIMITATIONS.md
docs/AGENT_WORKFLOW.md
PHASE_11_RELEASE_REPORT.md
PHASE_HANDOVER.md
README.md
CLAUDE.md
```

## Configuration inventory

No new environment variables. Phase 11 uses the existing Phase 1–10 settings.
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

1. **No live external verification.** Live Jira, GitHub OAuth, and remote push
   remain unverified; the release relies on protocol tests and deterministic
   doubles. The Phase 4 live DeepSeek probe remains the only live external
   evidence.
2. **Phases 8–11 remain uncommitted.** No commit/push was requested.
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
`docs/`, the Phase 11 tests and changed sources, the updated READMEs/CLAUDE.md,
and the prior phase reports. It excludes `.git`, `.env`, virtual environments,
`node_modules`, build output, caches, bytecode, logs, and ZIP archives. No secret
value is included.

**Stop here. Phase 11 is complete; do not start a further phase automatically.**
