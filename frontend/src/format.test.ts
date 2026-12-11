import { describe, expect, it } from 'vitest'

import { issueDisplayTitle } from './format'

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
