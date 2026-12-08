import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import App from './App'

const health = {
  status: 'ok',
  service: 'code-factory-backend',
  environment: 'test',
  version: '0.1.0',
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('App', () => {
  it('renders backend health data', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => health,
      }),
    )

    render(<App />)

    expect(await screen.findByText('code-factory-backend')).toBeInTheDocument()
    expect(screen.getByText('ok')).toBeInTheDocument()
    expect(screen.getByText('test')).toBeInTheDocument()
  })

  it('shows an actionable error when the backend is unavailable', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 503,
        json: async () => ({}),
      }),
    )

    render(<App />)

    expect(await screen.findByText(/Backend unavailable/i)).toBeInTheDocument()
    expect(screen.getByText(/503/)).toBeInTheDocument()
  })
})
