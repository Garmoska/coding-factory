import { vi } from 'vitest'

export interface StubResult {
  status?: number
  body?: unknown
}

export type StubHandler = (url: URL, init: RequestInit) => StubResult | Promise<StubResult>

export interface RecordedCall {
  method: string
  path: string
  search: string
  headers: Record<string, string>
  body: unknown
}

function headerRecord(headers: HeadersInit | undefined): Record<string, string> {
  const result: Record<string, string> = {}
  if (!headers) {
    return result
  }
  if (typeof Headers !== 'undefined' && headers instanceof Headers) {
    headers.forEach((value, key) => {
      result[key.toLowerCase()] = value
    })
    return result
  }
  if (Array.isArray(headers)) {
    for (const [key, value] of headers) {
      result[key.toLowerCase()] = value
    }
    return result
  }
  for (const [key, value] of Object.entries(headers)) {
    result[key.toLowerCase()] = value
  }
  return result
}

/**
 * Install a fetch stub for the API client. Routes are keyed by
 * "METHOD /path" or "METHOD /path?query". A route may also be keyed by path
 * alone for convenience.
 */
export function installStubFetch(
  routes: Record<string, StubHandler>,
  fallback?: StubHandler,
): RecordedCall[] {
  const calls: RecordedCall[] = []

  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = init ?? {}
    const url = new URL(String(input), 'http://localhost')
    const method = (request.method ?? 'GET').toUpperCase()
    let body: unknown = null
    if (typeof request.body === 'string') {
      try {
        body = JSON.parse(request.body)
      } catch {
        body = request.body
      }
    }
    calls.push({
      method,
      path: url.pathname,
      search: url.search,
      headers: headerRecord(request.headers),
      body,
    })

    const handler =
      routes[`${method} ${url.pathname}${url.search}`] ??
      routes[`${method} ${url.pathname}`] ??
      routes[url.pathname] ??
      fallback

    if (!handler) {
      throw new Error(`Unhandled request: ${method} ${url.pathname}${url.search}`)
    }

    const result = await handler(url, request)
    const status = result.status ?? 200
    const text = result.body === undefined ? '' : JSON.stringify(result.body)
    return {
      ok: status >= 200 && status < 300,
      status,
      text: async () => text,
      json: async () => result.body,
    } as unknown as Response
  })

  vi.stubGlobal('fetch', mock)
  return calls
}
