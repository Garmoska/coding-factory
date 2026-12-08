import './App.css'
import { HealthPanel } from './features/health/HealthPanel'

function App() {
  return (
    <main className="app-shell">
      <header>
        <p className="eyebrow">Code Factory</p>
        <h1>Application foundation</h1>
        <p className="lede">
          The backend API is running and reachable through <code>/api/health</code>.
          Integrations and execution features are not implemented yet.
        </p>
      </header>

      <HealthPanel />

      <footer>
        <span>Phase 1 &middot; foundation only</span>
      </footer>
    </main>
  )
}

export default App
