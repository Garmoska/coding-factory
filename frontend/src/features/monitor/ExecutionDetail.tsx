import type { ExecutionRecord, HistoryEvent, InitRecord } from '../../api/client'
import { Notice } from '../../components/Notice'
import { StatusBadge } from '../../components/StatusBadge'
import {
  executionTone,
  formatBytes,
  formatDateTime,
  formatDuration,
  initTone,
  issueDisplayTitle,
  jsonText,
  phaseLabel,
  shortSha,
} from '../../format'
import { ConfigurationPanel } from './ConfigurationPanel'
import { PublicationPanel } from './PublicationPanel'
import { WorkflowPanel } from './WorkflowPanel'
import type { MonitorBundle } from './types'

function InitPanel({ execution, init }: { execution: ExecutionRecord; init: InitRecord | null }) {
  const status = init?.status ?? execution.init_status ?? 'not_required'
  return (
    <section className="card" aria-labelledby="init-heading">
      <div className="section-heading">
        <h2 id="init-heading">Repository INIT</h2>
        <StatusBadge label={`INIT: ${status}`} tone={initTone(status)} />
      </div>
      <p className="muted">
        INIT has its own status and runs separately from the Ticket Execution state.
      </p>
      {init ? (
        <>
          <dl className="kv compact">
            <div className="kv-row">
              <dt>Trigger</dt>
              <dd>{init.trigger ?? '—'}</dd>
            </div>
            <div className="kv-row">
              <dt>Started</dt>
              <dd>{formatDateTime(init.started_at)}</dd>
            </div>
            <div className="kv-row">
              <dt>Finished</dt>
              <dd>{formatDateTime(init.finished_at)}</dd>
            </div>
            <div className="kv-row">
              <dt>Profile last updated</dt>
              <dd>{init.profile_last_updated ?? '—'}</dd>
            </div>
            <div className="kv-row">
              <dt>Profile size</dt>
              <dd>{formatBytes(init.profile_bytes)}</dd>
            </div>
            <div className="kv-row">
              <dt>Profile SHA-256</dt>
              <dd className="mono">{shortSha(init.profile_sha256)}</dd>
            </div>
          </dl>
          {init.error && (
            <Notice kind="error">
              {init.error.message ?? init.error.code ?? 'INIT failed.'}
            </Notice>
          )}
          {init.diagnostics.length > 0 && (
            <details>
              <summary>INIT diagnostics</summary>
              <ul>
                {init.diagnostics.map((item, index) => (
                  <li key={index}>{item}</li>
                ))}
              </ul>
            </details>
          )}
        </>
      ) : (
        <p className="muted">
          The INIT status is <strong>{status}</strong>; no INIT record is available
          for this Execution.
        </p>
      )}
    </section>
  )
}

function DiagnosticsPanel({
  execution,
  events,
}: {
  execution: ExecutionRecord
  events: HistoryEvent[]
}) {
  return (
    <section className="card" aria-labelledby="diagnostics-heading">
      <h2 id="diagnostics-heading">Diagnostics and history</h2>
      {execution.error && (
        <Notice kind="error">
          {execution.error.message ?? execution.error.code ?? 'The Execution failed.'}
        </Notice>
      )}
      {execution.diagnostics.length > 0 && (
        <details open>
          <summary>Diagnostics</summary>
          <ul>
            {execution.diagnostics.map((item, index) => (
              <li key={index}>{item}</li>
            ))}
          </ul>
        </details>
      )}
      {execution.workspace_path && (
        <p className="hint mono">Workspace: {execution.workspace_path}</p>
      )}
      <p className="hint">
        Execution History survives Workspace cleanup; it does not depend on the
        Workspace directory.
      </p>

      <h3>History events</h3>
      {events.length === 0 ? (
        <p className="muted">No history events were recorded.</p>
      ) : (
        <ol className="timeline">
          {events.map((event) => (
            <li key={`${event.event_type}-${event.recorded_at}-${event.status}`}>
              <div>
                <strong>{event.event_type}</strong>{' '}
                <span className="hint">
                  {formatDateTime(event.recorded_at)} · {event.status}
                  {event.phase ? ` · ${phaseLabel(event.phase)}` : ''}
                </span>
              </div>
              {Object.keys(event.details).length > 0 && (
                <details>
                  <summary>Details</summary>
                  <pre className="json">{jsonText(event.details)}</pre>
                </details>
              )}
            </li>
          ))}
        </ol>
      )}
    </section>
  )
}

export function ExecutionDetail({
  bundle,
  loading,
  cancelling,
  retryingJira,
  submittingConfig,
  onCancel,
  onRetryJira,
  onSubmitConfig,
  onRefresh,
}: {
  bundle: MonitorBundle | null
  loading: boolean
  cancelling: boolean
  retryingJira: boolean
  submittingConfig: boolean
  onCancel: () => void
  onRetryJira: () => void
  onSubmitConfig: (requestId: string, values: Record<string, string>) => Promise<void>
  onRefresh: () => void
}) {
  if (!bundle) {
    return (
      <section className="card" aria-labelledby="monitor-empty-heading">
        <h2 id="monitor-empty-heading">Execution monitor</h2>
        <p className="muted" role="status">
          {loading
            ? 'Loading execution…'
            : 'Select an Execution from History or launch a new one to inspect its stages, reports, and publication results.'}
        </p>
      </section>
    )
  }

  const { execution, publication, configuration, plan, workflow, init, events } = bundle
  const running = execution.status === 'Running'
  const issueTitle = issueDisplayTitle(execution)
  const git = publication?.git ?? execution.git_publication

  return (
    <div className="monitor">
      <section className="card" aria-labelledby="execution-heading">
        <div className="section-heading">
          <div>
            <p className="eyebrow">Selected Execution</p>
            <h2 id="execution-heading">
              {execution.jira_issue_key}
              {issueTitle ? ` — ${issueTitle}` : ''}
            </h2>
          </div>
          <div className="badge-row">
            <StatusBadge
              label={`Execution: ${execution.status}`}
              tone={executionTone(execution.status)}
            />
            <StatusBadge label={`Phase: ${phaseLabel(execution.phase)}`} />
            <StatusBadge
              label={`INIT: ${init?.status ?? execution.init_status ?? 'not_required'}`}
              tone={initTone(init?.status ?? execution.init_status)}
            />
          </div>
        </div>
        <p className="muted">
          Execution state and internal phase are tracked separately. INIT is a
          separate operation with its own status.
        </p>

        <div className="actions">
          {running && (
            <button
              type="button"
              className="danger"
              onClick={onCancel}
              disabled={cancelling}
            >
              {cancelling ? 'Cancelling…' : 'Cancel execution'}
            </button>
          )}
          <button type="button" onClick={onRefresh}>
            Refresh now
          </button>
        </div>

        <dl className="kv">
          <div className="kv-row">
            <dt>Repository</dt>
            <dd>
              {execution.repository.owner}/{execution.repository.name}
            </dd>
          </div>
          <div className="kv-row">
            <dt>Task branch</dt>
            <dd className="mono">{execution.task_branch ?? execution.source_branch}</dd>
          </div>
          <div className="kv-row">
            <dt>Base branch</dt>
            <dd className="mono">{execution.base_branch ?? execution.default_branch ?? '—'}</dd>
          </div>
          <div className="kv-row">
            <dt>Source branch</dt>
            <dd className="mono">{execution.source_branch}</dd>
          </div>
          <div className="kv-row">
            <dt>Base commit SHA</dt>
            <dd className="mono">{execution.base_commit_sha ?? '—'}</dd>
          </div>
          <div className="kv-row">
            <dt>Git commit SHA</dt>
            <dd className="mono">{git?.commit_sha ?? '—'}</dd>
          </div>
          <div className="kv-row">
            <dt>Remote SHA</dt>
            <dd className="mono">{git?.remote_sha ?? '—'}</dd>
          </div>
          <div className="kv-row">
            <dt>Created</dt>
            <dd>{formatDateTime(execution.created_at)}</dd>
          </div>
          <div className="kv-row">
            <dt>Started</dt>
            <dd>{formatDateTime(execution.started_at)}</dd>
          </div>
          <div className="kv-row">
            <dt>Finished</dt>
            <dd>{formatDateTime(execution.finished_at)}</dd>
          </div>
          <div className="kv-row">
            <dt>Duration</dt>
            <dd>{formatDuration(execution.started_at, execution.finished_at)}</dd>
          </div>
          <div className="kv-row">
            <dt>Execution ID</dt>
            <dd className="mono">{execution.execution_id}</dd>
          </div>
        </dl>
      </section>

      <div className="detail-grid">
        <div className="detail-column">
          <WorkflowPanel execution={execution} plan={plan} workflow={workflow} />
          {configuration && configuration.requests.length > 0 && (
            <ConfigurationPanel
              requests={configuration.requests}
              onSubmit={onSubmitConfig}
              submitting={submittingConfig}
              error={null}
            />
          )}
        </div>

        <div className="detail-column">
          <PublicationPanel
            execution={execution}
            publication={publication}
            retrying={retryingJira}
            error={null}
            onRetryJira={onRetryJira}
          />
          <InitPanel execution={execution} init={init} />
          <DiagnosticsPanel execution={execution} events={events} />
        </div>
      </div>
    </div>
  )
}
