import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type {
  HealthResponse,
  LlmReadinessResponse,
  ReadinessResponse,
  SessionResponse,
} from '../../api/client'
import { SettingsPanel } from './SettingsPanel'
import type { RefreshTarget } from './SettingsPanel'

const SESSION: SessionResponse = {
  authenticated: true,
  user: { user_key: 'local-user', display_name: null, provider: 'local' },
  expires_at: '2026-12-09T00:00:00+00:00',
  csrf_token: 'csrf-token',
}

const HEALTH: HealthResponse = {
  status: 'ok',
  service: 'code-factory-backend',
  environment: 'test',
  version: '0.1.0',
}

const READINESS: ReadinessResponse = {
  status: 'ready',
  checks: { storage: { status: 'ok' } },
  identity: { mode: 'local', status: 'ok' },
  integrations: {
    atlassian: { status: 'configured' },
    github: { status: 'configured' },
    llm: { status: 'ok', reason: null, checked_at: '2026-01-01T00:00:00+00:00' },
  },
  execution_launch: { status: 'enabled', reason: null },
}

const LLM_OK: LlmReadinessResponse = {
  status: 'ok',
  available: true,
  reason: null,
  checks: {},
  model: 'deepseek-chat',
  checked_at: '2026-01-01T00:00:00+00:00',
}

const LLM_DOWN: LlmReadinessResponse = {
  ...LLM_OK,
  status: 'unavailable',
  available: false,
  reason: 'Endpoint unreachable.',
}

function rowFor(name: string): HTMLElement {
  const heading = screen.getByRole('heading', { name })
  const row = heading.closest('.integration-row')
  if (!row) {
    throw new Error(`No integration row for ${name}`)
  }
  return row as HTMLElement
}

function cardFor(name: RegExp): HTMLElement {
  const heading = screen.getByRole('heading', { name })
  const card = heading.closest('section')
  if (!card) {
    throw new Error(`No card for ${name}`)
  }
  return card as HTMLElement
}

function renderPanel(
  options: {
    atlassianStatus?: string
    githubStatus?: string
    llm?: LlmReadinessResponse
    refreshingTarget?: RefreshTarget | null
    refreshErrors?: Record<RefreshTarget, string | null>
  } = {},
) {
  const onRefreshTarget = vi.fn()
  const onConnect = vi.fn()
  const onDisconnect = vi.fn()
  render(
    <SettingsPanel
      session={SESSION}
      readiness={READINESS}
      health={HEALTH}
      llm={options.llm ?? LLM_OK}
      atlassianStatus={options.atlassianStatus ?? 'connected'}
      githubStatus={options.githubStatus ?? 'connected'}
      statusError={null}
      refreshErrors={options.refreshErrors ?? { atlassian: null, github: null, llm: null }}
      refreshingTarget={options.refreshingTarget ?? null}
      connectingProvider={null}
      onRefreshTarget={onRefreshTarget}
      onConnect={onConnect}
      onDisconnect={onDisconnect}
      onRefresh={vi.fn()}
      onLogout={vi.fn()}
    />,
  )
  return { onRefreshTarget, onConnect, onDisconnect }
}

afterEach(() => {
  cleanup()
})

describe('SettingsPanel integration refresh', () => {
  it('renders a Refresh control for each integration', () => {
    renderPanel()
    expect(within(rowFor('Atlassian')).getByRole('button', { name: 'Refresh' })).toBeEnabled()
    expect(within(rowFor('GitHub')).getByRole('button', { name: 'Refresh' })).toBeEnabled()
    expect(within(cardFor(/LLM readiness/i)).getByRole('button', { name: 'Refresh' })).toBeEnabled()
    expect(screen.getAllByRole('button', { name: 'Refresh' })).toHaveLength(3)
  })

  it('refreshes each integration independently', async () => {
    const user = userEvent.setup()
    const { onRefreshTarget } = renderPanel()

    await user.click(within(rowFor('Atlassian')).getByRole('button', { name: 'Refresh' }))
    await user.click(within(rowFor('GitHub')).getByRole('button', { name: 'Refresh' }))
    await user.click(within(cardFor(/LLM readiness/i)).getByRole('button', { name: 'Refresh' }))

    expect(onRefreshTarget.mock.calls).toEqual([['atlassian'], ['github'], ['llm']])
  })

  it('shows Refreshing and disables the target while its refresh is in flight', () => {
    renderPanel({ refreshingTarget: 'atlassian' })
    const button = within(rowFor('Atlassian')).getByRole('button', { name: 'Refreshing…' })
    expect(button).toBeDisabled()
  })

  it('offers Reconnect for a failed provider and Connect otherwise', async () => {
    const user = userEvent.setup()
    const { onConnect } = renderPanel({
      atlassianStatus: 'reauth_required',
      githubStatus: 'not_connected',
    })

    await user.click(screen.getByRole('button', { name: 'Reconnect Atlassian' }))
    expect(onConnect).toHaveBeenCalledWith('atlassian')

    expect(within(rowFor('GitHub')).getByRole('button', { name: 'Connect GitHub' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Reconnect GitHub' })).not.toBeInTheDocument()
  })

  it('shows a provider refresh error without hiding the status', () => {
    renderPanel({ refreshErrors: { atlassian: 'Status check failed.', github: null, llm: null } })
    expect(screen.getByText('Status check failed.')).toBeInTheDocument()
    expect(within(rowFor('Atlassian')).getByText('connected')).toBeInTheDocument()
  })

  it('explains that a failed LLM cannot be reconnected from the page', () => {
    renderPanel({ llm: LLM_DOWN })
    expect(screen.getByText(/cannot be reconnected from this page/i)).toBeInTheDocument()
  })
})
