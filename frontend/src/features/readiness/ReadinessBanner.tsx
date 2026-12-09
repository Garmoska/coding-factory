import type { ReadinessResponse } from '../../api/client'
import { Notice } from '../../components/Notice'
import { StatusBadge } from '../../components/StatusBadge'
import { integrationTone } from '../../format'

export function ReadinessBanner({
  readiness,
  loading,
  error,
}: {
  readiness: ReadinessResponse | null
  loading: boolean
  error: string | null
}) {
  if (error) {
    return <Notice kind="error">Readiness check failed: {error}</Notice>
  }
  if (!readiness) {
    return (
      <div className="readiness-line" role="status">
        {loading ? 'Checking system readiness…' : 'System readiness is unknown.'}
      </div>
    )
  }

  const llm = readiness.integrations.llm
  const launch = readiness.execution_launch
  const healthy = readiness.status === 'ready' && launch.status === 'enabled'

  if (healthy) {
    return (
      <div className="readiness-line" role="status">
        <StatusBadge label={`LLM: ${llm.status}`} tone={integrationTone(llm.status)} />
        <span>System ready. New Executions are enabled.</span>
      </div>
    )
  }

  const failedChecks = Object.entries(readiness.checks)
    .filter(([, check]) => check.status !== 'ok')
    .map(([name, check]) => `${name}: ${check.status}`)

  return (
    <Notice kind="warning">
      <strong>
        {readiness.status === 'not_ready'
          ? 'The backend is not ready.'
          : 'New Executions are disabled.'}
      </strong>{' '}
      {launch.reason ?? llm.reason ?? 'The LLM capability check has not passed.'}{' '}
      Execution History and Settings remain available. LLM status:{' '}
      <strong>{llm.status}</strong>
      {failedChecks.length > 0 ? ` (${failedChecks.join('; ')})` : ''}.
    </Notice>
  )
}
