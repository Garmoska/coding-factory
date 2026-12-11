import { useState } from 'react'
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
import { formatDateTime, phaseLabel } from '../../format'
import { parseRepositoryReference } from './repositoryReference'

const ISSUE_KEY = /^[A-Z][A-Z0-9_]{0,63}-\d{1,9}$/
const REPOSITORY_COMPONENT = /^[A-Za-z0-9._-]{1,100}$/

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

export function LaunchPanel({
  worker,
  readiness,
  launching,
  onLaunch,
  onLoadIssue,
  onSearchRepositories,
}: {
  worker: WorkerStatus | null
  readiness: ReadinessResponse | null
  launching: boolean
  onLaunch: (payload: LaunchPayload) => Promise<void>
  onLoadIssue: (issueKey: string) => Promise<IssueResponse>
  onSearchRepositories: (query: string) => Promise<RepositoryItem[]>
}) {
  const [issueKey, setIssueKey] = useState('')
  const [owner, setOwner] = useState('')
  const [name, setName] = useState('')
  const [sourceBranch, setSourceBranch] = useState('')
  const [issue, setIssue] = useState<IssueResponse | null>(null)
  const [issueError, setIssueError] = useState<string | null>(null)
  const [loadingIssue, setLoadingIssue] = useState(false)
  const [repoQuery, setRepoQuery] = useState('')
  const [repositories, setRepositories] = useState<RepositoryItem[]>([])
  const [repoError, setRepoError] = useState<string | null>(null)
  const [loadingRepos, setLoadingRepos] = useState(false)
  const [selectedRepository, setSelectedRepository] = useState<RepositoryItem | null>(null)
  const [repositoryHint, setRepositoryHint] = useState<string | null>(null)
  const [localError, setLocalError] = useState<string | null>(null)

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

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setLocalError(null)
    const key = issueKey.trim().toUpperCase()
    if (!ISSUE_KEY.test(key)) {
      setLocalError('Enter a Jira issue key such as ABC-123.')
      return
    }
    const reference = parseRepositoryReference(name) ?? parseRepositoryReference(owner)
    const ownerValue = reference ? reference.owner : owner.trim()
    const nameValue = reference ? reference.name : name.trim()
    if (!REPOSITORY_COMPONENT.test(ownerValue) || !REPOSITORY_COMPONENT.test(nameValue)) {
      setLocalError(
        'Enter a GitHub repository owner and name, or paste a repository URL such as ' +
          'https://github.com/owner/repo.',
      )
      return
    }
    try {
      await onLaunch({
        jira_issue_key: key,
        repository: { owner: ownerValue, name: nameValue },
        source_branch: sourceBranch.trim() || null,
      })
    } catch (error) {
      setLocalError(describeError(error))
    }
  }

  return (
    <section className="card" aria-labelledby="launch-heading">
      <div className="section-heading">
        <h2 id="launch-heading">Launch a Ticket Execution</h2>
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
      <p className="muted" role="status">
        {workerMessage(worker)}
      </p>

      <form onSubmit={handleSubmit} className="stack" noValidate>
        <fieldset className="fieldset">
          <legend>Jira issue</legend>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="jira-issue-key">Jira issue key</label>
              <input
                id="jira-issue-key"
                value={issueKey}
                onChange={(event) => setIssueKey(event.target.value.toUpperCase())}
                placeholder="ABC-123"
                autoComplete="off"
                spellCheck={false}
                required
              />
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
        </fieldset>

        <fieldset className="fieldset">
          <legend>GitHub repository</legend>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="repo-owner">Repository owner</label>
              <input
                id="repo-owner"
                value={owner}
                onChange={(event) => {
                  setOwner(event.target.value)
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
              <label htmlFor="repo-search">Search connected GitHub repositories (optional)</label>
              <div className="inline-controls">
                <input
                  id="repo-search"
                  value={repoQuery}
                  onChange={(event) => setRepoQuery(event.target.value)}
                  placeholder="Name or owner"
                  autoComplete="off"
                />
                <button type="button" onClick={handleSearchRepositories} disabled={loadingRepos}>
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
                ? `; the task branch is derived from remote state at launch.`
                : '.'}
            </p>
          )}
        </fieldset>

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
            disabled={launching || blockedReason !== null}
            aria-describedby={blockedReason ? 'launch-blocked-reason' : undefined}
          >
            {launching ? 'Launching…' : 'Launch execution'}
          </button>
          {blockedReason && (
            <p id="launch-blocked-reason" className="blocked-reason" role="status">
              {blockedReason}
            </p>
          )}
        </div>
      </form>
    </section>
  )
}
