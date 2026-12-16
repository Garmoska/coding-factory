/**
 * Browser-local draft for the launch form.
 *
 * The draft is a convenience cache only: it is never sent to the backend and
 * contains no credentials. It is stored in `localStorage` (not a cookie)
 * because the value is larger than a cookie should be, is purely per-browser,
 * and does not need to travel with every request.
 */

import type { RepositoryItem } from '../../api/client'

export const LAUNCH_DRAFT_VERSION = 1

export interface LaunchDraftRepository {
  owner: string
  name: string
  full_name: string | null
  default_branch: string | null
  private: boolean | null
  url: string | null
}

export interface LaunchDraft {
  version: number
  repository: LaunchDraftRepository | null
  jiraProject: string
  issueKey: string
  sourceBranch: string
}

export function emptyLaunchDraft(): LaunchDraft {
  return {
    version: LAUNCH_DRAFT_VERSION,
    repository: null,
    jiraProject: '',
    issueKey: '',
    sourceBranch: '',
  }
}

export function launchDraftKey(userKey: string): string {
  return `code-factory:launch:v${LAUNCH_DRAFT_VERSION}:${userKey}`
}

function storage(): Storage | null {
  try {
    if (typeof window === 'undefined') {
      return null
    }
    return window.localStorage ?? null
  } catch {
    // Access can throw when storage is blocked by the browser.
    return null
  }
}

function stringValue(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function optionalString(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null
}

function optionalBoolean(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null
}

function parseRepository(value: unknown): LaunchDraftRepository | null {
  if (!value || typeof value !== 'object') {
    return null
  }
  const record = value as Record<string, unknown>
  const owner = stringValue(record.owner).trim()
  const name = stringValue(record.name).trim()
  if (!owner || !name) {
    return null
  }
  return {
    owner,
    name,
    full_name: optionalString(record.full_name),
    default_branch: optionalString(record.default_branch),
    private: optionalBoolean(record.private),
    url: optionalString(record.url),
  }
}

/** Load this user's draft, returning null when absent or malformed. */
export function loadLaunchDraft(userKey: string): LaunchDraft | null {
  const store = storage()
  if (!store) {
    return null
  }
  let raw: string | null
  try {
    raw = store.getItem(launchDraftKey(userKey))
  } catch {
    return null
  }
  if (!raw) {
    return null
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return null
  }
  if (!parsed || typeof parsed !== 'object') {
    return null
  }
  const record = parsed as Record<string, unknown>
  if (record.version !== LAUNCH_DRAFT_VERSION) {
    return null
  }
  return {
    version: LAUNCH_DRAFT_VERSION,
    repository: parseRepository(record.repository),
    jiraProject: stringValue(record.jiraProject),
    issueKey: stringValue(record.issueKey),
    sourceBranch: stringValue(record.sourceBranch),
  }
}

/** Persist the draft; storage failures must never block the launch form. */
export function saveLaunchDraft(userKey: string, draft: LaunchDraft): void {
  const store = storage()
  if (!store) {
    return
  }
  try {
    store.setItem(
      launchDraftKey(userKey),
      JSON.stringify({ ...draft, version: LAUNCH_DRAFT_VERSION }),
    )
  } catch {
    // Quota exceeded or storage blocked: the draft is simply not cached.
  }
}

/** Rebuild a search-result repository from a saved draft. */
export function repositoryFromDraft(
  repository: LaunchDraftRepository | null,
): RepositoryItem | null {
  if (!repository || !repository.full_name) {
    return null
  }
  return {
    owner: repository.owner,
    name: repository.name,
    full_name: repository.full_name,
    default_branch: repository.default_branch,
    private: repository.private,
    url: repository.url,
  }
}
