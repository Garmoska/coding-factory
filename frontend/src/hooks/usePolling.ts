import { useEffect, useRef } from 'react'

export interface PollingOptions {
  enabled?: boolean
  /** Restart the loop immediately when this value changes. */
  refreshKey?: string | number
}

/**
 * Run an async loader immediately and then on a fixed interval.
 *
 * - At most one loader invocation is in flight at a time.
 * - The loader receives an AbortSignal; callers should check `signal.aborted`
 *   before applying results so a stale response cannot overwrite newer state.
 * - Changing `refreshKey` (for example after a user action) aborts the old run
 *   and starts a fresh one immediately.
 */
export function usePolling(
  loader: (signal: AbortSignal) => Promise<void>,
  intervalMs: number,
  options: PollingOptions = {},
): void {
  const loaderRef = useRef(loader)

  const { enabled = true, refreshKey = 0 } = options

  useEffect(() => {
    loaderRef.current = loader
  }, [loader])

  useEffect(() => {
    if (!enabled) {
      return
    }
    const controller = new AbortController()
    let inFlight = false
    let stopped = false

    const tick = async () => {
      if (inFlight || stopped || controller.signal.aborted) {
        return
      }
      inFlight = true
      try {
        await loaderRef.current(controller.signal)
      } catch {
        // The loader is responsible for presenting its own errors. Abort and
        // transient failures must not break the polling loop.
      } finally {
        inFlight = false
      }
    }

    void tick()
    const intervalId = window.setInterval(() => {
      void tick()
    }, intervalMs)

    return () => {
      stopped = true
      controller.abort()
      window.clearInterval(intervalId)
    }
  }, [enabled, intervalMs, refreshKey])
}
