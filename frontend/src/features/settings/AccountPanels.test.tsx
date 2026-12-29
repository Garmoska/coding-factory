import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type {
  HealthResponse,
  IntegrationOverview,
  LlmReadinessResponse,
  McpAuthorizationsResponse,
  ReadinessResponse,
  SessionInfo,
  SessionResponse,
} from '../../api/client'
import { LoginPanel } from '../session/LoginPanel'
import { SettingsPanel } from './SettingsPanel'

const SESSION: SessionResponse = {
  authenticated: true,
  user: { user_key: 'alice', display_name: 'Alice', provider: 'local' },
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

const LLM: LlmReadinessResponse = {
  status: 'ok',
  available: true,
  reason: null,
  checks: {},
  model: 'deepseek-chat',
  checked_at: '2026-01-01T00:00:00+00:00',
}

const SESSIONS: SessionInfo[] = [
  {
    ref: 'a'.repeat(24),
    current: true,
    provider: 'local',
    display_name: 'Alice',
    created_at: '2026-01-01T10:00:00+00:00',
    last_seen_at: '2026-01-01T10:05:00+00:00',
    expires_at: '2026-01-01T12:00:00+00:00',
  },
  {
    ref: 'b'.repeat(24),
    current: false,
    provider: 'local',
    display_name: 'Alice',
    created_at: '2026-01-01T09:00:00+00:00',
    last_seen_at: '2026-01-01T09:05:00+00:00',
    expires_at: '2026-01-01T11:00:00+00:00',
  },
]

const MCP: McpAuthorizationsResponse = {
  oauth_enabled: true,
  authorizations: [
    {
      id: 'family-1',
      client_id: 'client-1',
      client_name: 'Claude Harness',
      scopes: ['mcp:tools'],
      created_at: '2026-01-01T10:00:00+00:00',
      last_used_at: '2026-01-01T10:01:00+00:00',
      expires_at: '2026-02-01T10:00:00+00:00',
      active: true,
      revoked: false,
    },
  ],
}

const OVERVIEW: IntegrationOverview = {
  jira: {
    mode: '3lo',
    status: 'connected',
    selected_site: {
      cloud_id: 'cloud-one',
      url: 'https://one.atlassian.net',
      name: 'One',
    },
    sites: [
      { cloud_id: 'cloud-one', url: 'https://one.atlassian.net', name: 'One' },
      { cloud_id: 'cloud-two', url: 'https://two.atlassian.net', name: 'Two' },
    ],
    account: 'One',
    site_url: 'https://one.atlassian.net',
    last_connected_at: '2026-01-01T10:00:00+00:00',
    available: true,
  },
  github: {
    mode: 'github_app',
    status: 'connected',
    account: 'octocat',
    account_name: 'Octo Cat',
    installations: [
      {
        id: 101,
        account: 'octocat',
        account_type: 'User',
        repository_selection: 'selected',
        suspended_at: null,
      },
    ],
    install_url: 'https://github.com/apps/code-factory/installations/new',
    last_connected_at: '2026-01-01T10:00:00+00:00',
    available: true,
    required_permissions: { contents: 'write', metadata: 'read' },
  },
}

afterEach(() => {
  cleanup()
})

describe('SettingsPanel account and MCP management', () => {
  it('lists and revokes sessions and MCP clients', async () => {
    const user = userEvent.setup()
    const onRevokeSession = vi.fn()
    const onRevokeOtherSessions = vi.fn()
    const onRevokeMcpAuthorization = vi.fn()
    render(
      <SettingsPanel
        session={SESSION}
        readiness={READINESS}
        health={HEALTH}
        llm={LLM}
        atlassianStatus="connected"
        githubStatus="connected"
        statusError={null}
        refreshErrors={{ atlassian: null, github: null, llm: null }}
        refreshingTarget={null}
        connectingProvider={null}
        onRefreshTarget={vi.fn()}
        onConnect={vi.fn()}
        onDisconnect={vi.fn()}
        onRefresh={vi.fn()}
        onLogout={vi.fn()}
        sessions={SESSIONS}
        mcpAuthorizations={MCP}
        onRevokeSession={onRevokeSession}
        onRevokeOtherSessions={onRevokeOtherSessions}
        onRevokeMcpAuthorization={onRevokeMcpAuthorization}
      />,
    )

    const sessionButtons = screen.getAllByRole('button', { name: 'Revoke' })
    expect(sessionButtons).toHaveLength(2)
    await user.click(sessionButtons[1])
    expect(onRevokeSession).toHaveBeenCalledWith('b'.repeat(24))

    await user.click(screen.getByRole('button', { name: 'Revoke all other sessions' }))
    expect(onRevokeOtherSessions).toHaveBeenCalled()

    expect(screen.getByText('Claude Harness')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Revoke access' }))
    expect(onRevokeMcpAuthorization).toHaveBeenCalledWith('family-1')
  })

  it('shows Jira site selection, GitHub account, permissions and repositories', async () => {
    const user = userEvent.setup()
    const onSelectAtlassianSite = vi.fn()
    render(
      <SettingsPanel
        session={SESSION}
        readiness={READINESS}
        health={HEALTH}
        llm={LLM}
        atlassianStatus="connected"
        githubStatus="connected"
        statusError={null}
        refreshErrors={{ atlassian: null, github: null, llm: null }}
        refreshingTarget={null}
        connectingProvider={null}
        onRefreshTarget={vi.fn()}
        onConnect={vi.fn()}
        onDisconnect={vi.fn()}
        onRefresh={vi.fn()}
        onLogout={vi.fn()}
        overview={OVERVIEW}
        availableRepositories={[
          {
            owner: 'octocat',
            name: 'repo',
            full_name: 'octocat/repo',
            default_branch: 'main',
            private: false,
            url: null,
          },
        ]}
        onSelectAtlassianSite={onSelectAtlassianSite}
      />,
    )

    const integrations = screen
      .getByRole('heading', { name: 'Integrations' })
      .closest('section') as HTMLElement
    expect(within(integrations).getByText('One')).toBeInTheDocument()
    const select = within(integrations).getByLabelText('Available Jira sites')
    await user.selectOptions(select, 'cloud-two')
    await user.click(within(integrations).getByRole('button', { name: 'Use site' }))
    expect(onSelectAtlassianSite).toHaveBeenCalledWith('cloud-two')

    expect(within(integrations).getByText('Octo Cat')).toBeInTheDocument()
    expect(within(integrations).getByText('(octocat)')).toBeInTheDocument()
    expect(within(integrations).getByText(/contents: write, metadata: read/)).toBeInTheDocument()
    expect(within(integrations).getByText('octocat/repo')).toBeInTheDocument()
    const install = within(integrations).getByRole('link', {
      name: 'GitHub App installation',
    })
    expect(install).toHaveAttribute(
      'href',
      'https://github.com/apps/code-factory/installations/new',
    )
  })

  it('explains when remote MCP OAuth is disabled', () => {
    render(
      <SettingsPanel
        session={SESSION}
        readiness={READINESS}
        health={HEALTH}
        llm={LLM}
        atlassianStatus="not_connected"
        githubStatus="not_connected"
        statusError={null}
        refreshErrors={{ atlassian: null, github: null, llm: null }}
        refreshingTarget={null}
        connectingProvider={null}
        onRefreshTarget={vi.fn()}
        onConnect={vi.fn()}
        onDisconnect={vi.fn()}
        onRefresh={vi.fn()}
        onLogout={vi.fn()}
        mcpAuthorizations={{ oauth_enabled: false, authorizations: [] }}
      />,
    )
    expect(screen.getByText(/Remote MCP OAuth is not enabled/)).toBeInTheDocument()
  })
})

describe('LoginPanel account sign-in', () => {
  it('submits username and password when local accounts are enabled', async () => {
    const user = userEvent.setup()
    const onAccountLogin = vi.fn()
    render(
      <LoginPanel
        identity={{ mode: 'local', status: 'ok' }}
        loading={false}
        busy={false}
        error={null}
        onLogin={vi.fn()}
        methods={{ local_login: false, local_accounts: true }}
        onAccountLogin={onAccountLogin}
      />,
    )
    expect(
      screen.queryByRole('button', { name: 'Sign in as local user' }),
    ).not.toBeInTheDocument()
    await user.type(screen.getByLabelText('Username'), 'alice')
    await user.type(screen.getByLabelText('Password'), 'alice-password')
    await user.click(screen.getByRole('button', { name: 'Sign in with account' }))
    expect(onAccountLogin).toHaveBeenCalledWith('alice', 'alice-password')
  })

  it('keeps one-click local sign-in when methods are unavailable', () => {
    render(
      <LoginPanel
        identity={{ mode: 'local', status: 'ok' }}
        loading={false}
        busy={false}
        error={null}
        onLogin={vi.fn()}
      />,
    )
    expect(
      screen.getByRole('button', { name: 'Sign in as local user' }),
    ).toBeInTheDocument()
  })
})
