# UI, History, and Operational Visibility — Phase 10

**Authority:** `ai-specs/CODE_FACTORY_MASTER_ARCHITECTURE.md` §7, §13, §18–§20
and `ai-specs/PHASE_10_UI_HISTORY.md`

The Phase 10 UI is a React + TypeScript + Vite single-page application over the
already implemented Phase 1–9 backend contracts. It adds no backend feature
endpoint: ownership, authorization, CSRF, origin checks, Worker semantics,
publication separation, and secret handling remain server-enforced.

## Running locally

```powershell
cd backend
uv run uvicorn --factory code_factory.main:create_app --reload --reload-dir src --port 8000

cd frontend
npm install
npm run dev        # http://localhost:5173, proxies /api to 127.0.0.1:8000
```

`--reload-dir src` is required: without it the reloader also watches
`backend/var/workspaces`, and workspace `.py` files trigger a server shutdown
that freezes monitor polling until the Execution concludes.

The Vite dev server proxies `/api` to the backend at `http://127.0.0.1:8000`
internally. The session cookie and CSRF token therefore travel through the same
browser origin as the app.

Use `http://localhost:5173` in the browser (not `127.0.0.1:5173`; the dev server
redirects `127.0.0.1` to `localhost`). The default OAuth redirect URIs are
`http://localhost:8000/api/integrations/{atlassian,github}/callback`. Cookies
ignore ports, so the session cookie set on `localhost:5173` is sent to the
callback on `localhost:8000`. `localhost` and `127.0.0.1` are different hosts
for cookies; using one host consistently is required.

## Pages and data sources

### Session gate

- `GET /api/auth/session` restores an existing server-side session.
- `POST /api/auth/local-login` signs in the configured local user (open-source
  default; not SSO) and returns the CSRF token.
- `POST /api/auth/logout` signs out. The header and Settings tab both expose it.
- `GET /api/readiness` reports `identity.mode` and `identity.status`. Local
  identity is labelled as local user, never as SSO. When local auth is disabled,
  the sign-in form explains that OIDC/SSO is not configured.

### Readiness banner

- `GET /api/readiness` supplies `execution_launch.status` and
  `integrations.llm.status/reason/checked_at`.
- When new launches are disabled, the banner explains why. History and Settings
  remain fully usable, and the launch button is disabled.
- `GET /api/integrations/llm/readiness` supplies the Settings view, including
  the persisted capability checks. No key or credential is returned.

### Execute tab

**Worker card**

- `GET /api/worker` shows `idle`, `busy`, or `unavailable`.
- A busy Worker owned by the caller shows the current Jira issue and internal
  phase. Another user's busy Worker is reported without exposing their issue.
- A busy Worker disables the launch form. There is no queue, no queued record,
  and no optimistic `Queued` state.

**Launch form (guided steps)**

The Execute tab presents the launch as an ordered flow. Every step stays visible;
the first incomplete step is highlighted and completed steps show a check.

1. **Connect integrations** — a compact rail with Jira, GitHub, and LLM tiles.
   Jira/GitHub show the per-user `GET /api/integrations/{provider}/status` and
   expose Connect/Reconnect, starting the same OAuth popup used by Settings.
   LLM is backend-configured and exposes Recheck, which calls
   `POST /api/integrations/llm/readiness/refresh`; it has no OAuth connection.
2. **Select a repository** — GitHub owner/name, pasted repository URL, or a
   result from `GET /api/integrations/github/repositories?query=...`.
3. **Select a Jira ticket** — Jira project and issue key (validated client-side
   against the same uppercase key shape and again by the backend). Suggested
   projects/issues come from the caller's History. Optional issue load:
   `GET /api/integrations/atlassian/issues/{key}` previews the ticket fields.
   The launch task text is read from Jira by the backend; the UI does not
   supply requirements.
4. **Launch** — a summary of the selected repository and ticket plus the
   optional source-branch override; normally the backend derives or reuses the
   task branch.

The selected repository, Jira project, issue key, and source-branch override are
cached per user in `localStorage` under
`code-factory:launch:v1:<userKey>`. The draft is a browser-local convenience
only: no credential is stored, nothing is sent to the backend, and cookies are
not used because the value exceeds cookie limits and does not belong on every
request. A malformed or older cached draft is ignored.

`POST /api/executions` includes the CSRF token. A `worker_busy`,
`duplicate_execution`, `github_not_connected`, `llm_unavailable`, or
validation error is rendered as an actionable message.

**Execution monitor**

The monitor loads these owner-authorized endpoints:

| Endpoint | UI use |
|---|---|
| `GET /api/executions/{id}` | Execution state, phase, branches, base SHA, diagnostics |
| `GET /api/executions/{id}/history` | Event timeline and reports metadata |
| `GET /api/executions/{id}/init` | Separate INIT status/result |
| `GET /api/executions/{id}/plan` | Planned agent sequence, gates, plan attempts |
| `GET /api/executions/{id}/workflow` | Live workflow status and completed/active stage summaries, reports, structured results, verdicts, blocking findings |
| `GET /api/executions/{id}/configuration` | Pending/resolved configuration requests |
| `GET /api/executions/{id}/publication` | Separate Git and Jira publication records and attempts |
| `POST /api/executions/{id}/cancel` | Valid only while the Execution is `Running` |
| `POST /api/executions/{id}/publication/jira/retry` | Safe Jira-only retry |

Display rules:

- **Execution state** (`Running`, `Completed`, `Failed`, `Cancelled`,
  `Interrupted`) and **internal phase** are separate badges. INIT has a third,
  separate status.
- Git and Jira publication are separate panels. A failed Jira update never
  implies a failed Push, and the UI never rolls back or hides a published commit.
- Publication attempts show attempt number, outcome, error code, timestamps, and
  the computed delay between attempts.
- The Jira retry button appears only when Git publication is `published`, Jira
  publication is `failed`/`partial`, and the Execution is not `Running`. The
  server enforces the same rule.
- Cancellation is offered only while the Execution is `Running`.
- Agent stage views show `summary`, the final Markdown report, and the structured
  result. They do not contain private model reasoning or conversation history.
  While the workflow is running, the monitor polls the persisted workflow record
  and shows completed stages plus the currently running agent.
- Diagnostics show safe errors, diagnostic lines, and History events. Secret
  values, tokens, and stack traces are never rendered.

### History tab

- `GET /api/executions` returns the caller's executions. The UI groups them by
  `jira_issue_key` and numbers attempts in creation order (`Attempt 1` first,
  newest shown first).
- Each attempt surfaces its Execution status, phase, repository, timestamps,
  base/commit SHA, and Git/Jira publication states. Selecting an attempt opens
  the full monitor detail.
- History is independent of Workspace retention: deleting an old Workspace does
  not remove Execution records or History events.

### Settings tab

- Session details and logout.
- Identity mode/status with an explicit "local is not SSO" statement.
- Atlassian and GitHub status/connect/disconnect. Connections open the provider
  authorization popup and poll the status endpoint until connected or timeout.
  No token or secret is displayed.
- LLM readiness status, reason, model, timestamp, and capability checks.
- Backend health (`GET /api/health`).

## Polling and stale-response handling

- Default poll interval is approximately two seconds (`usePolling`); tests can
  inject a longer interval.
- The loader is invoked immediately, then on an interval.
- An in-flight guard prevents overlapping invocations.
- An `AbortController` is aborted on unmount or when the refresh key changes
  (selection changes, explicit refresh, or a user action). Results are applied
  only after checking the signal.
- A `refreshKey` change restarts the loop immediately after an action such as
  launch, cancel, configuration submit, connect/disconnect, or Jira retry.
- A `401` on any monitored request clears the session and returns the user to
  the sign-in screen.

## Configuration and secret fields

- Configuration request responses are metadata-only: parameter names, types,
  `secret`, `required`, `has_value`, target/template file, status, and safe
  errors.
- Secret fields render as empty `type=password` inputs with
  `autocomplete=new-password`. Existing values are never pre-filled or shown.
- Submitted values are held only in component memory, sent once to the backend,
  and cleared from the form after a successful submission. They are never
  rendered in reports, diagnostics, History, or the DOM after submission.
- Required values are validated client-side and again by the backend.

## Accessibility

- Tabs use `role=tablist`/`tab`/`tabpanel`, `aria-selected`, `aria-controls`,
  roving `tabIndex`, and Left/Right arrow navigation.
- Every input has an associated `<label>`; fieldsets and legends group the
  launch form.
- Success/notice regions use `aria-live`; errors use `role=alert`.
- Workflow progress uses `role=progressbar` with `aria-valuemin/max/now`.
- Status is conveyed by text and color, not color alone.
- Visible `focus-visible` outlines are defined for buttons, inputs, selects,
  summaries, and links.
- Layout is responsive: single-column below 960px, stacked key/value rows below
  560px, and horizontal scrolling is confined to code/JSON blocks.

## Error states

- Backend unreachable: actionable "Cannot reach the Code Factory backend" error.
- Session expired: sign-in screen is restored.
- LLM/readiness unavailable: launches disabled, History/Settings usable.
- Busy Worker: current issue/phase is shown when it belongs to the caller; no
  queueing.
- Missing workflow/plan/INIT resource: treated as "not available yet" rather
  than an error.
- Action failures display the server's safe message and error code, never a
  stack trace or request payload.

## Tests

Frontend (Vitest + Testing Library):

```powershell
cd frontend
npm run lint
npm run typecheck
npm test -- --run
npm run build
```

Covered behavior:

- Signed-out local sign-in/session restoration.
- LLM-unavailable launch disable while History/Settings remain usable.
- Busy Worker issue/phase display and no queue.
- Launch payload plus CSRF header, then monitor display.
- Execution state vs phase vs INIT; separate Git/Jira publication; cancellation
  only while `Running`; cancellation removal afterward.
- History grouped by ticket with numbered multiple attempts and detail opening.
- Secret configuration fields are empty password inputs, never display prior
  values, and submit once.
- Publication attempt numbering/delays and Jira retry eligibility.
- Polling does not overlap and aborts on cleanup.

Backend contract tests (`backend/tests/test_phase10_ui_contracts.py`) pin the
UI-facing response shapes, owner authorization for every monitor endpoint, busy
Worker details with no queued record, cancellation state, unavailable-LLM launch
rejection while History remains readable, History after Workspace deletion, and
metadata-only secret configuration fields.

## Known limitations

- During `agent_workflow`, the workflow record is persisted only when the
  workflow finishes. The UI shows the current phase and the planned agent
  sequence, then completed stage reports once the workflow record exists. Live
  per-stage progress would require a new backend contract.
- History grouping is computed client-side from `GET /api/executions`.
- OIDC/SSO is not implemented; the UI reports it as not configured and never
  presents local identity as SSO.
- No frontend routing dependency was added; tabs are local state.
- Live Atlassian/GitHub/LLM calls are not made by tests. Integration statuses
  come from the existing adapters and fakes.

## Source files

```text
frontend/src/api/client.ts
frontend/src/format.ts
frontend/src/hooks/usePolling.ts
frontend/src/components/{StatusBadge,Notice}.tsx
frontend/src/features/session/LoginPanel.tsx
frontend/src/features/readiness/ReadinessBanner.tsx
frontend/src/features/launch/LaunchPanel.tsx
frontend/src/features/history/HistoryPanel.tsx
frontend/src/features/monitor/{ExecutionDetail,WorkflowPanel,PublicationPanel,ConfigurationPanel,types}.ts(x)
frontend/src/features/settings/SettingsPanel.tsx
frontend/src/App.tsx
frontend/src/App.css
frontend/src/index.css
frontend/src/test/stubFetch.ts
backend/tests/test_phase10_ui_contracts.py
```
