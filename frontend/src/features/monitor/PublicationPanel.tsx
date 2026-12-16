import type {
  ExecutionRecord,
  GitPublicationView,
  JiraPublicationView,
  PublicationAttempt,
  PublicationResponse,
} from '../../api/client'
import { Notice } from '../../components/Notice'
import { StatusBadge } from '../../components/StatusBadge'
import {
  attemptsOf,
  formatDateTime,
  jiraRetryable,
  publicationTone,
  retryDelay,
  shortSha,
} from '../../format'

function AttemptList({ attempts }: { attempts: PublicationAttempt[] }) {
  if (attempts.length === 0) {
    return <p className="muted">No attempts recorded.</p>
  }
  const sorted = [...attempts].sort((left, right) => left.attempt - right.attempt)
  return (
    <ol className="attempts">
      {sorted.map((attempt, index) => {
        const previous = index > 0 ? sorted[index - 1] : null
        const delay = previous ? retryDelay(previous, attempt) : null
        return (
          <li key={`${attempt.attempt}-${attempt.started_at}`}>
            <div>
              <strong>Attempt {attempt.attempt}</strong> — {attempt.outcome}
              {attempt.error_code ? ` (${attempt.error_code})` : ''}
              {delay ? ` · retried after ${delay}` : ''}
            </div>
            <div className="hint">
              {formatDateTime(attempt.started_at)} → {formatDateTime(attempt.finished_at)}
              {attempt.remote_sha ? ` · remote ${shortSha(attempt.remote_sha)}` : ''}
            </div>
          </li>
        )
      })}
    </ol>
  )
}

function GitDetails({ git }: { git: GitPublicationView | null }) {
  if (!git) {
    return <p className="muted">Git publication has not started.</p>
  }
  return (
    <>
      <dl className="kv compact">
        <div className="kv-row">
          <dt>Branch</dt>
          <dd className="mono">{git.branch ?? '—'}</dd>
        </div>
        <div className="kv-row">
          <dt>Base SHA</dt>
          <dd className="mono">{shortSha(git.base_commit_sha ?? null)}</dd>
        </div>
        <div className="kv-row">
          <dt>Commit SHA</dt>
          <dd className="mono">{shortSha(git.commit_sha ?? null)}</dd>
        </div>
        <div className="kv-row">
          <dt>Remote SHA</dt>
          <dd className="mono">{shortSha(git.remote_sha ?? null)}</dd>
        </div>
        <div className="kv-row">
          <dt>Published at</dt>
          <dd>{formatDateTime(git.published_at ?? null)}</dd>
        </div>
        {git.excluded_paths && git.excluded_paths.length > 0 && (
          <div className="kv-row">
            <dt>Excluded paths</dt>
            <dd className="mono">{git.excluded_paths.join(', ')}</dd>
          </div>
        )}
      </dl>
      <AttemptList attempts={attemptsOf(git)} />
      {git.error && (
        <Notice kind="error">
          {git.error.message ?? git.error.code ?? 'Git publication failed.'}
        </Notice>
      )}
    </>
  )
}

function JiraDetails({ jira }: { jira: JiraPublicationView | null }) {
  if (!jira) {
    return <p className="muted">Jira publication has not started.</p>
  }
  return (
    <>
      <dl className="kv compact">
        <div className="kv-row">
          <dt>Mode</dt>
          <dd>{jira.mode ?? '—'}</dd>
        </div>
        <div className="kv-row">
          <dt>Comment posted</dt>
          <dd>{jira.comment_posted ? 'yes' : 'no'}</dd>
        </div>
        <div className="kv-row">
          <dt>Transition</dt>
          <dd>
            {jira.transition_status ?? '—'}
            {jira.transition_name ? ` (${jira.transition_name})` : ''}
          </dd>
        </div>
        {jira.transition_reason && (
          <div className="kv-row">
            <dt>Transition reason</dt>
            <dd>{jira.transition_reason}</dd>
          </div>
        )}
        <div className="kv-row">
          <dt>Finished at</dt>
          <dd>{formatDateTime(jira.finished_at ?? null)}</dd>
        </div>
        {jira.next_action && (
          <div className="kv-row">
            <dt>Next action</dt>
            <dd>{jira.next_action}</dd>
          </div>
        )}
      </dl>
      <AttemptList attempts={attemptsOf(jira)} />
      {jira.error && (
        <Notice kind="error">
          {jira.error.message ?? jira.error.code ?? 'Jira publication failed.'}
        </Notice>
      )}
    </>
  )
}

export function PublicationPanel({
  execution,
  publication,
  retrying,
  error,
  onRetryJira,
}: {
  execution: ExecutionRecord
  publication: PublicationResponse | null
  retrying: boolean
  error: string | null
  onRetryJira: () => void
}) {
  const git = publication?.git ?? execution.git_publication
  const jira = publication?.jira ?? execution.jira_publication
  const canRetry = jiraRetryable(execution, git, jira)

  return (
    <section className="card" aria-labelledby="publication-heading">
      <h2 id="publication-heading">Publication</h2>
      <p className="muted">
        Git and Jira publication are separate outcomes. A Jira failure after a
        successful Push never rolls back the published commit.
      </p>
      {error && <Notice kind="error">{error}</Notice>}

      <div className="publication-grid">
        <article className="subcard" aria-labelledby="git-publication-heading">
          <div className="section-heading">
            <h3 id="git-publication-heading">Git publication</h3>
            <StatusBadge
              label={`Git publication: ${git?.status ?? 'not started'}`}
              tone={publicationTone(git?.status)}
            />
          </div>
          <GitDetails git={git} />
        </article>

        <article className="subcard" aria-labelledby="jira-publication-heading">
          <div className="section-heading">
            <h3 id="jira-publication-heading">Jira publication</h3>
            <StatusBadge
              label={`Jira publication: ${jira?.status ?? 'not started'}`}
              tone={publicationTone(jira?.status)}
            />
          </div>
          <JiraDetails jira={jira} />
        </article>
      </div>

      {canRetry && (
        <div className="actions">
          <button type="button" className="primary" onClick={onRetryJira} disabled={retrying}>
            {retrying ? 'Retrying Jira…' : 'Retry Jira publication'}
          </button>
          <p className="hint">
            Retrying Jira publication does not rerun development or create another
            Git commit.
          </p>
        </div>
      )}
    </section>
  )
}
