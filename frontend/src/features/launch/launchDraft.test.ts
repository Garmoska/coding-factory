import { beforeEach, describe, expect, it } from 'vitest'

import {
  LAUNCH_DRAFT_VERSION,
  emptyLaunchDraft,
  launchDraftKey,
  loadLaunchDraft,
  repositoryFromDraft,
  saveLaunchDraft,
} from './launchDraft'

beforeEach(() => {
  window.localStorage.clear()
})

describe('launch draft storage', () => {
  it('round-trips a draft', () => {
    const draft = {
      version: LAUNCH_DRAFT_VERSION,
      repository: {
        owner: 'org',
        name: 'repo',
        full_name: 'org/repo',
        default_branch: 'main',
        private: false,
        url: 'https://github.com/org/repo',
      },
      jiraProject: 'ABC',
      issueKey: 'ABC-7',
      sourceBranch: 'develop',
    }

    saveLaunchDraft('local-user', draft)
    expect(loadLaunchDraft('local-user')).toEqual(draft)
    expect(repositoryFromDraft(draft.repository)).toMatchObject({
      full_name: 'org/repo',
      default_branch: 'main',
    })
  })

  it('scopes drafts per user', () => {
    saveLaunchDraft('user-one', { ...emptyLaunchDraft(), issueKey: 'ONE-1' })
    saveLaunchDraft('user-two', { ...emptyLaunchDraft(), issueKey: 'TWO-2' })

    expect(loadLaunchDraft('user-one')?.issueKey).toBe('ONE-1')
    expect(loadLaunchDraft('user-two')?.issueKey).toBe('TWO-2')
  })

  it('returns null for malformed or unknown-version data', () => {
    window.localStorage.setItem(launchDraftKey('local-user'), '{not json')
    expect(loadLaunchDraft('local-user')).toBeNull()

    window.localStorage.setItem(
      launchDraftKey('local-user'),
      JSON.stringify({ version: 999, issueKey: 'OLD-1' }),
    )
    expect(loadLaunchDraft('local-user')).toBeNull()
  })

  it('drops an incomplete repository instead of restoring a broken value', () => {
    window.localStorage.setItem(
      launchDraftKey('local-user'),
      JSON.stringify({
        version: LAUNCH_DRAFT_VERSION,
        repository: { owner: '', name: 'repo' },
        jiraProject: 'ABC',
        issueKey: '',
        sourceBranch: '',
      }),
    )

    const draft = loadLaunchDraft('local-user')
    expect(draft?.repository).toBeNull()
    expect(draft?.jiraProject).toBe('ABC')
  })
})
