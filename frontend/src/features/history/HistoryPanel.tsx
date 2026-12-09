import type { ExecutionRecord } from '../../api/client'
import { StatusBadge } from '../../components/StatusBadge'
import {
  executionTone,
  formatDateTime,
  groupExecutions,
  phaseLabel,
  publicationTone,
  shortSha,
} from '../../format'

export function HistoryPanel({
  executions,
  selectedId,
  onSelect,
}: {
  executions: ExecutionRecord[]
  selectedId: string | null
  onSelect: (execution: ExecutionRecord) => void
}) {
  if (executions.length === 0) {
    return (
      <section className="card" aria-labelledby="history-heading">
        <h2 id="history-heading">Execution history</h2>
        <p className="muted">No executions yet.</p>
      </section>
    )
  }

  const groups = groupExecutions(executions)

  return (
    <section className="card" aria-labelledby="history-heading">
      <h2 id="history-heading">Execution history</h2>
      <p className="muted">
        Grouped by Jira ticket. Every attempt is an independent Execution with its
        own Workspace, base commit, and publication result.
      </p>

      <div className="history-groups">
        {groups.map((group) => (
          <section
            key={group.issueKey}
            className="history-group"
            aria-labelledby={`history-group-${group.issueKey}`}
          >
            <div className="section-heading">
              <h3 id={`history-group-${group.issueKey}`}>{group.issueKey}</h3>
              <StatusBadge
                label={`${group.attempts.length} ${group.attempts.length === 1 ? 'attempt' : 'attempts'}`}
              />
            </div>
            {group.summary && <p className="muted">{group.summary}</p>}

            <ol className="attempt-list">
              {group.attempts.map(({ record, attempt }) => (
                <li
                  key={record.execution_id}
                  className={
                    record.execution_id === selectedId ? 'attempt attempt-selected' : 'attempt'
                  }
                >
                  <div className="attempt-head">
                    <strong>Attempt {attempt}</strong>
                    <StatusBadge
                      label={`Execution: ${record.status}`}
                      tone={executionTone(record.status)}
                    />
                    <StatusBadge label={`Phase: ${phaseLabel(record.phase)}`} />
                    {record.git_publication && (
                      <StatusBadge
                        label={`Git: ${record.git_publication.status}`}
                        tone={publicationTone(record.git_publication.status)}
                      />
                    )}
                    {record.jira_publication && (
                      <StatusBadge
                        label={`Jira: ${record.jira_publication.status}`}
                        tone={publicationTone(record.jira_publication.status)}
                      />
                    )}
                  </div>

                  <dl className="kv compact">
                    <div className="kv-row">
                      <dt>Repository</dt>
                      <dd>
                        {record.repository.owner}/{record.repository.name}
                      </dd>
                    </div>
                    <div className="kv-row">
                      <dt>Created</dt>
                      <dd>{formatDateTime(record.created_at)}</dd>
                    </div>
                    <div className="kv-row">
                      <dt>Finished</dt>
                      <dd>{formatDateTime(record.finished_at)}</dd>
                    </div>
                    <div className="kv-row">
                      <dt>Base SHA</dt>
                      <dd className="mono">{shortSha(record.base_commit_sha)}</dd>
                    </div>
                    <div className="kv-row">
                      <dt>Commit SHA</dt>
                      <dd className="mono">
                        {shortSha(record.git_publication?.commit_sha ?? null)}
                      </dd>
                    </div>
                    <div className="kv-row">
                      <dt>Execution ID</dt>
                      <dd className="mono">{record.execution_id}</dd>
                    </div>
                  </dl>

                  <button
                    type="button"
                    onClick={() => onSelect(record)}
                    aria-label={`Open ${record.jira_issue_key} attempt ${attempt}`}
                    aria-pressed={record.execution_id === selectedId}
                  >
                    {record.execution_id === selectedId ? 'Selected' : 'Open execution'}
                  </button>
                </li>
              ))}
            </ol>
          </section>
        ))}
      </div>
    </section>
  )
}
