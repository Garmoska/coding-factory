import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiClient } from './client'

function jsonResponse(body: unknown, status = 200): Response {
  const text = JSON.stringify(body)
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => text,
    json: async () => body,
  } as unknown as Response
}

function pendingFetch(init?: RequestInit): Promise<Response> {
  return new Promise<Response>((_resolve, reject) => {
    const signal = init?.signal
    const abort = () => reject(Object.assign(new Error('Aborted'), { name: 'AbortError' }))
    if (!signal) {
      return
    }
    if (signal.aborted) {
      abort()
      return
    }
    signal.addEventListener('abort', abort, { once: true })
  })
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('ApiClient request timeouts', () => {
  it('aborts a hanging GET and reports network_timeout', async () => {
    vi.stubGlobal('fetch', (_input: RequestInfo | URL, init?: RequestInit) => pendingFetch(init))
    const client = new ApiClient({ getTimeoutMs: 20 })

    await expect(client.readiness()).rejects.toMatchObject({
      code: 'network_timeout',
      status: 0,
    })
  })

  it('does not apply the GET timeout to POST requests', async () => {
    vi.stubGlobal(
      'fetch',
      () =>
        new Promise<Response>((resolve) => {
          setTimeout(
            () => resolve(jsonResponse({ authorization_url: 'https://example.test' })),
            40,
          )
        }),
    )
    const client = new ApiClient({ getTimeoutMs: 10 })

    await expect(client.connectGitHub()).resolves.toEqual({
      authorization_url: 'https://example.test',
    })
  })

  it('keeps caller aborts distinct from timeouts', async () => {
    vi.stubGlobal('fetch', (_input: RequestInfo | URL, init?: RequestInit) => pendingFetch(init))
    const client = new ApiClient({ getTimeoutMs: 1_000 })
    const controller = new AbortController()

    const request = client.readiness(controller.signal)
    controller.abort()

    await expect(request).rejects.toMatchObject({ name: 'AbortError' })
  })
})
