import { useState } from 'react'
import type {
  AuthMethodsResponse,
  HealthResponse,
  IntegrationOverview,
  LlmReadinessResponse,
  McpAuthorizationsResponse,
  ReadinessResponse,
  RepositoryItem,
  SessionInfo,
  SessionResponse,
} from '../../api/client'
import { Notice } from '../../components/Notice'
import { StatusBadge } from '../../components/StatusBadge'
import { formatDateTime, integrationTone } from '../../format'

type Provider = 'atlassian' | 'github'
export type RefreshTarget = Provider | 'llm'

function IntegrationRow({
  name,
  status,
  configured,
  connecting,
  refreshing,
  refreshError,
  onRefresh,
  onConnect,
  onDisconnect,
}: {
  name: string
  status: string | null
  configured: boolean
  connecting: boolean
  refreshing: boolean
  refreshError: string | null
  onRefresh: () => void
  onConnect: () => void
  onDisconnect: () => void
}) {
  const connected = status === 'connected'
  const failed = status === 'reauth_required' || status === 'unavailable'
  return (
    <div className="integration-row">
      <div>
        <h3>{name}</h3>
        <StatusBadge
          label={status ?? 'checking'}
          tone={status ? integrationTone(status) : 'neutral'}
        />
        {!configured && (
          <p className="hint">
            OAuth is not configured for this provider on the backend. Set the
            provider client credentials in the backend environment.
          </p>
        )}
        {status === 'reauth_required' && (
          <p className="hint">The stored authorization expired; reconnect the account.</p>
        )}
        {status === 'unavailable' && (
          <p className="hint">The stored credentials are unavailable; reconnect the account.</p>
        )}
        {refreshError && <Notice kind="error">{refreshError}</Notice>}
      </div>
      <div className="actions">
        <button type="button" onClick={onRefresh} disabled={refreshing}>
          {refreshing ? 'Refreshing…' : 'Refresh'}
        </button>
        {connected ? (
          <button type="button" onClick={onDisconnect} disabled={connecting}>
            Disconnect
          </button>
        ) : (
          <button
            type="button"
            className="primary"
            onClick={onConnect}
            disabled={!configured || connecting}
          >
            {connecting
              ? 'Waiting for authorization…'
              : failed
                ? `Reconnect ${name}`
                : `Connect ${name}`}
          </button>
        )}
      </div>
    </div>
  )
}

export function SettingsPanel({
  session,
  readiness,
  health,
  llm,
  atlassianStatus,
  githubStatus,
  statusError,
  refreshErrors,
  refreshingTarget,
  connectingProvider,
  onRefreshTarget,
  onConnect,
  onDisconnect,
  onRefresh,
  onLogout,
  authMethods = null,
  sessions = null,
  mcpAuthorizations = null,
  overview = null,
  availableRepositories = null,
  onRevokeSession,
  onRevokeOtherSessions,
  onRevokeMcpAuthorization,
  onSelectAtlassianSite,
}: {
  session: SessionResponse
  readiness: ReadinessResponse | null
  health: HealthResponse | null
  llm: LlmReadinessResponse | null
  atlassianStatus: string | null
  githubStatus: string | null
  statusError: string | null
  refreshErrors: Record<RefreshTarget, string | null>
  refreshingTarget: RefreshTarget | null
  connectingProvider: Provider | null
  onRefreshTarget: (target: RefreshTarget) => void
  onConnect: (provider: Provider) => void
  onDisconnect: (provider: Provider) => void
  onRefresh: () => void
  onLogout: () => void
  authMethods?: AuthMethodsResponse | null
  sessions?: SessionInfo[] | null
  mcpAuthorizations?: McpAuthorizationsResponse | null
  overview?: IntegrationOverview | null
  availableRepositories?: RepositoryItem[] | null
  onRevokeSession?: (ref: string) => void
  onRevokeOtherSessions?: () => void
  onRevokeMcpAuthorization?: (id: string) => void
  onSelectAtlassianSite?: (cloudId: string) => void
}) {
  const atlassianConfigured = readiness
    ? readiness.integrations.atlassian.status === 'configured'
    : true
  const githubConfigured = readiness
    ? readiness.integrations.github.status === 'configured'
    : true
  const identity = readiness?.identity ?? null
  const [siteChoice, setSiteChoice] = useState<string | null>(null)
  const jiraSites = overview?.jira.sites ?? []
  const chosenSite =
    siteChoice ?? overview?.jira.selected_site?.cloud_id ?? jiraSites[0]?.cloud_id ?? ''

  return (
    <div className="settings-grid">
      <section className="card" aria-labelledby="session-heading">
        <div className="section-heading">
          <h2 id="session-heading">Session</h2>
          <button type="button" onClick={onRefresh}>
            Refresh settings
          </button>
        </div>
        <dl className="kv compact">
          <div className="kv-row">
            <dt>User key</dt>
            <dd className="mono">{session.user.user_key}</dd>
          </div>
          <div className="kv-row">
            <dt>Provider</dt>
            <dd>{session.user.provider}</dd>
          </div>
          <div className="kv-row">
            <dt>Display name</dt>
            <dd>{session.user.display_name ?? '—'}</dd>
          </div>
          <div className="kv-row">
            <dt>Session expires</dt>
            <dd>{formatDateTime(session.expires_at)}</dd>
          </div>
        </dl>
        {authMethods && (
          <p className="hint">
            Sign-in methods: local accounts {authMethods.local_accounts ? 'enabled' : 'disabled'},
            one-click local login {authMethods.local_login ? 'enabled' : 'disabled'}.
          </p>
        )}
        {sessions !== null && (
          <div className="session-list">
            <h3>Active sessions</h3>
            {sessions.length === 0 ? (
              <p className="muted">No active sessions.</p>
            ) : (
              <ul>
                {sessions.map((item) => (
                  <li key={item.ref}>
                    <span>
                      {item.current ? <StatusBadge label="This session" tone="ok" /> : null}{' '}
                      {item.provider} — created {formatDateTime(item.created_at)}, last seen{' '}
                      {formatDateTime(item.last_seen_at)}
                    </span>{' '}
                    <button
                      type="button"
                      onClick={() => onRevokeSession?.(item.ref)}
                    >
                      Revoke
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {sessions.length > 1 && (
              <button type="button" onClick={onRevokeOtherSessions}>
                Revoke all other sessions
              </button>
            )}
          </div>
        )}
        <div className="actions">
          <button type="button" className="danger" onClick={onLogout}>
            Log out
          </button>
        </div>
      </section>

      <section className="card" aria-labelledby="identity-heading">
        <h2 id="identity-heading">Identity</h2>
        {identity ? (
          <>
            <p>
              Mode:{' '}
              <strong>
                {identity.mode === 'local'
                  ? 'local user (open-source default, not SSO)'
                  : 'OIDC/SSO'}
              </strong>
            </p>
            <p className="muted">
              Status: <strong>{identity.status}</strong>. Local identity is not
              corporate SSO and is never presented as SSO.
            </p>
            {identity.status !== 'ok' && (
              <Notice kind="warning">
                OIDC/SSO is not configured, and local authentication is disabled on
                this instance.
              </Notice>
            )}
          </>
        ) : (
          <p className="muted">Identity readiness is unavailable.</p>
        )}
      </section>

      <section className="card" aria-labelledby="integrations-heading">
        <h2 id="integrations-heading">Integrations</h2>
        <p className="muted">
          Connections use the provider popup. No access token, refresh token,
          client secret, or API key is displayed here.
        </p>
        {statusError && <Notice kind="error">{statusError}</Notice>}
        <IntegrationRow
          name="Atlassian"
          status={atlassianStatus}
          configured={atlassianConfigured}
          connecting={connectingProvider === 'atlassian'}
          refreshing={refreshingTarget === 'atlassian'}
          refreshError={refreshErrors.atlassian}
          onRefresh={() => onRefreshTarget('atlassian')}
          onConnect={() => onConnect('atlassian')}
          onDisconnect={() => onDisconnect('atlassian')}
        />
        <IntegrationRow
          name="GitHub"
          status={githubStatus}
          configured={githubConfigured}
          connecting={connectingProvider === 'github'}
          refreshing={refreshingTarget === 'github'}
          refreshError={refreshErrors.github}
          onRefresh={() => onRefreshTarget('github')}
          onConnect={() => onConnect('github')}
          onDisconnect={() => onDisconnect('github')}
        />
        {overview && (
          <div className="integration-details">
            <div className="integration-detail-block">
              <h3>Jira site</h3>
              {overview.jira.selected_site ? (
                <p>
                  Selected site:{' '}
                  <strong>{overview.jira.selected_site.name}</strong>{' '}
                  <span className="mono">{overview.jira.selected_site.url}</span>
                </p>
              ) : (
                <p className="muted">No Jira site is selected.</p>
              )}
              {jiraSites.length > 1 && (
                <div className="site-select">
                  <label htmlFor="jira-site-select">Available Jira sites</label>
                  <select
                    id="jira-site-select"
                    value={chosenSite}
                    onChange={(event) => setSiteChoice(event.target.value)}
                  >
                    {jiraSites.map((site) => (
                      <option key={site.cloud_id} value={site.cloud_id}>
                        {site.name} ({site.url})
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    disabled={!chosenSite}
                    onClick={() => chosenSite && onSelectAtlassianSite?.(chosenSite)}
                  >
                    Use site
                  </button>
                </div>
              )}
              {overview.jira.last_connected_at && (
                <p className="hint">
                  Last connected: {formatDateTime(overview.jira.last_connected_at)}
                </p>
              )}
            </div>
            <div className="integration-detail-block">
              <h3>GitHub account</h3>
              {overview.github.account ? (
                <p>
                  Authorized account:{' '}
                  <strong>
                    {overview.github.account_name ?? overview.github.account}
                  </strong>{' '}
                  <span className="mono">({overview.github.account})</span>
                </p>
              ) : (
                <p className="muted">No GitHub account is connected.</p>
              )}
              {overview.github.installations.length > 0 && (
                <p>
                  Installations:{' '}
                  {overview.github.installations
                    .map((item) => item.account ?? `#${item.id}`)
                    .join(', ')}
                </p>
              )}
              {overview.github.install_url && (
                <p className="hint">
                  {overview.github.installations.length === 0
                    ? 'Install the GitHub App to grant repository access: '
                    : 'Install or manage repositories: '}
                  <a
                    href={overview.github.install_url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    GitHub App installation
                  </a>
                </p>
              )}
              <p className="hint">
                Requested permissions:{' '}
                {Object.entries(overview.github.required_permissions)
                  .map(([key, value]) => `${key}: ${value}`)
                  .join(', ')}
              </p>
              {overview.github.last_connected_at && (
                <p className="hint">
                  Last connected: {formatDateTime(overview.github.last_connected_at)}
                </p>
              )}
              {availableRepositories !== null && (
                <div>
                  <p>
                    Available repositories: <strong>{availableRepositories.length}</strong>
                  </p>
                  {availableRepositories.length > 0 && (
                    <ul>
                      {availableRepositories.slice(0, 5).map((repository) => (
                        <li key={repository.full_name} className="mono">
                          {repository.full_name}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </div>
          </div>
        )}
      </section>

      {mcpAuthorizations !== null && (
        <section className="card" aria-labelledby="mcp-clients-heading">
          <h2 id="mcp-clients-heading">MCP clients</h2>
          {!mcpAuthorizations.oauth_enabled ? (
            <p className="muted">
              Remote MCP OAuth is not enabled on this instance. Local STDIO MCP uses the
              configured local identity without OAuth.
            </p>
          ) : mcpAuthorizations.authorizations.length === 0 ? (
            <p className="muted">No MCP clients are authorized for your account.</p>
          ) : (
            <ul className="mcp-client-list">
              {mcpAuthorizations.authorizations.map((item) => (
                <li key={item.id}>
                  <div>
                    <strong>{item.client_name}</strong>{' '}
                    <StatusBadge
                      label={item.active ? 'active' : 'inactive'}
                      tone={item.active ? 'ok' : 'neutral'}
                    />{' '}
                    <span className="hint">
                      scopes: {item.scopes.join(', ') || '—'}; created{' '}
                      {formatDateTime(item.created_at)}
                      {item.last_used_at
                        ? `; last used ${formatDateTime(item.last_used_at)}`
                        : ''}
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={() => onRevokeMcpAuthorization?.(item.id)}
                  >
                    Revoke access
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      <section className="card" aria-labelledby="llm-heading">
        <div className="section-heading">
          <h2 id="llm-heading">LLM readiness</h2>
          <div className="actions">
            {llm && (
              <StatusBadge label={`LLM: ${llm.status}`} tone={integrationTone(llm.status)} />
            )}
            <button
              type="button"
              onClick={() => onRefreshTarget('llm')}
              disabled={refreshingTarget === 'llm'}
            >
              {refreshingTarget === 'llm' ? 'Refreshing…' : 'Refresh'}
            </button>
          </div>
        </div>
        {refreshErrors.llm && <Notice kind="error">{refreshErrors.llm}</Notice>}
        {llm ? (
          <>
            <dl className="kv compact">
              <div className="kv-row">
                <dt>Available</dt>
                <dd>{llm.available ? 'yes' : 'no'}</dd>
              </div>
              <div className="kv-row">
                <dt>Model</dt>
                <dd className="mono">{llm.model ?? '—'}</dd>
              </div>
              <div className="kv-row">
                <dt>Checked at</dt>
                <dd>{formatDateTime(llm.checked_at)}</dd>
              </div>
            </dl>
            {llm.reason && <p className="muted">{llm.reason}</p>}
            {!llm.available && (
              <Notice kind="warning">
                The LLM endpoint is configured on the backend (base URL, model, API
                key). It cannot be reconnected from this page; correct the backend
                configuration, then choose Refresh to recheck the capability.
              </Notice>
            )}
            {Object.keys(llm.checks).length > 0 && (
              <ul className="check-list">
                {Object.entries(llm.checks).map(([name, check]) => (
                  <li key={name}>
                    <StatusBadge label={check.status} tone={integrationTone(check.status)} />{' '}
                    <span className="mono">{name}</span>
                    {check.detail ? <span className="hint"> — {check.detail}</span> : null}
                  </li>
                ))}
              </ul>
            )}
          </>
        ) : (
          <p className="muted">Checking the configured LLM capability…</p>
        )}
      </section>

      <section className="card" aria-labelledby="backend-heading">
        <h2 id="backend-heading">Backend health</h2>
        {health ? (
          <dl className="kv compact">
            <div className="kv-row">
              <dt>Status</dt>
              <dd>
                <StatusBadge
                  label={health.status}
                  tone={health.status === 'ok' ? 'ok' : 'error'}
                />
              </dd>
            </div>
            <div className="kv-row">
              <dt>Service</dt>
              <dd>{health.service}</dd>
            </div>
            <div className="kv-row">
              <dt>Version</dt>
              <dd>{health.version}</dd>
            </div>
            <div className="kv-row">
              <dt>Environment</dt>
              <dd>{health.environment}</dd>
            </div>
          </dl>
        ) : (
          <p className="muted">Backend health is unavailable.</p>
        )}
      </section>
    </div>
  )
}
