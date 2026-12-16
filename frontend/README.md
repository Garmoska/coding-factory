# Frontend — Code Factory UI

React 19 + TypeScript + Vite 8. The development server proxies `/api` to the
backend at `http://127.0.0.1:8000` internally. Open the UI at
`http://localhost:5173` (use `localhost`, not `127.0.0.1`, so the session cookie
matches the OAuth callback host `http://localhost:8000`; requests to
`127.0.0.1:5173` are redirected to `localhost:5173`).

```powershell
npm install
npm run dev        # http://localhost:5173
npm run lint       # oxlint
npm run typecheck  # tsc -b
npm test -- --run  # vitest
npm run build
```

## Phase 10 UI

The app provides the complete MVP workflow over the Phase 1–9 backend:

- Local sign-in/logout and session status (open-source default; not SSO).
- Readiness and LLM status; launches disabled cleanly when unavailable.
- Jira issue load, GitHub repository search/entry, and launch.
- Worker idle/busy state with the current issue and phase; busy launches are
  rejected, never queued.
- Execution monitor with separate Execution state, internal phase, and INIT
  status; planned and completed agent stages; stage summaries, reports, and
  structured results; diagnostics and History events.
- Separate Git and Jira publication panels with attempt numbers, outcomes,
  delays, and the safe Jira-only retry.
- Configuration request forms. Secret inputs are empty password fields and are
  never pre-filled or displayed.
- Execution History grouped by Jira ticket with numbered attempts.
- Settings for identity mode, Atlassian/GitHub connection, LLM readiness, and
  backend health.

Polling defaults to approximately two seconds. `usePolling` prevents overlapping
requests, aborts on unmount/refresh, and ignores stale results. No token, secret,
or private model reasoning is displayed.

See `../docs/UI_AND_HISTORY.md` for page/component behavior, accessibility, data
sources, and test coverage.
