import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { IssueResponse, ReadinessResponse } from '../../api/client'
import { LaunchPanel } from './LaunchPanel'

const READINESS: ReadinessResponse = {
  status: 'ready',
  checks: { storage: { status: 'ok' } },
  identity: { mode: 'local', status: 'ok' },
  integrations: {
    atlassian: { status: 'configured' },
    github: { status: 'configured' },
    llm: { status: 'ok', reason: null, checked_at: '2026-01-01T00:00:00+00:00' },
  },
  execution_launch: { status: 'enabled', reason: null },
}

function renderPanel(options: { onLoadIssue?: (key: string) => Promise<IssueResponse> } = {}) {
  const onLaunch = vi.fn().mockResolvedValue(undefined)
  const onLoadIssue = options.onLoadIssue ?? vi.fn()
  render(
    <LaunchPanel
      worker={{ status: 'idle' }}
      readiness={READINESS}
      launching={false}
      onLaunch={onLaunch}
      onLoadIssue={onLoadIssue}
      onSearchRepositories={vi.fn().mockResolvedValue([])}
    />,
  )
  return { onLaunch, onLoadIssue }
}

afterEach(() => {
  cleanup()
})

describe('LaunchPanel repository link', () => {
  it('parses a pasted GitHub URL into owner and name', async () => {
    const user = userEvent.setup()
    renderPanel()

    const nameInput = screen.getByLabelText('Repository name')
    await user.click(nameInput)
    await user.paste('https://github.com/Garmoska/coding-factory-calculator')

    expect(screen.getByLabelText('Repository owner')).toHaveValue('Garmoska')
    expect(nameInput).toHaveValue('coding-factory-calculator')
    expect(
      screen.getByText('Using Garmoska/coding-factory-calculator from the pasted link.'),
    ).toBeInTheDocument()
  })

  it('parses a typed GitHub URL when the field loses focus', async () => {
    const user = userEvent.setup()
    renderPanel()

    const nameInput = screen.getByLabelText('Repository name')
    await user.type(nameInput, 'https://github.com/org/repo')
    await user.tab()

    expect(screen.getByLabelText('Repository owner')).toHaveValue('org')
    expect(nameInput).toHaveValue('repo')
  })

  it('ignores a non-GitHub URL and keeps the typed value', async () => {
    const user = userEvent.setup()
    renderPanel()

    const nameInput = screen.getByLabelText('Repository name')
    await user.click(nameInput)
    await user.paste('https://gitlab.com/org/repo')

    expect(nameInput).toHaveValue('https://gitlab.com/org/repo')
    expect(screen.getByLabelText('Repository owner')).toHaveValue('')
    expect(screen.queryByText(/from the pasted link/)).not.toBeInTheDocument()
  })

  it('launches with the parsed owner and name', async () => {
    const user = userEvent.setup()
    const { onLaunch } = renderPanel()

    await user.type(screen.getByLabelText('Jira issue key'), 'CALC-5')
    const nameInput = screen.getByLabelText('Repository name')
    await user.click(nameInput)
    await user.paste('https://github.com/Garmoska/coding-factory-calculator')
    await user.click(screen.getByRole('button', { name: 'Launch execution' }))

    await waitFor(() => expect(onLaunch).toHaveBeenCalledTimes(1))
    expect(onLaunch).toHaveBeenCalledWith({
      jira_issue_key: 'CALC-5',
      repository: { owner: 'Garmoska', name: 'coding-factory-calculator' },
      source_branch: null,
    })
  })
})
