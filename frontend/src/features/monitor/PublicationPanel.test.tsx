import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { ExecutionRecord, PublicationResponse } from '../../api/client'
import { PublicationPanel } from './PublicationPanel'

afterEach(() => {
  cleanup()
})

const EXECUTION: ExecutionRecord = {
  execution_id: 'exec-1',
  owner: { user_key: 'local-user', provider: 'local' },
  jira_issue_key: 'ABC-1',
  repository: { owner: 'org', name: 'repo', clone_url: 'https://github.com/org/repo.git' },
  source_branch: 'feature/ABC-1',
  base_commit_sha: 'a'.repeat(40),
  status: 'Completed',
  phase: 'completed',
  created_at: '2026-01-01T10:00:00+00:00',
  started_at: '2026-01-01T10:00:01+00:00',
  finished_at: '2026-01-01T10:05:00+00:00',
  last_used_at: '2026-01-01T10:05:00+00:00',
  workspace_path: '/workspaces/exec-1',
  default_branch: 'main',
  task_branch: 'feature/ABC-1',
  base_branch: 'main',
  branch_created: false,
  init_id: 'init-1',
  init_status: 'completed',
  jira_issue_summary: 'Add the feature',
  plan_id: 'plan-1',
  plan_revision: 1,
  plan_status: 'valid',
  git_publication: null,
  jira_publication: null,
  error: null,
  diagnostics: [],
}

const PUBLICATION: PublicationResponse = {
  execution_id: 'exec-1',
  git: {
    status: 'published',
    branch: 'feature/ABC-1',
    base_commit_sha: 'a'.repeat(40),
    commit_sha: 'c'.repeat(40),
    remote_sha: 'c'.repeat(40),
    published_at: '2026-01-01T10:04:00+00:00',
    attempts: [
      {
        attempt: 1,
        outcome: 'succeeded',
        started_at: '2026-01-01T10:03:50+00:00',
        finished_at: '2026-01-01T10:04:00+00:00',
        error_code: null,
        message: null,
        remote_sha: 'c'.repeat(40),
      },
    ],
  },
  jira: {
    status: 'failed',
    mode: 'review',
    comment_posted: true,
    transition_status: 'unavailable',
    attempts: [
      {
        attempt: 1,
        outcome: 'transient_error',
        started_at: '2026-01-01T10:04:01+00:00',
        finished_at: '2026-01-01T10:04:02+00:00',
        error_code: 'upstream_error',
        message: null,
        remote_sha: null,
      },
      {
        attempt: 2,
        outcome: 'transient_error',
        started_at: '2026-01-01T10:04:04+00:00',
        finished_at: '2026-01-01T10:04:05+00:00',
        error_code: 'upstream_error',
        message: null,
        remote_sha: null,
      },
    ],
    next_action: 'retry',
    error: { code: 'jira_unavailable', message: 'Jira unavailable.' },
  },
}

describe('PublicationPanel', () => {
  it('shows Git and Jira separately with attempts, delays, and a safe retry', async () => {
    const user = userEvent.setup()
    const onRetryJira = vi.fn()

    render(
      <PublicationPanel
        execution={EXECUTION}
        publication={PUBLICATION}
        retrying={false}
        error={null}
        onRetryJira={onRetryJira}
      />,
    )

    expect(screen.getByText('Git publication: published')).toBeInTheDocument()
    expect(screen.getByText('Jira publication: failed')).toBeInTheDocument()
    expect(screen.getAllByText(/Attempt 1/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/Attempt 2/).length).toBeGreaterThan(0)
    expect(screen.getByText(/retried after/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Retry Jira publication' }))
    expect(onRetryJira).toHaveBeenCalledTimes(1)
  })

  it('does not offer a Jira retry when Git publication has not succeeded', () => {
    render(
      <PublicationPanel
        execution={EXECUTION}
        publication={{
          execution_id: 'exec-1',
          git: { status: 'failed', error: { code: 'push_failed', message: 'Push failed.' } },
          jira: PUBLICATION.jira,
        }}
        retrying={false}
        error={null}
        onRetryJira={() => undefined}
      />,
    )

    expect(screen.getByText('Git publication: failed')).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: 'Retry Jira publication' }),
    ).not.toBeInTheDocument()
  })
})
