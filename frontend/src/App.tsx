import { useEffect, useRef, useState } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent } from 'react'

import './App.css'
import type {
  AuthMethodsResponse,
  ExecutionRecord,
  HealthResponse,
  IntegrationOverview,
  LaunchPayload,
  LlmReadinessResponse,
  McpAuthorizationsResponse,
  ReadinessResponse,
  RepositoryItem,
  SessionInfo,
  SessionResponse,
  WorkerStatus,
} from './api/client'
import {
  ApiClient,
  describeError,
  isAbortError,
  isNotFound,
  isUnauthorized,
} from './api/client'
import { Notice } from './components/Notice'
import { StatusBadge } from './components/StatusBadge'
import { HistoryPanel } from './features/history/HistoryPanel'
import { LaunchPanel } from './features/launch/LaunchPanel'
import { ExecutionDetail } from './features/monitor/ExecutionDetail'
import type { MonitorBundle } from './features/monitor/types'
import { ReadinessBanner } from './features/readiness/ReadinessBanner'
import { LoginPanel } from './features/session/LoginPanel'
import { SettingsPanel } from './features/settings/SettingsPanel'
import type { RefreshTarget } from './features/settings/SettingsPanel'
import { usePolling } from './hooks/usePolling'

type Tab = 'execute' | 'history' | 'settings'
type Provider = 'atlassian' | 'github'

interface SettingsData {
  health: HealthResponse | null
  llm: LlmReadinessResponse | null
  atlassian: string | null
  github: string | null
  error: string | null
}

const EMPTY_SETTINGS: SettingsData = {
  health: null,
  llm: null,
  atlassian: null,
  github: null,
  error: null,
}

async function optionalResult<T>(promise: Promise<T>): Promise<T | null> {
  try {
    return await promise
  } catch (error) {
    if (isAbortError(error) || isUnauthorized(error)) {
      throw error
    }
    return null
  }
}

async function loadMonitor(
  client: ApiClient,
  executionId: string,
  signal: AbortSignal,
): Promise<MonitorBundle> {
  const execution = await client.execution(executionId, signal)
  const [publication, configuration, plan, workflow, init, history] = await Promise.all([
    optionalResult(client.publication(executionId, signal)),
    optionalResult(client.configuration(executionId, signal)),
    optionalResult(client.plan(executionId, signal)),
    optionalResult(client.workflow(executionId, signal)),
    optionalResult(client.init(executionId, signal)),
    optionalResult(client.history(executionId, signal)),
  ])
  return {
    execution,
    publication,
    configuration,
    plan,
    workflow,
    init,
    events: history?.events ?? [],
  }
}

export default function App({ pollIntervalMs = 2000 }: { pollIntervalMs?: number }) {
  const [client] = useState(() => new ApiClient())
  const [session, setSession] = useState<SessionResponse | null>(null)
  const [sessionLoading, setSessionLoading] = useState(true)
  const [sessionError, setSessionError] = useState<string | null>(null)
  const [loginBusy, setLoginBusy] = useState(false)
  const [readiness, setReadiness] = useState<ReadinessResponse | null>(null)
  const [readinessError, setReadinessError] = useState<string | null>(null)
  const [worker, setWorker] = useState<WorkerStatus | null>(null)
  const [executions, setExecutions] = useState<ExecutionRecord[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [bundle, setBundle] = useState<MonitorBundle | null>(null)
  const [monitorError, setMonitorError] = useState<string | null>(null)
  const [tab, setTab] = useState<Tab>('execute')
  const [refreshNonce, setRefreshNonce] = useState(0)
  const [actionError, setActionError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [launching, setLaunching] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [retryingJira, setRetryingJira] = useState(false)
  const [submittingConfig, setSubmittingConfig] = useState(false)
  const [settings, setSettings] = useState<SettingsData>(EMPTY_SETTINGS)
  const [refreshingTarget, setRefreshingTarget] = useState<RefreshTarget | null>(null)
  const [refreshErrors, setRefreshErrors] = useState<Record<RefreshTarget, string | null>>({
    atlassian: null,
    github: null,
    llm: null,
  })
  const [connectingProvider, setConnectingProvider] = useState<Provider | null>(null)
  const [authMethods, setAuthMethods] = useState<AuthMethodsResponse | null>(null)
  const [sessions, setSessions] = useState<SessionInfo[] | null>(null)
  const [mcpAuthorizations, setMcpAuthorizations] =
    useState<McpAuthorizationsResponse | null>(null)
  const [overview, setOverview] = useState<IntegrationOverview | null>(null)
  const [availableRepositories, setAvailableRepositories] = useState<
    RepositoryItem[] | null
  >(null)
  const [accountNonce, setAccountNonce] = useState(0)
  const connectPollRef = useRef<number | null>(null)

  // ---- bootstrap ------------------------------------------------------
  useEffect(() => {
    let cancelled = false
    const controller = new AbortController()
    void (async () => {
      try {
        const [readinessResult, sessionResult, methodsResult] = await Promise.allSettled([
          client.readiness(controller.signal),
          client.session(controller.signal),
          client.authMethods(controller.signal),
        ])
        if (cancelled) {
          return
        }
        if (methodsResult.status === 'fulfilled') {
          setAuthMethods(methodsResult.value)
        } else {
          setAuthMethods(null)
        }
        if (readinessResult.status === 'fulfilled') {
          setReadiness(readinessResult.value)
          setReadinessError(null)
        } else if (!isAbortError(readinessResult.reason)) {
          setReadinessError(describeError(readinessResult.reason))
        }

        if (sessionResult.status === 'fulfilled') {
          setSession(sessionResult.value)
          setSessionError(null)
        } else if (isUnauthorized(sessionResult.reason)) {
          setSession(null)
          setSessionError(null)
        } else if (!isAbortError(sessionResult.reason)) {
          setSessionError(describeError(sessionResult.reason))
        }
      } finally {
        if (!cancelled) {
          setSessionLoading(false)
        }
      }
    })()
    return () => {
      cancelled = true
      controller.abort()
    }
  }, [client])

  useEffect(() => {
    return () => {
      if (connectPollRef.current !== null) {
        window.clearInterval(connectPollRef.current)
        connectPollRef.current = null
      }
    }
  }, [])

  // ---- polling --------------------------------------------------------
  usePolling(
    async (signal) => {
      const results = await Promise.allSettled([
        client.readiness(signal),
        client.worker(signal),
        client.executions(signal),
      ])
      if (signal.aborted) {
        return
      }

      let unauthorized = false
      const [readinessResult, workerResult, executionsResult] = results

      if (readinessResult.status === 'fulfilled') {
        setReadiness(readinessResult.value)
        setReadinessError(null)
      } else if (!isAbortError(readinessResult.reason)) {
        setReadinessError(describeError(readinessResult.reason))
      }

      if (workerResult.status === 'fulfilled') {
        setWorker(workerResult.value)
      } else if (isUnauthorized(workerResult.reason)) {
        unauthorized = true
      }

      if (executionsResult.status === 'fulfilled') {
        setExecutions(executionsResult.value.executions)
      } else if (isUnauthorized(executionsResult.reason)) {
        unauthorized = true
      }

      if (unauthorized) {
        setSession(null)
        setBundle(null)
        return
      }

      // Follow an active Execution owned by this user. The Worker view hides
      // another user's issue and phase, so only an execution object is usable.
      const workerValue = workerResult.status === 'fulfilled' ? workerResult.value : null
      const activeId =
        workerValue?.status === 'busy' ? workerValue.execution?.execution_id ?? null : null
      if (!selectedId && activeId) {
        setSelectedId(activeId)
      }
      const monitorId = selectedId ?? activeId

      if (!monitorId) {
        setBundle(null)
        setMonitorError(null)
        return
      }

      try {
        const next = await loadMonitor(client, monitorId, signal)
        if (!signal.aborted) {
          setBundle(next)
          setMonitorError(null)
        }
      } catch (error) {
        if (isAbortError(error)) {
          return
        }
        if (isUnauthorized(error)) {
          setSession(null)
          return
        }
        if (isNotFound(error)) {
          setSelectedId(null)
          setBundle(null)
          return
        }
        setMonitorError(describeError(error))
      }
    },
    pollIntervalMs,
    { enabled: session !== null, refreshKey: `${selectedId ?? ''}:${refreshNonce}` },
  )

  // ---- integration status data ---------------------------------------
  // Both Execute (step 1 rail) and Settings display live connection state.
  useEffect(() => {
    if (!session || (tab !== 'settings' && tab !== 'execute')) {
      return
    }
    let cancelled = false
    const controller = new AbortController()
    void (async () => {
      const results = await Promise.allSettled([
        client.health(controller.signal),
        client.llmReadiness(controller.signal),
        client.atlassianStatus(controller.signal),
        client.githubStatus(controller.signal),
      ])
      if (cancelled) {
        return
      }
      const failures = results.filter(
        (result): result is PromiseRejectedResult =>
          result.status === 'rejected' && !isAbortError(result.reason),
      )
      if (failures.some((failure) => isUnauthorized(failure.reason))) {
        setSession(null)
        return
      }
      const [health, llm, atlassian, github] = results
      setSettings({
        health: health.status === 'fulfilled' ? health.value : null,
        llm: llm.status === 'fulfilled' ? llm.value : null,
        atlassian: atlassian.status === 'fulfilled' ? atlassian.value.status : null,
        github: github.status === 'fulfilled' ? github.value.status : null,
        error: failures.length > 0 ? describeError(failures[0].reason) : null,
      })
    })()
    return () => {
      cancelled = true
      controller.abort()
    }
  }, [client, session, tab, refreshNonce])

  // ---- optional account/integration detail data ----------------------
  useEffect(() => {
    if (!session || tab !== 'settings') {
      return
    }
    let cancelled = false
    const controller = new AbortController()
    void (async () => {
      const [sessionsResult, mcpResult, overviewResult, repositoriesResult] =
        await Promise.allSettled([
          client.sessions(controller.signal),
          client.mcpAuthorizations(controller.signal),
          client.integrationOverview(controller.signal),
          client.repositories(undefined, controller.signal),
        ])
      if (cancelled) {
        return
      }
      if (sessionsResult.status === 'fulfilled') {
        setSessions(sessionsResult.value.sessions)
      }
      if (mcpResult.status === 'fulfilled') {
        setMcpAuthorizations(mcpResult.value)
      }
      if (overviewResult.status === 'fulfilled') {
        setOverview(overviewResult.value)
      }
      if (repositoriesResult.status === 'fulfilled') {
        setAvailableRepositories(repositoriesResult.value.repositories)
      }
    })()
    return () => {
      cancelled = true
      controller.abort()
    }
  }, [client, session, tab, refreshNonce, accountNonce])

  // ---- actions --------------------------------------------------------
  async function handleLogin() {
    setLoginBusy(true)
    setActionError(null)
    setSessionError(null)
    try {
      const result = await client.login()
      setSession(result)
      setTab('execute')
      setNotice(`Signed in as ${result.user.user_key}.`)
      setRefreshNonce((value) => value + 1)
    } catch (error) {
      setSessionError(describeError(error))
    } finally {
      setLoginBusy(false)
    }
  }

  async function handleAccountLogin(username: string, password: string) {
    setLoginBusy(true)
    setActionError(null)
    setSessionError(null)
    try {
      const result = await client.loginAccount(username, password)
      setSession(result)
      setTab('execute')
      setNotice(`Signed in as ${result.user.user_key}.`)
      setRefreshNonce((value) => value + 1)
    } catch (error) {
      setSessionError(describeError(error))
    } finally {
      setLoginBusy(false)
    }
  }

  async function handleLogout() {
    try {
      await client.logout()
    } catch {
      // The session cookie is cleared by the server response even on failure.
    }
    setSession(null)
    setBundle(null)
    setSelectedId(null)
    setWorker(null)
    setExecutions([])
    setSettings(EMPTY_SETTINGS)
    setSessions(null)
    setMcpAuthorizations(null)
    setOverview(null)
    setAvailableRepositories(null)
    setRefreshErrors({ atlassian: null, github: null, llm: null })
    setRefreshingTarget(null)
    setNotice('Signed out.')
    setActionError(null)
    if (connectPollRef.current !== null) {
      window.clearInterval(connectPollRef.current)
      connectPollRef.current = null
    }
    setConnectingProvider(null)
  }

  function handleSelectExecution(record: ExecutionRecord) {
    setSelectedId(record.execution_id)
    setBundle(null)
    setMonitorError(null)
    setTab('execute')
  }

  async function handleLaunch(payload: LaunchPayload) {
    setLaunching(true)
    setActionError(null)
    setNotice(null)
    setSelectedId(null)
    setBundle(null)
    setMonitorError(null)
    try {
      const record = await client.launch(payload)
      setSelectedId(record.execution_id)
      setTab('execute')
      setNotice(
        `Launched ${record.jira_issue_key}. Execution ${record.execution_id.slice(0, 8)} is ${record.status}.`,
      )
      setRefreshNonce((value) => value + 1)
    } catch (error) {
      setActionError(describeError(error))
    } finally {
      setLaunching(false)
    }
  }

  async function handleCancel() {
    if (!selectedId) {
      return
    }
    setCancelling(true)
    setActionError(null)
    try {
      const record = await client.cancel(selectedId)
      setNotice(
        `Cancellation requested for ${record.jira_issue_key}; status is ${record.status}.`,
      )
      setRefreshNonce((value) => value + 1)
    } catch (error) {
      setActionError(describeError(error))
    } finally {
      setCancelling(false)
    }
  }

  async function handleRetryJira() {
    if (!selectedId) {
      return
    }
    setRetryingJira(true)
    setActionError(null)
    try {
      await client.retryJiraPublication(selectedId)
      setNotice('Jira publication retry completed.')
      setRefreshNonce((value) => value + 1)
    } catch (error) {
      setActionError(describeError(error))
    } finally {
      setRetryingJira(false)
    }
  }

  async function handleSubmitConfig(requestId: string, values: Record<string, string>) {
    if (!selectedId) {
      return
    }
    setSubmittingConfig(true)
    try {
      const result = await client.submitConfiguration(selectedId, requestId, values)
      setNotice(`Configuration ${result.status} for ${result.target_file}.`)
      setRefreshNonce((value) => value + 1)
    } finally {
      setSubmittingConfig(false)
    }
  }

  async function handleLoadIssue(issueKey: string) {
    return client.issue(issueKey)
  }

  async function handleSearchRepositories(query: string): Promise<RepositoryItem[]> {
    const result = await client.repositories(query)
    return result.repositories
  }

  async function handleConnect(provider: Provider) {
    setActionError(null)
    setConnectingProvider(provider)
    try {
      const response =
        provider === 'atlassian' ? await client.connectAtlassian() : await client.connectGitHub()
      setNotice(`Authorization started for ${provider}. Complete the provider consent screen.`)

      let popup: Window | null = null
      if (typeof window.open === 'function') {
        popup = window.open(
          response.authorization_url,
          `${provider}-oauth`,
          'width=760,height=880',
        )
      }
      if (!popup) {
        setActionError(
          `The authorization popup was blocked. Open this URL manually: ${response.authorization_url}`,
        )
        setConnectingProvider(null)
        return
      }

      if (connectPollRef.current !== null) {
        window.clearInterval(connectPollRef.current)
      }
      const attempt = response.attempt
      const startedAt = Date.now()
      let finished = false
      const stopPolling = () => {
        if (connectPollRef.current !== null) {
          window.clearInterval(connectPollRef.current)
          connectPollRef.current = null
        }
      }
      const closePopup = () => {
        try {
          popup?.close()
        } catch {
          // The popup may already be closed by the provider.
        }
      }
      connectPollRef.current = window.setInterval(() => {
        void (async () => {
          try {
            const status =
              provider === 'atlassian'
                ? await client.atlassianStatus(undefined, attempt)
                : await client.githubStatus(undefined, attempt)
            if (finished) {
              return
            }
            if (status.status === 'connected' && status.attempt_completed === true) {
              finished = true
              stopPolling()
              closePopup()
              setConnectingProvider(null)
              setNotice(`${provider} connected.`)
              setRefreshNonce((value) => value + 1)
              return
            }
          } catch {
            // The deadline still applies when status requests fail.
          }
          if (finished) {
            return
          }
          if (Date.now() - startedAt > 5 * 60 * 1000) {
            finished = true
            stopPolling()
            closePopup()
            setConnectingProvider(null)
            setActionError('Authorization did not complete within five minutes. Try again.')
          }
        })()
      }, 2000)
    } catch (error) {
      setActionError(describeError(error))
      setConnectingProvider(null)
    }
  }

  async function handleDisconnect(provider: Provider) {
    setActionError(null)
    try {
      if (provider === 'atlassian') {
        await client.disconnectAtlassian()
      } else {
        await client.disconnectGitHub()
      }
      setNotice(`${provider} disconnected.`)
      setRefreshNonce((value) => value + 1)
    } catch (error) {
      setActionError(describeError(error))
    }
  }

  function handleRefresh() {
    setRefreshNonce((value) => value + 1)
  }

  async function handleRevokeSession(ref: string) {
    setActionError(null)
    try {
      const result = await client.revokeSession(ref)
      if (result.current_revoked) {
        await handleLogout()
        return
      }
      setNotice('Session revoked.')
      setAccountNonce((value) => value + 1)
    } catch (error) {
      setActionError(describeError(error))
    }
  }

  async function handleRevokeOtherSessions() {
    setActionError(null)
    try {
      const result = await client.revokeAllSessions(true)
      setNotice(`Revoked ${result.revoked} other session(s).`)
      setAccountNonce((value) => value + 1)
    } catch (error) {
      setActionError(describeError(error))
    }
  }

  async function handleRevokeMcpAuthorization(id: string) {
    setActionError(null)
    try {
      const result = await client.revokeMcpAuthorization(id)
      setMcpAuthorizations(result)
      setNotice('MCP client access revoked.')
    } catch (error) {
      setActionError(describeError(error))
    }
  }

  async function handleSelectAtlassianSite(cloudId: string) {
    setActionError(null)
    try {
      await client.selectAtlassianSite(cloudId)
      setNotice('Jira site selected.')
      setAccountNonce((value) => value + 1)
    } catch (error) {
      setActionError(describeError(error))
    }
  }

  async function handleRefreshTarget(target: RefreshTarget) {
    setRefreshingTarget(target)
    setRefreshErrors((previous) => ({ ...previous, [target]: null }))
    try {
      if (target === 'atlassian') {
        const status = await client.atlassianStatus()
        setSettings((previous) => ({ ...previous, atlassian: status.status, error: null }))
      } else if (target === 'github') {
        const status = await client.githubStatus()
        setSettings((previous) => ({ ...previous, github: status.status, error: null }))
      } else {
        const llm = await client.refreshLlmReadiness()
        setSettings((previous) => ({ ...previous, llm, error: null }))
      }
    } catch (error) {
      if (isUnauthorized(error)) {
        setSession(null)
        return
      }
      setRefreshErrors((previous) => ({
        ...previous,
        [target]: describeError(error),
      }))
    } finally {
      setRefreshingTarget(null)
    }
  }

  function handleTabKeyDown(event: ReactKeyboardEvent<HTMLButtonElement>, current: Tab) {
    if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') {
      return
    }
    event.preventDefault()
    const order: Tab[] = ['execute', 'history', 'settings']
    const index = order.indexOf(current)
    const next =
      event.key === 'ArrowRight'
        ? order[(index + 1) % order.length]
        : order[(index - 1 + order.length) % order.length]
    setTab(next)
    document.getElementById(`tab-${next}`)?.focus()
  }

  const tabs: { id: Tab; label: string }[] = [
    { id: 'execute', label: 'Execute' },
    { id: 'history', label: 'History' },
    { id: 'settings', label: 'Settings' },
  ]
  const selectedBundle =
    selectedId !== null &&
    bundle !== null &&
    bundle.execution.execution_id === selectedId
      ? bundle
      : null
  const bundleLoading = selectedId !== null && selectedBundle === null

  const knownProjects = Array.from(
    new Set(
      executions
        .map((record) => record.jira_issue_key.split('-')[0])
        .filter((project): project is string => Boolean(project)),
    ),
  ).sort()
  const knownIssueKeys = Array.from(
    new Set(executions.map((record) => record.jira_issue_key)),
  )

  return (
    <main className="app-shell">
      <header className="app-header">
        <div className="brand">
          <p className="eyebrow">Code Factory</p>
          <h1>Autonomous Ticket Execution</h1>
          <p className="lede">
            Select a Jira issue and GitHub repository, launch one Execution at a
            time, and monitor its stages and separate Git/Jira publication results.
          </p>
        </div>
        <div className="session-summary" aria-live="polite">
          {sessionLoading ? (
            <StatusBadge label="Checking session…" tone="neutral" />
          ) : session ? (
            <>
              <StatusBadge label="Signed in" tone="ok" />
              <span>
                Signed in as <strong>{session.user.user_key}</strong> (
                {session.user.provider})
              </span>
              <button type="button" onClick={handleLogout}>
                Log out
              </button>
            </>
          ) : (
            <StatusBadge label="Signed out" />
          )}
        </div>
      </header>

      <ReadinessBanner
        readiness={readiness}
        loading={sessionLoading && readiness === null}
        error={readinessError}
      />

      {actionError && (
        <Notice kind="error" onDismiss={() => setActionError(null)}>
          {actionError}
        </Notice>
      )}
      {notice && (
        <Notice kind="success" onDismiss={() => setNotice(null)}>
          {notice}
        </Notice>
      )}
      {monitorError && (
        <Notice kind="error" onDismiss={() => setMonitorError(null)}>
          {monitorError}
        </Notice>
      )}

      {sessionLoading ? (
        <section className="card" aria-live="polite">
          <p>Checking your session…</p>
        </section>
      ) : !session ? (
        <LoginPanel
          identity={readiness?.identity ?? null}
          loading={sessionLoading}
          busy={loginBusy}
          error={sessionError}
          onLogin={handleLogin}
          methods={authMethods}
          onAccountLogin={handleAccountLogin}
        />
      ) : (
        <>
          <nav className="tab-list" role="tablist" aria-label="Code Factory sections">
            {tabs.map((item) => (
              <button
                key={item.id}
                id={`tab-${item.id}`}
                type="button"
                role="tab"
                aria-selected={tab === item.id}
                aria-controls={`panel-${item.id}`}
                tabIndex={tab === item.id ? 0 : -1}
                onClick={() => setTab(item.id)}
                onKeyDown={(event) => handleTabKeyDown(event, item.id)}
              >
                {item.label}
              </button>
            ))}
          </nav>

          {tab === 'execute' && (
            <div
              role="tabpanel"
              id="panel-execute"
              aria-labelledby="tab-execute"
              className="tab-panel"
            >
              <LaunchPanel
                worker={worker}
                readiness={readiness}
                launching={launching}
                onLaunch={handleLaunch}
                onLoadIssue={handleLoadIssue}
                onSearchRepositories={handleSearchRepositories}
                userKey={session.user.user_key}
                atlassianStatus={settings.atlassian}
                githubStatus={settings.github}
                llmStatus={settings.llm?.status ?? readiness?.integrations.llm.status ?? null}
                connectingProvider={connectingProvider}
                refreshingLlm={refreshingTarget === 'llm'}
                knownProjects={knownProjects}
                knownIssueKeys={knownIssueKeys}
                onConnect={handleConnect}
                onRecheckLlm={() => handleRefreshTarget('llm')}
              />
              <ExecutionDetail
                bundle={selectedBundle}
                loading={bundleLoading}
                cancelling={cancelling}
                retryingJira={retryingJira}
                submittingConfig={submittingConfig}
                onCancel={handleCancel}
                onRetryJira={handleRetryJira}
                onSubmitConfig={handleSubmitConfig}
                onRefresh={handleRefresh}
              />
            </div>
          )}

          {tab === 'history' && (
            <div
              role="tabpanel"
              id="panel-history"
              aria-labelledby="tab-history"
              className="tab-panel"
            >
              <HistoryPanel
                executions={executions}
                selectedId={selectedId}
                onSelect={handleSelectExecution}
              />
            </div>
          )}

          {tab === 'settings' && (
            <div
              role="tabpanel"
              id="panel-settings"
              aria-labelledby="tab-settings"
              className="tab-panel"
            >
              <SettingsPanel
                session={session}
                readiness={readiness}
                health={settings.health}
                llm={settings.llm}
                atlassianStatus={settings.atlassian}
                githubStatus={settings.github}
                statusError={settings.error}
                refreshErrors={refreshErrors}
                refreshingTarget={refreshingTarget}
                connectingProvider={connectingProvider}
                onRefreshTarget={handleRefreshTarget}
                onConnect={handleConnect}
                onDisconnect={handleDisconnect}
                onRefresh={handleRefresh}
                onLogout={handleLogout}
                authMethods={authMethods}
                sessions={sessions}
                mcpAuthorizations={mcpAuthorizations}
                overview={overview}
                availableRepositories={availableRepositories}
                onRevokeSession={handleRevokeSession}
                onRevokeOtherSessions={handleRevokeOtherSessions}
                onRevokeMcpAuthorization={handleRevokeMcpAuthorization}
                onSelectAtlassianSite={handleSelectAtlassianSite}
              />
            </div>
          )}
        </>
      )}
    </main>
  )
}
