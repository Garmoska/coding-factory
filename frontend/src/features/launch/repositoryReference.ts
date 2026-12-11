const COMPONENT = /^[A-Za-z0-9._-]{1,100}$/

export interface RepositoryReference {
  owner: string
  name: string
}

function fromSegments(ownerRaw: string, nameRaw: string): RepositoryReference | null {
  const owner = ownerRaw.trim()
  let name = nameRaw.trim()
  if (!COMPONENT.test(owner)) {
    return null
  }
  if (name.toLowerCase().endsWith('.git')) {
    name = name.slice(0, -4)
  }
  if (!COMPONENT.test(name)) {
    return null
  }
  return { owner, name }
}

function fromPath(pathname: string): RepositoryReference | null {
  const segments = pathname.split('/').filter(Boolean)
  if (segments.length < 2) {
    return null
  }
  // A pasted file or tree link still names the repository in its first two
  // segments; the rest of the path is not part of the repository reference.
  return fromSegments(segments[0], segments[1])
}

/**
 * Parse a GitHub repository reference as "owner/name", a github.com URL (with
 * or without scheme, optionally with .git, trailing slash, query, or fragment),
 * or an SSH remote.
 *
 * Returns null when the value is not a complete GitHub repository reference so
 * callers can keep the plain owner/name inputs untouched.
 */
export function parseRepositoryReference(raw: string): RepositoryReference | null {
  const value = raw.trim()
  if (!value) {
    return null
  }

  const ssh = /^git@github\.com:([^/]+)\/([^/]+?)(?:\.git)?\/?$/i.exec(value)
  if (ssh) {
    return fromSegments(ssh[1], ssh[2])
  }

  const hasScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(value)
  const bareGitHubHost = /^(?:www\.)?github\.com\//i.test(value)
  if (hasScheme || bareGitHubHost) {
    let url: URL
    try {
      url = new URL(hasScheme ? value : `https://${value}`)
    } catch {
      return null
    }
    const host = url.hostname.toLowerCase()
    if (host !== 'github.com' && host !== 'www.github.com') {
      return null
    }
    return fromPath(url.pathname)
  }

  if (value.includes('/')) {
    const segments = value.split('/').filter(Boolean)
    if (segments.length !== 2) {
      return null
    }
    return fromSegments(segments[0], segments[1])
  }

  return null
}
