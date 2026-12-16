import { act, cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { usePolling } from './usePolling'

function Harness({
  loader,
  intervalMs,
}: {
  loader: (signal: AbortSignal) => Promise<void>
  intervalMs: number
}) {
  usePolling(loader, intervalMs)
  return null
}

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('usePolling', () => {
  it('does not start an overlapping request while one is still running', async () => {
    vi.useFakeTimers()
    const resolvers: (() => void)[] = []
    const loader = vi.fn(
      (_signal: AbortSignal) =>
        new Promise<void>((resolve) => {
          resolvers.push(resolve)
        }),
    )

    render(<Harness loader={loader} intervalMs={100} />)

    expect(loader).toHaveBeenCalledTimes(1)
    await act(async () => {
      vi.advanceTimersByTime(350)
    })
    expect(loader).toHaveBeenCalledTimes(1)

    await act(async () => {
      resolvers[0]?.()
      await Promise.resolve()
    })
    await act(async () => {
      vi.advanceTimersByTime(100)
    })
    expect(loader).toHaveBeenCalledTimes(2)

    resolvers[1]?.()
  })

  it('aborts the in-flight signal on cleanup', async () => {
    let captured: AbortSignal | null = null
    const loader = vi.fn((signal: AbortSignal) => {
      captured = signal
      return Promise.resolve()
    })

    const { unmount } = render(<Harness loader={loader} intervalMs={60_000} />)
    await act(async () => {
      await Promise.resolve()
    })

    const signal = captured as AbortSignal | null
    expect(signal).not.toBeNull()
    unmount()
    expect(signal?.aborted).toBe(true)
  })
})
