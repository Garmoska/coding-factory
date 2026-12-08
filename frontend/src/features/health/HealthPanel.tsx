import { useEffect, useState } from 'react'

import { fetchHealth, type HealthResponse } from '../../api/client'

type LoadState =
  | { status: 'loading' }
  | { status: 'ready'; health: HealthResponse }
  | { status: 'error'; message: string }

export function HealthPanel() {
  const [state, setState] = useState<LoadState>({ status: 'loading' })

  useEffect(() => {
    const controller = new AbortController()

    fetchHealth(controller.signal)
      .then((health) => setState({ status: 'ready', health }))
      .catch((error: unknown) => {
        if (controller.signal.aborted) {
          return
        }
        const message = error instanceof Error ? error.message : 'Unknown error'
        setState({ status: 'error', message })
      })

    return () => controller.abort()
  }, [])

  return (
    <section className="health-panel" aria-live="polite">
      <h2>Backend health</h2>

      {state.status === 'loading' && <p>Checking backend&hellip;</p>}

      {state.status === 'error' && (
        <p className="health-error">Backend unavailable: {state.message}</p>
      )}

      {state.status === 'ready' && (
        <dl>
          <div>
            <dt>Status</dt>
            <dd className="health-ok">{state.health.status}</dd>
          </div>
          <div>
            <dt>Service</dt>
            <dd>{state.health.service}</dd>
          </div>
          <div>
            <dt>Environment</dt>
            <dd>{state.health.environment}</dd>
          </div>
          <div>
            <dt>Version</dt>
            <dd>{state.health.version}</dd>
          </div>
        </dl>
      )}
    </section>
  )
}
