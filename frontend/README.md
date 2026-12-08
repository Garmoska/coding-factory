# Frontend — Code Factory foundation

React 19 + TypeScript + Vite 8. The development server proxies `/api` to the
backend at `http://127.0.0.1:8000`.

```powershell
npm install
npm run dev        # http://localhost:5173
npm run lint       # oxlint
npm run typecheck  # tsc -b
npm test -- --run  # vitest
npm run build
```

The only feature in this phase is `src/features/health/HealthPanel.tsx`, which
calls `/api/health` and renders the backend status. See the repository root
`README.md` for full setup and phase context.
