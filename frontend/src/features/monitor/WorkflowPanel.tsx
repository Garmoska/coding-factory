import type { ExecutionRecord, PlanRecord, WorkflowRecord } from '../../api/client'
import { Notice } from '../../components/Notice'
import { StatusBadge } from '../../components/StatusBadge'
import { jsonText, stageTone } from '../../format'

function percentage(completed: number, total: number): number {
  if (total <= 0) {
    return 0
  }
  return Math.round((completed / total) * 100)
}

function FindingList({ findings }: { findings: Record<string, unknown>[] }) {
  if (findings.length === 0) {
    return null
  }
  return (
    <div className="findings">
      <h4>Blocking findings</h4>
      <ul>
        {findings.map((finding, index) => {
          const issue = String(finding.issue ?? 'Blocking finding')
          const location = finding.location ? String(finding.location) : null
          const severity = finding.severity ? String(finding.severity) : null
          return (
            <li key={`${issue}-${index}`}>
              <strong>{issue}</strong>
              {severity ? ` · ${severity}` : ''}
              {location ? ` · ${location}` : ''}
            </li>
          )
        })}
      </ul>
    </div>
  )
}

export function WorkflowPanel({
  execution,
  plan,
  workflow,
}: {
  execution: ExecutionRecord
  plan: PlanRecord | null
  workflow: WorkflowRecord | null
}) {
  const plannedAgents = plan
    ? [...plan.plan.agents].sort((left, right) => left.order - right.order)
    : []
  const total = Math.max(plannedAgents.length, workflow?.stages.length ?? 0)
  const workflowCompleted = workflow?.status === 'completed'
  const completed = workflowCompleted
    ? total
    : workflow
      ? workflow.stages.filter((stage) => stage.status === 'completed').length
      : 0
  const percent = workflowCompleted ? 100 : percentage(completed, total)

  return (
    <section className="card" aria-labelledby="workflow-heading">
      <div className="section-heading">
        <h2 id="workflow-heading">Agent stages</h2>
        {workflow && <StatusBadge label={`Workflow: ${workflow.status}`} tone={stageTone(workflow.status)} />}
      </div>

      {plan && (
        <p className="hint">
          Plan status: <strong>{plan.status}</strong> · attempt{' '}
          <strong>{plan.attempts}</strong> · revision <strong>{plan.revision}</strong>
          {plan.model ? ` · model ${plan.model}` : ''}.
        </p>
      )}

      {total > 0 && (
        <div className="progress-block">
          <div
            className="progress-track"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={total}
            aria-valuenow={completed}
            aria-label="Completed agent stages"
          >
            <div className="progress-fill" style={{ width: `${percent}%` }} />
          </div>
          <p className="hint">
            {workflow
              ? workflow.status === 'running'
                ? `${completed} of ${total} stages completed; the workflow is still running.`
                : `${completed} of ${total} stages completed.`
              : `${total} planned stages; stage results appear as the workflow runs.`}
          </p>
        </div>
      )}

      {workflow ? (
        <>
          <p className="muted">
            Review rounds: {workflow.review_rounds}. Plan revision: {workflow.plan_revision}.
          </p>
          <FindingList findings={workflow.blocking_findings} />
          <ol className="stage-list">
            {workflow.stages.map((stage, index) => (
              <li key={`${stage.agent_id}-${stage.order}-${index}`} className="stage">
                <div className="stage-head">
                  <span className="stage-order">#{stage.order}</span>
                  <strong>{stage.agent_id}</strong>
                  <StatusBadge label={stage.status} tone={stageTone(stage.status)} />
                  {stage.tests_passed !== null && (
                    <StatusBadge
                      label={`tests ${stage.tests_passed ? 'passed' : 'failed'}`}
                      tone={stage.tests_passed ? 'ok' : 'error'}
                    />
                  )}
                  {stage.review_verdict && (
                    <StatusBadge
                      label={`review ${stage.review_verdict}`}
                      tone={stage.review_verdict === 'approved' ? 'ok' : 'warn'}
                    />
                  )}
                  {stage.review_round !== null && (
                    <span className="hint">review round {stage.review_round}</span>
                  )}
                </div>
                <p>
                  {stage.summary ||
                    (stage.status === 'running'
                      ? 'Agent is running…'
                      : 'No concise summary was recorded.')}
                </p>
                {stage.errors.length > 0 && (
                  <Notice kind="error">{stage.errors.join('; ')}</Notice>
                )}
                {stage.report_markdown && (
                  <details>
                    <summary>Agent report</summary>
                    <pre className="report">{stage.report_markdown}</pre>
                  </details>
                )}
                {Object.keys(stage.structured_result).length > 0 && (
                  <details>
                    <summary>Structured result</summary>
                    <pre className="json">{jsonText(stage.structured_result)}</pre>
                  </details>
                )}
              </li>
            ))}
          </ol>
          {workflow.error && (
            <Notice kind="error">
              {workflow.error.message ?? workflow.error.code ?? 'The workflow failed.'}
            </Notice>
          )}
        </>
      ) : plannedAgents.length > 0 ? (
        <ol className="stage-list planned">
          {plannedAgents.map((agent) => (
            <li key={agent.agent_id} className="stage">
              <div className="stage-head">
                <span className="stage-order">#{agent.order}</span>
                <strong>{agent.agent_id}</strong>
                <StatusBadge label="pending" />
              </div>
              <p className="hint">
                {agent.outputs && agent.outputs.length > 0
                  ? `Outputs: ${agent.outputs.map((output) => output.name).join(', ')}`
                  : 'No outputs declared.'}
              </p>
            </li>
          ))}
        </ol>
      ) : (
        <p className="muted">
          {execution.status === 'Running'
            ? 'No Execution Plan is available yet.'
            : 'No Execution Plan or workflow result is available for this Execution.'}
        </p>
      )}
    </section>
  )
}
