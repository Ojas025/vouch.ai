import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, request } from './http'

afterEach(() => {
  vi.unstubAllGlobals()
})

function respond(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('request', () => {
  it('prefixes the configured API base and returns parsed JSON', async () => {
    const fetchMock = vi.fn().mockResolvedValue(respond({ ok: true }))
    vi.stubGlobal('fetch', fetchMock)

    const body = await request<{ ok: boolean }>('/v1/ping')

    expect(body).toEqual({ ok: true })
    expect(fetchMock).toHaveBeenCalledWith('/v1/ping', expect.anything())
  })

  it('passes method, headers and body through untouched', async () => {
    const fetchMock = vi.fn().mockResolvedValue(respond({ ok: true }))
    vi.stubGlobal('fetch', fetchMock)

    await request('/v1/investigate', { method: 'POST', body: 'form-data' })

    const [, init] = fetchMock.mock.calls[0]
    expect(init.method).toBe('POST')
    expect(init.body).toBe('form-data')
  })

  it('carries a string detail from the server into the thrown ApiError', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(respond({ detail: 'File too large' }, 422)))

    const error = await request('/v1/investigate', { method: 'POST' }).catch((e: unknown) => e)

    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).message).toBe('File too large')
    expect((error as ApiError).status).toBe(422)
  })

  it('joins FastAPI field errors into one readable message', async () => {
    const detail = [
      { loc: ['body', 'message'], msg: 'Field required', type: 'value_error.missing' },
      { loc: ['body', 'attachments'], msg: 'Too many items', type: 'too_long' },
    ]
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(respond({ detail }, 422)))

    const error = await request('/v1/investigate', { method: 'POST' }).catch((e: unknown) => e)

    expect((error as ApiError).message).toBe('Field required; Too many items')
  })

  it('falls back to a readable message when the server sends no detail', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 500 })))

    const error = await request('/v1/investigate', { method: 'POST' }).catch((e: unknown) => e)

    expect((error as ApiError).message).toBe('Request could not be completed.')
    expect((error as ApiError).status).toBe(500)
  })

  it('reports a network failure as an ApiError rather than throwing raw', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))

    const error = await request('/v1/ping').catch((e: unknown) => e)

    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).status).toBe(0)
    expect((error as ApiError).message).toBe('Could not reach the server.')
  })
})
