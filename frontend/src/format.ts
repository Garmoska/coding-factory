/** Presentation helpers shared by the Phase 10 UI. */

import type {
  ExecutionRecord,
  GitPublicationView,
  JiraPublicationView,
  PublicationAttempt,
} from './api/client'

export type Tone = 'ok' | 'warn' | 'error' | 'info' | 'neutral'

/**
 * The short Jira title for display. Records created before the title field
 * existed stored the composed task text in `jira_issue_summary`; its first
 * paragraph is the Jira summary.
 */
export function issueDisplayTitle(record: {
  jira_issue_title?: string | null
  jira_issue_summary: string | null
}): string | null {
  if (record.jira_issue_title?.trim()) {
    return record.jira_issue_title.trim()
  }
  const summary = record.jira_issue_summary?.trim()
  if (!summary) {
    return null
  }
  return summary.split(/\r?\n\r?\n/, 1)[0].trim() || summary
}

const DATE_TIME = new Intl.DateTimeFormat(undefined, {
  dateStyle: 'medium',
  timeStyle: 'medium',
})

const DATE_ONLY = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' })

function parseDate(value: string | null | undefined): Date | null {
  if (!value) {
    return null
  }
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? null : parsed
}

export function formatDateTime(value: string | null | undefined): string {
  const parsed = parseDate(value)
  return parsed ? DATE_TIME.format(parsed) : '—'
}

export function formatDate(value: string | null | undefined): string {
  const parsed = parseDate(value)
  return parsed ? DATE_ONLY.format(parsed) : '—'
}

export function formatDuration(
  start: string | null | undefined,
  end: string | null | undefined,
): string {
  const from = parseDate(start)
  const to = parseDate(end)
  if (!from || !to || to.getTime() < from.getTime()) {
    return '—'
  }
  let seconds = Math.round((to.getTime() - from.getTime()) / 1000)
  const hours = Math.floor(seconds / 3600)
  seconds -= hours * 3600
  const minutes = Math.floor(seconds / 60)
  seconds -= minutes * 60
  if (hours > 0) {
    return `${hours}h ${minutes}m`
  }
  if (minutes > 0) {
    return `${minutes}m ${seconds}s`
  }
  return `${seconds}s`
}

export function shortSha(value: string | null | undefined): string {
  if (!value) {
    return '—'
  }
  return value.length > 12 ? value.slice(0, 12) : value
}

export function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined) {
    return '—'
  }
  if (value < 1024) {
    return `${value} B`
  }
  return `${(value / 1024).toFixed(1)} KiB`
}

export function executionTone(status: string): Tone {
  switch (status) {
    case 'Running':
      return 'info'
    case 'Completed':
      return 'ok'
    case 'Failed':
      return 'error'
    case 'Cancelled':
      return 'warn'
    case 'Interrupted':
      return 'neutral'
    default:
      return 'neutral'
  }
}

export function publicationTone(status: string | null | undefined): Tone {
  switch (status) {
    case 'published':
    case 'succeeded':
    case 'applied':
      return 'ok'
    case 'pending':
    case 'running':
      return 'info'
    case 'partial':
    case 'unavailable':
      return 'warn'
    case 'failed':
      return 'error'
    default:
      return 'neutral'
  }
}

export function stageTone(status: string): Tone {
  switch (status) {
    case 'completed':
      return 'ok'
    case 'failed':
      return 'error'
    case 'running':
    case 'in_progress':
      return 'info'
    case 'cancelled':
      return 'warn'
    default:
      return 'neutral'
  }
}

export function integrationTone(status: string): Tone {
  switch (status) {
    case 'connected':
    case 'configured':
    case 'ok':
      return 'ok'
    case 'not_connected':
    case 'not_configured':
    case 'unknown':
      return 'warn'
    case 'reauth_required':
    case 'unavailable':
    case 'failed':
    case 'not_ready':
      return 'error'
    default:
      return 'neutral'
  }
}

export function initTone(status: string | null | undefined): Tone {
  switch (status) {
    case 'completed':
      return 'ok'
    case 'running':
      return 'info'
    case 'failed':
      return 'error'
    case 'cancelled':
      return 'warn'
    default:
      return 'neutral'
  }
}

const PHASE_LABELS: Record<string, string> = {
  provisioning: 'Provisioning Workspace',
  branch_selected: 'Branch selected',
  workspace_ready: 'Workspace ready',
  init: 'Repository INIT',
  ticket_execution_ready: 'Ticket Execution ready',
  planning: 'Planning',
  plan_ready: 'Plan ready',
  agent_workflow: 'Agent workflow',
  awaiting_configuration: 'Awaiting configuration',
  publishing_git: 'Publishing Git commit',
  git_published: 'Git published',
  publishing_jira: 'Publishing Jira update',
  completed: 'Completed',
}

export function phaseLabel(phase: string | null | undefined): string {
  if (!phase) {
    return 'Not started'
  }
  const known = PHASE_LABELS[phase]
  if (known) {
    return known
  }
  return phase.replaceAll('_', ' ').replace(/^./, (character) => character.toUpperCase())
}

export function attemptCount(value: { attempts?: PublicationAttempt[] | number } | null): number {
  if (!value) {
    return 0
  }
  if (Array.isArray(value.attempts)) {
    return value.attempts.length
  }
  return typeof value.attempts === 'number' ? value.attempts : 0
}

export function attemptsOf(
  value: { attempts?: PublicationAttempt[] | number } | null | undefined,
): PublicationAttempt[] {
  return Array.isArray(value?.attempts) ? value.attempts : []
}

export function retryDelay(previous: PublicationAttempt, next: PublicationAttempt): string | null {
  const finished = parseDate(previous.finished_at)
  const started = parseDate(next.started_at)
  if (!finished || !started) {
    return null
  }
  const milliseconds = started.getTime() - finished.getTime()
  if (milliseconds < 0) {
    return null
  }
  if (milliseconds < 1000) {
    return `${milliseconds} ms`
  }
  return `${(milliseconds / 1000).toFixed(1)} s`
}

export interface ExecutionAttempt {
  record: ExecutionRecord
  attempt: number
}

export interface ExecutionGroup {
  issueKey: string
  summary: string | null
  latestAt: string
  attempts: ExecutionAttempt[]
}

/**
 * Group executions by Jira ticket. Attempts are numbered in creation order
 * (Attempt 1 is the first attempt) and displayed newest first.
 */
export function groupExecutions(executions: ExecutionRecord[]): ExecutionGroup[] {
  const groups = new Map<string, ExecutionRecord[]>()
  for (const execution of executions) {
    const existing = groups.get(execution.jira_issue_key)
    if (existing) {
      existing.push(execution)
    } else {
      groups.set(execution.jira_issue_key, [execution])
    }
  }

  const result: ExecutionGroup[] = []
  for (const [issueKey, records] of groups) {
    const ascending = [...records].sort((left, right) =>
      left.created_at.localeCompare(right.created_at),
    )
    const latest = ascending[ascending.length - 1]
    result.push({
      issueKey,
      summary: issueDisplayTitle(latest),
      latestAt: latest.created_at,
      attempts: ascending
        .map((record, index) => ({ record, attempt: index + 1 }))
        .reverse(),
    })
  }
  return result.sort((left, right) => right.latestAt.localeCompare(left.latestAt))
}

export function jiraRetryable(
  execution: ExecutionRecord | null,
  git: GitPublicationView | null,
  jira: JiraPublicationView | null,
): boolean {
  if (!execution || execution.status === 'Running') {
    return false
  }
  if (git?.status !== 'published') {
    return false
  }
  return (
    jira?.status === 'failed' ||
    jira?.status === 'partial' ||
    (jira?.status === 'succeeded' &&
      jira.comment_posted === true &&
      jira.transition_status === 'unavailable')
  )
}

export function jsonText(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2) ?? 'null'
  } catch {
    return String(value)
  }
}
