# Phase 10 Implementation Report — UI, History, and Operational Visibility

**Phase:** 10 — User Interface, History, and Operational Visibility
**Date:** 2026-12-08
**Branch:** `create-initial-code`
**HEAD:** `063ab18e5e947e3552de9757862ac8466086deb5` (Phase 7 implementation)
**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` §7, §13, §18–§20
and `ai-specs/PHASE_10_UI_HISTORY.md`

## Status

Phase 10 is complete and locally verified. The React + TypeScript + Vite
frontend now covers the complete MVP flow over the already implemented Phase 1–9
backend contracts: local sign-in/logout, readiness and LLM state, Jira issue and
GitHub repository selection, launch with busy-Worker rejection, Execution
monitoring (separate Execution state, internal phase, and INIT; planned and
completed agent stages; reports, structured results, diagnostics, and History),
separate Git/Jira publication panels with attempts and safe Jira retry,
configuration forms that never display previously entered secrets, ticket-grouped
Execution History with numbered attempts, and Settings for identity,
integrations, LLM readiness, and backend health.

No backend feature endpoint was added. The backend remains the authority for
authentication, ownership, CSRF, origin checks, Worker busy rejection,
cancellation transitions, publication separation, secret writes, and Jira retry
eligibility.

The backend suite passes **506 tests** (500 prior + 6 new Phase 10 contract
tests). The frontend has **12 tests** across 4 files. No live LLM, Jira, GitHub,
or remote Git call was made. No Git commit or push was created for this phase
because none was requested.

## Delivered frontend

### Architecture

```text
src/api/client.ts                  typed API client, CSRF, error envelope, optional reads
src/format.ts                      status/phase/tone, dates, SHA, delays, history grouping
src/hooks/usePolling.ts            ~2 s polling, in-flight guard, abort, refresh key
src/components/StatusBadge.tsx     accessible text+colour status labels
src/components/Notice.tsx          info/success/warning/error notices
src/features/session/LoginPanel.tsx
src/features/readiness/ReadinessBanner.tsx
src/features/launch/LaunchPanel.tsx
src/features/history/HistoryPanel.tsx
src/features/monitor/ExecutionDetail.tsx
src/features/monitor/WorkflowPanel.tsx
src/features/monitor/PublicationPanel.tsx
src/features/monitor/ConfigurationPanel.tsx
src/features/monitor/types.ts
src/features/settings/SettingsPanel.tsx
src/App.tsx
src/App.css
src/index.css
src/test/stubFetch.ts
```

The obsolete `src/features/health/HealthPanel.tsx` (Phase 1 foundation panel) was
removed; backend health is now shown in Settings.

### Behavior delivered

- **Session:** `GET /api/auth/session` restores the server-side session;
  `POST /api/auth/local-login` signs in the configured local user and stores the
  CSRF token; `POST /api/auth/logout` signs out. Local identity is explicitly
  labelled as local user, never SSO. When local auth is disabled, the UI reports
  that OIDC/SSO is not configured.
- **Readiness:** `GET /api/readiness` drives a banner. A disabled
  `execution_launch` disables the launch form and explains the LLM reason while
  History and Settings remain usable. Settings shows
  `GET /api/integrations/llm/readiness` checks, model, timestamp, and reason.
- **Worker:** `GET /api/worker` shows idle, busy-mine (issue/phase/start), busy
  other (no private details), or unavailable. A busy Worker disables launch; no
  queue or queued record is created.
- **Launch:** Jira key validation, optional issue load
  (`GET /api/integrations/atlassian/issues/{key}`), GitHub repository search
  (`GET /api/integrations/github/repositories?query=`), manual owner/name, and
  optional source branch. `POST /api/executions` carries the CSRF token. Busy,
  duplicate, unconnected-GitHub, LLM-unavailable, invalid-input, and network
  errors are rendered as safe, actionable messages.
- **Monitor:** Owner-authorized reads of execution, History, INIT, plan,
  workflow, configuration, and publication. Execution state, phase, and INIT are
  separate badges. Git and Jira publication are separate panels. Publication
  attempts show number, outcome, error code, timestamps, and computed delay.
  Jira retry is offered only when Git is `published`, Jira is `failed`/`partial`,
  and the Execution is not `Running`. Cancellation is offered only while
  `Running`.
- **Agent stages:** Planned agents from the plan; completed stages from the
  workflow record with `summary`, final `report_markdown`, structured result,
  test result, review verdict/round, errors, and blocking findings. No private
  reasoning or conversation history is displayed.
- **History:** Client-side grouping by `jira_issue_key`; attempts numbered in
  creation order and newest displayed first. Each attempt shows Execution state,
  phase, repository, timestamps, base/commit SHA, and publication states.
  Selecting an attempt opens the full monitor. History is sourced from Execution
  records and immutable History events, so it survives Workspace cleanup.
- **Configuration:** Metadata-only request display. Secret parameters render as
  empty `type=password` inputs with `autocomplete=new-password`; existing values
  are never pre-filled or shown. Required values are validated locally and by
  the backend. Values are cleared from the form after successful submission and
  never rendered in reports, History, or diagnostics.
- **Settings:** Session, identity mode/status, Atlassian/GitHub status and
  connect/disconnect (provider popup + bounded status polling), LLM readiness
  with checks, and backend health. No token or secret is displayed.
- **Polling:** `usePolling` invokes immediately and every ~2 seconds, guards
  against overlapping invocations, aborts on unmount or refresh-key change, and
  ignores aborted/stale results. A 401 clears the session.
- **Accessibility:** `role=tablist/tab/tabpanel` with arrow-key navigation,
  labelled inputs, fieldsets/legends, `aria-live` notices, `role=alert` errors,
  `role=progressbar`, text+colour status, visible focus outlines, responsive
  single-column layout, and horizontal scrolling only inside code/JSON blocks.

## Backend test addition

`backend/tests/test_phase10_ui_contracts.py` adds six UI-facing contract tests:

1. Monitor response shapes and cancellation/idempotent-cancel state.
2. Busy Worker details include current issue/phase and no queued record.
3. Every monitor endpoint is owner-authorized (cross-user reads return 404).
4. Unavailable LLM disables launches while History remains readable.
5. History and detail remain readable after Workspace deletion.
6. Configuration secret fields are metadata-only (`secret`, `input_type=password`,
   `has_value`) and never contain a value.

No backend production source was changed.

## Exact commands and actual results

Backend:

```powershell
cd backend
uv run ruff check src tests scripts
# All checks passed!

uv run ruff format --check src tests
# 158 files already formatted

uv run pytest -o addopts="" --tb=short -q tests/test_phase10_ui_contracts.py
# 6 passed in 2.92s

uv run pytest -o addopts="" --tb=short -q
# 506 passed in 39.68s
```

Frontend:

```powershell
cd frontend
npm run lint
# oxlint: no output (clean)

npm run typecheck
# tsc -b: no output (clean)

npm test -- --run
# Test Files  4 passed (4)
# Tests       12 passed (12)
# Duration    1.79s

npm run build
# tsc -b && vite build
# 31 modules transformed
# dist/index.html                   0.46 kB
# dist/assets/index-*.css          10.00 kB │ gzip: 2.61 kB
# dist/assets/index-*.js          273.59 kB │ gzip: 81.52 kB
# ✓ built in 89ms
```

## Frontend test coverage

- `src/App.test.tsx`
  - local sign-in/session restoration;
  - LLM-unavailable launch disable with usable History/Settings;
  - busy Worker issue/phase and disabled launch;
  - launch payload + CSRF header + monitor opening;
  - separate Execution/phase/INIT and Git/Jira states, attempt delays,
    cancellation only while `Running`, and cancellation removal;
  - History grouping by ticket with numbered multiple attempts and detail open.
- `src/features/monitor/ConfigurationPanel.test.tsx`
  - secret field is an empty password input, existing value not displayed,
    submission passes values once and clears them;
  - missing required value blocks submission locally.
- `src/features/monitor/PublicationPanel.test.tsx`
  - separate Git/Jira status and attempts/delays;
  - retry offered only after successful Git publication.
- `src/hooks/usePolling.test.tsx`
  - no overlapping requests while one is in flight;
  - cleanup aborts the signal.

## Files added (Phase 10)

```text
frontend/src/api/client.ts (rewritten)
frontend/src/format.ts
frontend/src/hooks/usePolling.ts
frontend/src/components/StatusBadge.tsx
frontend/src/components/Notice.tsx
frontend/src/features/session/LoginPanel.tsx
frontend/src/features/readiness/ReadinessBanner.tsx
frontend/src/features/launch/LaunchPanel.tsx
frontend/src/features/history/HistoryPanel.tsx
frontend/src/features/monitor/ExecutionDetail.tsx
frontend/src/features/monitor/WorkflowPanel.tsx
frontend/src/features/monitor/PublicationPanel.tsx
frontend/src/features/monitor/ConfigurationPanel.tsx
frontend/src/features/monitor/types.ts
frontend/src/features/settings/SettingsPanel.tsx
frontend/src/App.tsx (rewritten)
frontend/src/App.css (rewritten)
frontend/src/index.css (rewritten)
frontend/src/test/stubFetch.ts
frontend/src/App.test.tsx (rewritten)
frontend/src/features/monitor/ConfigurationPanel.test.tsx
frontend/src/features/monitor/PublicationPanel.test.tsx
frontend/src/hooks/usePolling.test.tsx
backend/tests/test_phase10_ui_contracts.py
docs/UI_AND_HISTORY.md
PHASE_10_IMPLEMENTATION_REPORT.md
```

Removed: `frontend/src/features/health/HealthPanel.tsx`.

## Decisions, deviations, and known issues

1. **No backend feature changes.** Phase 10 is UI over existing contracts, as
   the phase instruction requires. The only backend change is the contract test
   file.
2. **History grouping is client-side.** `GET /api/executions` returns a flat
   owner-scoped list; the UI groups by `jira_issue_key` and numbers attempts.
3. **Live per-stage progress is limited by the existing contract.** The
   workflow record is persisted when the workflow finishes. During
   `agent_workflow` the UI shows the current phase and planned agent sequence;
   completed stage reports appear once the workflow record exists. Live
   stage-by-stage progress would require a new backend contract and separate
   approval.
4. **Retry delay display.** Publication attempts persist timestamps and outcomes;
   the UI computes the delay between attempts. The plan's fixed 2/4/8/16-second
   retry policy is not persisted per attempt; the UI shows plan attempts and
   status.
5. **Local identity only.** OIDC/SSO remains unimplemented. The UI reports SSO as
   not configured and never presents local identity as SSO.
6. **No frontend routing dependency.** Tabs are local state, avoiding a new
   dependency.
7. **No live external verification.** Tests use the existing fakes and local
   storage. Live Atlassian/GitHub/LLM behavior remains outstanding from earlier
   phases.
8. **Screenshots were not produced.** The environment has no browser automation
   dependency; the UI is verified by component/contract tests and a production
   build.
9. **Uncommitted prior phases.** Phase 8 and Phase 9 remain uncommitted, so the
   working tree contains Phases 8–10. HEAD is still `063ab18`.

## Security notes

- Every protected read and mutation remains owner-authorized on the server.
- CSRF is sent on all non-GET requests; origin checks remain server-enforced.
- Hidden or disabled controls are not treated as security; the server revalidates
  every launch, cancellation, configuration submission, and Jira retry.
- Secret values are never pre-filled, displayed, or stored in UI output. Secret
  inputs are password fields and are cleared after submission.
- Error messages render the server's safe message/code only; stack traces and
  request payloads are not shown.
- No token, refresh token, client secret, or API key is displayed by the UI.
- Tests assert the absence of canary secrets and the absence of a `value` key in
  configuration metadata.

## Acceptance criteria mapping

| Criterion | Result |
|---|---|
| Select issue/repo and launch | Yes |
| Busy Worker launches rejected; issue/phase shown; no queue | Yes |
| Execution state separate from internal phase | Yes (separate badges) |
| INIT status separate | Yes (badge + INIT panel) |
| Completed agent stages + concise results, no private reasoning | Yes (workflow stages/reports/structured results) |
| Current stage and meaningful progress | Phase + planned/completed stages; live per-stage limited by contract |
| Retry attempt number and delay/status | Yes (publication attempts, computed delays, plan attempts) |
| Git and Jira publication separate | Yes (separate panels, retry only Jira) |
| Cancellation only while valid | Yes (UI + server) |
| Configuration prompts without exposing prior secrets | Yes (empty password fields, metadata-only) |
| History grouped by Jira ticket, multiple attempts | Yes (client grouping, numbered attempts) |
| View reports, structured results, diagnostics, SHAs, outcome | Yes |
| Unavailable LLM: launches disabled, history/settings usable | Yes |
| ~2 s polling, no overlap, stale handling | Yes |
| Server-side ownership/authorization | Yes (existing endpoints; contract tests) |
| Accessible/responsive/error states | Yes |

## Stop

Phase 10 is complete. Phase 11 must not begin until this report and the handover
are reviewed and approved.
