import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiClient } from './client'
import { installStubFetch } from '../test/stubFetch'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('ApiClient account and integration methods', () => {
  it('posts account credentials and stores the CSRF token', async () => {
    const calls = installStubFetch({
      'POST /api/auth/account-login': () => ({
        body: {
          authenticated: true,
          user: { user_key: 'alice', display_name: 'Alice', provider: 'local' },
          expires_at: '2026-01-01T12:00:00+00:00',
          csrf_token: 'csrf-1',
        },
      }),
      'GET /api/auth/sessions': () => ({ body: { sessions: [] } }),
      'POST /api/auth/sessions/revoke': () => ({
        body: { revoked: true, current_revoked: false },
      }),
      'POST /api/auth/sessions/revoke-all': () => ({ body: { revoked: 2 } }),
      'GET /api/mcp/authorizations': () => ({
        body: { oauth_enabled: true, authorizations: [] },
      }),
      'POST /api/mcp/authorizations/family-1/revoke': () => ({
        body: { oauth_enabled: true, authorizations: [] },
      }),
      'GET /api/integrations/overview': () => ({
        body: {
          jira: {
            mode: '3lo',
            status: 'not_connected',
            selected_site: null,
            sites: [],
            account: null,
            site_url: null,
            last_connected_at: null,
            available: true,
          },
          github: {
            mode: 'github_app',
            status: 'not_connected',
            account: null,
            account_name: null,
            installations: [],
            install_url: null,
            last_connected_at: null,
            available: true,
            required_permissions: { contents: 'write', metadata: 'read' },
          },
        },
      }),
      'POST /api/integrations/atlassian/sites/select': () => ({
        body: { mode: '3lo', sites: [], selected_site: null },
      }),
    })
    const client = new ApiClient()

    const session = await client.loginAccount('alice', 'alice-password')
    expect(session.user.user_key).toBe('alice')
    expect(calls[0].body).toEqual({ username: 'alice', password: 'alice-password' })

    await client.sessions()
    await client.revokeSession('a'.repeat(24))
    await client.revokeAllSessions(true)
    await client.mcpAuthorizations()
    await client.revokeMcpAuthorization('family-1')
    await client.integrationOverview()
    await client.selectAtlassianSite('cloud-1')

    const revoke = calls.find((call) => call.path === '/api/auth/sessions/revoke')
    expect(revoke?.headers['x-csrf-token']).toBe('csrf-1')
    const revokeAll = calls.find((call) => call.path === '/api/auth/sessions/revoke-all')
    expect(revokeAll?.body).toEqual({ keep_current: true })
    const select = calls.find(
      (call) => call.path === '/api/integrations/atlassian/sites/select',
    )
    expect(select?.body).toEqual({ cloud_id: 'cloud-1' })
    expect(select?.headers['x-csrf-token']).toBe('csrf-1')
  })
})
