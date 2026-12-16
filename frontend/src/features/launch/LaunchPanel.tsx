import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'

import type {
  IssueResponse,
  LaunchPayload,
  ReadinessResponse,
  RepositoryItem,
  WorkerStatus,
} from '../../api/client'
import { describeError } from '../../api/client'
import { Notice } from '../../components/Notice'
import { StatusBadge } from '../../components/StatusBadge'
import { formatDateTime, integrationTone, phaseLabel } from '../../format'
import type { Tone } from '../../format'
import { parseRepositoryReference } from './repositoryReference'
import {
  LAUNCH_DRAFT_VERSION,
  emptyLaunchDraft,
  loadLaunchDraft,
  repositoryFromDraft,
  saveLaunchDraft,
} from './launchDraft'
import type { LaunchDraft, LaunchDraftRepository } from './launchDraft'

const ISSUE_KEY = /^[A-Z][A-Z0-9_]{0,63}-\d{1,9}$/
const REPOSITORY_COMPONENT = /^[A-Za-z0-9._-]{1,100}$/

type ConnectProvider = 'atlassian' | 'github'

const STATUS_LABELS: Record<string, string> = {
  connected: 'Connected',
  not_connected: 'Not connected',
  reauth_required: 'Reconnect required',
  unavailable: 'Unavailable',
  ok: 'Ready',
  not_configured: 'Not configured',
  checking: 'Checking…',
}

function integrationLabel(status: string | null): string {
  if (!status) {
    return 'Checking…'
  }
  return STATUS_LABELS[status] ?? status
}

function integrationStatusTone(status: string | null): Tone {
  if (!status) {
    return 'neutral'
  }
  return integrationTone(status)
}

function deriveProjectKey(issueKey: string): string {
  const match = /^([A-Z][A-Z0-9_]*)-/.exec(issueKey.trim().toUpperCase())
  return match ? match[1] : ''
}

function workerMessage(worker: WorkerStatus | null): string {
  if (!worker) {
    return 'Checking the global Worker…'
  }
  if (worker.status === 'unavailable') {
    return 'The Worker is unavailable. Launches are disabled.'
  }
  if (worker.status === 'idle') {
    return 'The Worker is idle. One Ticket Execution can run at a time.'
  }
  if (worker.execution) {
    return `The Worker is busy with ${worker.execution.jira_issue_key} (phase ${phaseLabel(
      worker.execution.phase,
    )}, started ${formatDateTime(worker.execution.started_at)}).`
  }
  return "The Worker is busy with another user's Execution."
}

function stepClass(step: number, activeStep: number, done: boolean): string {
  return [
    'flow-step',
    step === activeStep ? 'is-active' : '',
    step < activeStep || done ? 'is-done' : '',
  ]
    .filter(Boolean)
    .join(' ')
}

function IntegrationTile({
  name,
  status,
  action,
  busy,
  disabled,
  hint,
  onAction,
}: {
  name: string
  status: string | null
  action: string
  busy: boolean
  disabled: boolean
  hint?: string
  onAction: () => void
}) {
  return (
    <div className="integration-tile">
      <div className="integration-tile-head">
        <span className="integration-tile-name">{name}</span>
        <StatusBadge label={integrationLabel(status)} tone={integrationStatusTone(status)} />
      </div>
      <button type="button" onClick={onAction} disabled={disabled || busy}>
        {busy ? 'Waiting…' : action}
      </button>
      {hint && <p className="hint">{hint}</p>}
    </div>
  )
}

export function LaunchPanel({
  worker,
  readiness,
  launching,
  onLaunch,
  onLoadIssue,
  onSearchRepositories,
  userKey = 'local-user',
  atlassianStatus = null,
  githubStatus = null,
  llmStatus = null,
  connectingProvider = null,
  refreshingLlm = false,
  knownProjects = [],
  knownIssueKeys = [],
  onConnect,
  onRecheckLlm,
}: {
  worker: WorkerStatus | null
  readiness: ReadinessResponse | null
  launching: boolean
  onLaunch: (payload: LaunchPayload) => Promise<void>
  onLoadIssue: (issueKey: string) => Promise<IssueResponse>
  onSearchRepositories: (query: string) => Promise<RepositoryItem[]>
  /** Stable user key used to scope the browser-local draft. */
  userKey?: string
  atlassianStatus?: string | null
  githubStatus?: string | null
  llmStatus?: string | null
  connectingProvider?: ConnectProvider | null
  refreshingLlm?: boolean
  knownProjects?: string[]
  knownIssueKeys?: string[]
  onConnect?: (provider: ConnectProvider) => void
  onRecheckLlm?: () => void
}) {
  const [initialDraft] = useState<LaunchDraft>(
    () => loadLaunchDraft(userKey) ?? emptyLaunchDraft(),
  )
  const [issueKey, setIssueKey] = useState(initialDraft.issueKey)
  const [jiraProject, setJiraProject] = useState(initialDraft.jiraProject)
  const [owner, setOwner] = useState(initialDraft.repository?.owner ?? '')
  const [name, setName] = useState(initialDraft.repository?.name ?? '')
  const [sourceBranch, setSourceBranch] = useState(initialDraft.sourceBranch)
  const [selectedRepository, setSelectedRepository] = useState<RepositoryItem | null>(() =>
    repositoryFromDraft(initialDraft.repository),
  )
  const [issue, setIssue] = useState<IssueResponse | null>(null)
  const [issueError, setIssueError] = useState<string | null>(null)
  const [loadingIssue, setLoadingIssue] = useState(false)
  const [repoQuery, setRepoQuery] = useState('')
  const [repositories, setRepositories] = useState<RepositoryItem[]>([])
  const [repoError, setRepoError] = useState<string | null>(null)
  const [loadingRepos, setLoadingRepos] = useState(false)
  const [repositoryHint, setRepositoryHint] = useState<string | null>(null)
  const [localError, setLocalError] = useState<string | null>(null)

  // Persist the draft per user. This is a convenience cache, never sent to the
  // backend, and storage failures are ignored by saveLaunchDraft.
  useEffect(() => {
    const trimmedOwner = owner.trim()
    const trimmedName = name.trim()
    let draftRepository: LaunchDraftRepository | null = null
    if (selectedRepository) {
      draftRepository = {
        owner: selectedRepository.owner,
        name: selectedRepository.name,
        full_name: selectedRepository.full_name,
        default_branch: selectedRepository.default_branch,
        private: selectedRepository.private,
        url: selectedRepository.url,
      }
    } else if (trimmedOwner && trimmedName) {
      draftRepository = {
        owner: trimmedOwner,
        name: trimmedName,
        full_name: null,
        default_branch: null,
        private: null,
        url: null,
      }
    }
    saveLaunchDraft(userKey, {
      version: LAUNCH_DRAFT_VERSION,
      repository: draftRepository,
      jiraProject,
      issueKey,
      sourceBranch,
    })
  }, [userKey, selectedRepository, owner, name, jiraProject, issueKey, sourceBranch])

  const busyHere = worker?.status === 'busy' ? worker.execution : undefined

  let blockedReason: string | null = null
  if (!readiness) {
    blockedReason = 'System readiness is still loading.'
  } else if (readiness.execution_launch.status !== 'enabled') {
    blockedReason =
      readiness.execution_launch.reason ??
      readiness.integrations.llm.reason ??
      'New Executions are disabled until the LLM capability check passes.'
  } else if (worker?.status === 'busy') {
    blockedReason = busyHere
      ? `The Worker is busy with ${busyHere.jira_issue_key} (phase ${phaseLabel(
          busyHere.phase,
        )}). Launches are rejected; there is no queue.`
      : "The Worker is busy with another user's Execution. Launches are rejected; there is no queue."
  } else if (worker?.status === 'unavailable') {
    blockedReason = 'The Worker is unavailable.'
  }

  const repositoryReference = parseRepositoryReference(name) ?? parseRepositoryReference(owner)
  const ownerValue = (repositoryReference ? repositoryReference.owner : owner).trim()
  const nameValue = (repositoryReference ? repositoryReference.name : name).trim()
  const repositoryReady =
    REPOSITORY_COMPONENT.test(ownerValue) && REPOSITORY_COMPONENT.test(nameValue)

  const ticketKey = issueKey.trim().toUpperCase()
  const ticketReady = ISSUE_KEY.test(ticketKey)
  const keyProject = deriveProjectKey(ticketKey)
  const projectMismatch =
    jiraProject !== '' && keyProject !== '' && jiraProject.toUpperCase() !== keyProject

  const jiraReady = atlassianStatus === 'connected'
  const githubReady = githubStatus === 'connected'
  const llmReady = llmStatus === 'ok' || llmStatus === 'available'
  const integrationsDone = jiraReady && githubReady && llmReady

  const activeStep = !integrationsDone
    ? 1
    : !repositoryReady
      ? 2
      : !ticketReady
        ? 3
        : 4

  async function handleLoadIssue() {
    setIssueError(null)
    const key = issueKey.trim().toUpperCase()
    if (!ISSUE_KEY.test(key)) {
      setIssueError('Enter an issue key such as ABC-123.')
      return
    }
    setLoadingIssue(true)
    try {
      const result = await onLoadIssue(key)
      setIssue(result)
      if (!jiraProject.trim()) {
        const derived = deriveProjectKey(key)
        if (derived) {
          setJiraProject(derived)
        }
      }
    } catch (error) {
      setIssue(null)
      setIssueError(describeError(error))
    } finally {
      setLoadingIssue(false)
    }
  }

  async function handleSearchRepositories() {
    setRepoError(null)
    setLoadingRepos(true)
    try {
      const result = await onSearchRepositories(repoQuery.trim())
      setRepositories(result)
      if (result.length === 0) {
        setRepoError('No repositories matched. You can enter owner and name manually.')
      }
    } catch (error) {
      setRepositories([])
      setRepoError(describeError(error))
    } finally {
      setLoadingRepos(false)
    }
  }

  function chooseRepository(repository: RepositoryItem) {
    setOwner(repository.owner)
    setName(repository.name)
    setSelectedRepository(repository)
    setRepositoryHint(null)
    setLocalError(null)
  }

  function applyRepositoryReference(raw: string): boolean {
    const parsed = parseRepositoryReference(raw)
    if (!parsed) {
      return false
    }
    setOwner(parsed.owner)
    setName(parsed.name)
    setSelectedRepository(null)
    setRepositoryHint(`Using ${parsed.owner}/${parsed.name} from the pasted link.`)
    setLocalError(null)
    return true
  }

  function handleIssueKeyChange(value: string) {
    const upper = value.toUpperCase()
    setIssueKey(upper)
    if (!jiraProject.trim()) {
      const derived = deriveProjectKey(upper)
      if (derived) {
        setJiraProject(derived)
      }
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setLocalError(null)
    const key = issueKey.trim().toUpperCase()
    if (!ISSUE_KEY.test(key)) {
      setLocalError('Enter a Jira issue key such as ABC-123.')
      return
    }
    const reference = parseRepositoryReference(name) ?? parseRepositoryReference(owner)
    const ownerNormalized = reference ? reference.owner : owner.trim()
    const nameNormalized = reference ? reference.name : name.trim()
    if (
      !REPOSITORY_COMPONENT.test(ownerNormalized) ||
      !REPOSITORY_COMPONENT.test(nameNormalized)
    ) {
      setLocalError(
        'Enter a GitHub repository owner and name, or paste a repository URL such as ' +
          'https://github.com/owner/repo.',
      )
      return
    }
    // Normalize the persisted draft to the parsed owner/name.
    setOwner(ownerNormalized)
    setName(nameNormalized)
    if (!jiraProject.trim()) {
      const derived = deriveProjectKey(key)
      if (derived) {
        setJiraProject(derived)
      }
    }
    setSelectedRepository((current) =>
      current && current.owner === ownerNormalized && current.name === nameNormalized
        ? current
        : null,
    )
    try {
      await onLaunch({
        jira_issue_key: key,
        repository: { owner: ownerNormalized, name: nameNormalized },
        source_branch: sourceBranch.trim() || null,
      })
    } catch (error) {
      setLocalError(describeError(error))
    }
  }

  const launchDisabled =
    launching || blockedReason !== null || !repositoryReady || !ticketReady

  return (
    <section className="card" aria-labelledby="launch-heading">
      <div className="section-heading">
        <div>
          <h2 id="launch-heading">Launch a Ticket Execution</h2>
          <p className="muted" role="status">
            {workerMessage(worker)}
          </p>
        </div>
        <StatusBadge
          label={worker ? `Worker: ${worker.status}` : 'Worker: checking'}
          tone={
            worker?.status === 'idle'
              ? 'ok'
              : worker?.status === 'busy'
                ? 'warn'
                : worker?.status === 'unavailable'
                  ? 'error'
                  : 'neutral'
          }
        />
      </div>

      <form onSubmit={handleSubmit} className="launch-form" noValidate>
        <ol className="step-list" aria-label="Launch steps">
          <li className={stepClass(1, activeStep, integrationsDone)}>
            <span className="step-number" aria-hidden="true">
              {integrationsDone ? '✓' : '1'}
            </span>
            <div className="step-content">
              <div className="step-heading">
                <h3>Connect integrations</h3>
                <StatusBadge
                  label={integrationsDone ? 'Ready' : 'Action needed'}
                  tone={integrationsDone ? 'ok' : 'neutral'}
                />
              </div>
              <p className="hint">
                Jira and GitHub use per-user OAuth. The LLM endpoint is configured on the
                backend; Recheck runs the capability probe.
              </p>
              <div className="integration-rail">
                <IntegrationTile
                  name="Jira"
                  status={atlassianStatus}
                  action={jiraReady ? 'Reconnect' : 'Connect'}
                  busy={connectingProvider === 'atlassian'}
                  disabled={!onConnect || (connectingProvider !== null && connectingProvider !== 'atlassian')}
                  onAction={() => onConnect?.('atlassian')}
                />
                <IntegrationTile
                  name="GitHub"
                  status={githubStatus}
                  action={githubReady ? 'Reconnect' : 'Connect'}
                  busy={connectingProvider === 'github'}
                  disabled={!onConnect || (connectingProvider !== null && connectingProvider !== 'github')}
                  onAction={() => onConnect?.('github')}
                />
                <IntegrationTile
                  name="LLM"
                  status={llmStatus}
                  action={refreshingLlm ? 'Checking…' : 'Recheck'}
                  busy={refreshingLlm}
                  disabled={!onRecheckLlm}
                  hint={
                    llmReady
                      ? undefined
                      : 'Configured on the backend; reconnect is not available from the UI.'
                  }
                  onAction={() => onRecheckLlm?.()}
                />
              </div>
            </div>
          </li>

          <li className={stepClass(2, activeStep, repositoryReady)}>
            <span className="step-number" aria-hidden="true">
              {repositoryReady ? '✓' : '2'}
            </span>
            <div className="step-content">
              <div className="step-heading">
                <h3>Select a repository</h3>
                <StatusBadge
                  label={repositoryReady ? 'Selected' : 'Required'}
                  tone={repositoryReady ? 'ok' : 'neutral'}
                />
              </div>
              <div className="form-grid">
                <div className="field">
                  <label htmlFor="repo-owner">Repository owner</label>
                  <input
                    id="repo-owner"
                    value={owner}
                    onChange={(event) => {
                      setOwner(event.target.value)
                      setSelectedRepository(null)
                      setRepositoryHint(null)
                    }}
                    onPaste={(event) => {
                      if (applyRepositoryReference(event.clipboardData.getData('text'))) {
                        event.preventDefault()
                      }
                    }}
                    onBlur={(event) => {
                      if (event.target.value.includes('/')) {
                        applyRepositoryReference(event.target.value)
                      }
                    }}
                    placeholder="organisation or GitHub URL"
                    autoComplete="off"
                    spellCheck={false}
                    required
                  />
                </div>
                <div className="field">
                  <label htmlFor="repo-name">Repository name</label>
                  <input
                    id="repo-name"
                    value={name}
                    onChange={(event) => {
                      setName(event.target.value)
                      setSelectedRepository(null)
                      setRepositoryHint(null)
                    }}
                    onPaste={(event) => {
                      if (applyRepositoryReference(event.clipboardData.getData('text'))) {
                        event.preventDefault()
                      }
                    }}
                    onBlur={(event) => {
                      if (event.target.value.includes('/')) {
                        applyRepositoryReference(event.target.value)
                      }
                    }}
                    placeholder="repository or GitHub URL"
                    autoComplete="off"
                    spellCheck={false}
                    required
                  />
                </div>
                <div className="field field-wide">
                  <label htmlFor="repo-search">
                    Search connected GitHub repositories (optional)
                  </label>
                  <div className="inline-controls">
                    <input
                      id="repo-search"
                      value={repoQuery}
                      onChange={(event) => setRepoQuery(event.target.value)}
                      placeholder="Name or owner"
                      autoComplete="off"
                    />
                    <button
                      type="button"
                      onClick={handleSearchRepositories}
                      disabled={loadingRepos}
                    >
                      {loadingRepos ? 'Searching…' : 'Find repositories'}
                    </button>
                  </div>
                </div>
              </div>

              {repositoryHint && (
                <p className="hint" role="status">
                  {repositoryHint}
                </p>
              )}
              {repoError && <Notice kind="error">{repoError}</Notice>}
              {repositories.length > 0 && (
                <ul className="repo-list" aria-label="Repositories">
                  {repositories.map((repository) => (
                    <li key={repository.full_name}>
                      <button
                        type="button"
                        onClick={() => chooseRepository(repository)}
                        aria-pressed={selectedRepository?.full_name === repository.full_name}
                      >
                        {repository.full_name}
                      </button>
                      <span className="muted">
                        {repository.private ? 'private' : 'public'}
                        {repository.default_branch
                          ? ` · default branch ${repository.default_branch}`
                          : ''}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              {selectedRepository && (
                <p className="muted" aria-live="polite">
                  Selected {selectedRepository.full_name}
                  {selectedRepository.default_branch
                    ? '; the task branch is derived from remote state at launch.'
                    : '.'}
                </p>
              )}
            </div>
          </li>

          <li className={stepClass(3, activeStep, ticketReady)}>
            <span className="step-number" aria-hidden="true">
              {ticketReady ? '✓' : '3'}
            </span>
            <div className="step-content">
              <div className="step-heading">
                <h3>Select a Jira ticket</h3>
                <StatusBadge
                  label={ticketReady ? 'Selected' : 'Required'}
                  tone={ticketReady ? 'ok' : 'neutral'}
                />
              </div>
              <div className="form-grid">
                <div className="field">
                  <label htmlFor="jira-project">Jira project</label>
                  <input
                    id="jira-project"
                    list="jira-project-options"
                    value={jiraProject}
                    onChange={(event) => setJiraProject(event.target.value.toUpperCase())}
                    placeholder="ABC"
                    autoComplete="off"
                    spellCheck={false}
                  />
                  <datalist id="jira-project-options">
                    {knownProjects.map((project) => (
                      <option key={project} value={project} />
                    ))}
                  </datalist>
                </div>
                <div className="field">
                  <label htmlFor="jira-issue-key">Jira issue key</label>
                  <input
                    id="jira-issue-key"
                    list="jira-issue-options"
                    value={issueKey}
                    onChange={(event) => handleIssueKeyChange(event.target.value)}
                    placeholder={jiraProject ? `${jiraProject}-123` : 'ABC-123'}
                    autoComplete="off"
                    spellCheck={false}
                    required
                  />
                  <datalist id="jira-issue-options">
                    {knownIssueKeys.map((key) => (
                      <option key={key} value={key} />
                    ))}
                  </datalist>
                </div>
                <div className="field field-action">
                  <label htmlFor="load-issue">Load issue details (optional)</label>
                  <button
                    id="load-issue"
                    type="button"
                    onClick={handleLoadIssue}
                    disabled={loadingIssue}
                  >
                    {loadingIssue ? 'Loading…' : 'Load Jira issue'}
                  </button>
                </div>
              </div>

              {projectMismatch && (
                <p className="hint" role="status">
                  The issue key belongs to project {keyProject}; the saved project is{' '}
                  {jiraProject}.
                </p>
              )}
              {issueError && <Notice kind="error">{issueError}</Notice>}
              {issue && (
                <div className="issue-preview" aria-live="polite">
                  <p>
                    Loaded <strong>{issue.issue_key}</strong>
                    {issue.structured ? ' (structured)' : ' (text only)'}.
                  </p>
                  {issue.fields.length > 0 ? (
                    <dl className="kv">
                      {issue.fields.map((field) => (
                        <div key={field.label} className="kv-row">
                          <dt>{field.label}</dt>
                          <dd>{field.value}</dd>
                        </div>
                      ))}
                    </dl>
                  ) : (
                    <p className="muted">No summary fields were returned by Jira.</p>
                  )}
                </div>
              )}
              <p className="hint">
                The launch reads the task text from Jira with your account; the key is the
                only input. Suggested keys come from your History.
              </p>
            </div>
          </li>

          <li className={stepClass(4, activeStep, false)}>
            <span className="step-number" aria-hidden="true">
              4
            </span>
            <div className="step-content">
              <div className="step-heading">
                <h3>Launch</h3>
                <StatusBadge
                  label={
                    repositoryReady && ticketReady && blockedReason === null
                      ? 'Ready'
                      : 'Not ready'
                  }
                  tone={
                    repositoryReady && ticketReady && blockedReason === null
                      ? 'ok'
                      : 'neutral'
                  }
                />
              </div>

              <dl className="kv compact launch-summary">
                <div className="kv-row">
                  <dt>Repository</dt>
                  <dd>{repositoryReady ? `${ownerValue}/${nameValue}` : 'Not selected'}</dd>
                </div>
                <div className="kv-row">
                  <dt>Jira project</dt>
                  <dd>{jiraProject || keyProject || 'Not selected'}</dd>
                </div>
                <div className="kv-row">
                  <dt>Jira issue</dt>
                  <dd>{ticketReady ? ticketKey : 'Not selected'}</dd>
                </div>
              </dl>

              <div className="field">
                <label htmlFor="source-branch">Source branch override (optional)</label>
                <input
                  id="source-branch"
                  value={sourceBranch}
                  onChange={(event) => setSourceBranch(event.target.value)}
                  placeholder="Leave empty to derive the task branch from the Jira issue"
                  autoComplete="off"
                  spellCheck={false}
                />
                <p className="hint">
                  Code Factory normally derives or reuses the task branch. An explicit
                  override is validated by the backend.
                </p>
              </div>

              {localError && <Notice kind="error">{localError}</Notice>}

              <div className="actions">
                <button
                  type="submit"
                  className="primary"
                  disabled={launchDisabled}
                  aria-describedby={blockedReason ? 'launch-blocked-reason' : undefined}
                >
                  {launching ? 'Launching…' : 'Launch execution'}
                </button>
                {!repositoryReady && (
                  <p className="blocked-reason" role="status">
                    Select a GitHub repository before launching.
                  </p>
                )}
                {repositoryReady && !ticketReady && (
                  <p className="blocked-reason" role="status">
                    Enter a Jira issue key before launching.
                  </p>
                )}
                {blockedReason && (
                  <p id="launch-blocked-reason" className="blocked-reason" role="status">
                    {blockedReason}
                  </p>
                )}
              </div>
            </div>
          </li>
        </ol>
      </form>
    </section>
  )
}
