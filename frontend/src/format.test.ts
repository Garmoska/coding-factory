import { describe, expect, it } from 'vitest'

import { issueDisplayTitle, jiraRetryable } from './format'

describe('issueDisplayTitle', () => {
  it('prefers the stored Jira title', () => {
    expect(
      issueDisplayTitle({
        jira_issue_title: 'Implement Addition Operation',
        jira_issue_summary: 'Implement Addition Operation\n\nIssue type: Task\n\nLong description.',
      }),
    ).toBe('Implement Addition Operation')
  })

  it('falls back to the first paragraph of a legacy composed summary', () => {
    expect(
      issueDisplayTitle({
        jira_issue_summary: 'Implement Addition Operation\n\nIssue type: Task\n\nLong description.',
      }),
    ).toBe('Implement Addition Operation')
  })

  it('returns the whole short summary when it has no paragraphs', () => {
    expect(issueDisplayTitle({ jira_issue_summary: 'Fix login' })).toBe('Fix login')
  })

  it('returns null when there is no text', () => {
    expect(issueDisplayTitle({ jira_issue_summary: null })).toBeNull()
  })
})

describe('jiraRetryable', () => {
  const completed = { status: 'Completed' } as Parameters<typeof jiraRetryable>[0]
  const published = { status: 'published' } as Parameters<typeof jiraRetryable>[1]

  it('allows retrying a posted comment with an unavailable transition', () => {
    expect(
      jiraRetryable(completed, published, {
        status: 'succeeded',
        comment_posted: true,
        transition_status: 'unavailable',
      }),
    ).toBe(true)
  })

  it('does not retry a successful Jira publication with an applied transition', () => {
    expect(
      jiraRetryable(completed, published, {
        status: 'succeeded',
        comment_posted: true,
        transition_status: 'applied',
      }),
    ).toBe(false)
  })
})
