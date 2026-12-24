import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  ALLOWED_ATTACHMENT_TYPES,
  MAX_ATTACHMENT_BYTES,
  MAX_ATTACHMENTS,
  createEventId,
  submitInvestigation,
  validateAttachments,
} from './investigate'
import { ApiError } from './http'

afterEach(() => {
  vi.unstubAllGlobals()
})

function candidate(name: string, type: string, size = 1024) {
  return { name, type, size }
}

function pdf(name = 'notice.pdf', size = 1024) {
  return candidate(name, 'application/pdf', size)
}

function realFile(name: string, type: string) {
  return new File([new Uint8Array(16)], name, { type })
}

describe('validateAttachments', () => {
  it('accepts the four supported modalities', () => {
    const files = [
      pdf(),
      candidate('shot.png', 'image/png'),
      candidate('shot.jpg', 'image/jpeg'),
      candidate('app.apk', 'application/vnd.android.package-archive'),
    ]

    const { accepted, issues } = validateAttachments(files)

    expect(issues).toEqual([])
    expect(accepted).toHaveLength(4)
  })

  it('rejects DOCX and other unsupported types', () => {
    const { accepted, issues } = validateAttachments([
      candidate('report.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
      candidate('notes.txt', 'text/plain'),
    ])

    expect(accepted).toHaveLength(0)
    expect(issues).toHaveLength(2)
    expect(issues[0].reason).toContain('not supported')
  })

  it('rejects a file with an empty mime type', () => {
    const { accepted, issues } = validateAttachments([candidate('mystery', '')])

    expect(accepted).toHaveLength(0)
    expect(issues[0].reason).toContain('not supported')
  })

  it('rejects more than five attachments', () => {
    const files = Array.from({ length: 6 }, (_, i) => pdf(`f${i}.pdf`))

    const { accepted, issues } = validateAttachments(files)

    expect(accepted).toHaveLength(0)
    expect(issues.some((i) => i.reason.includes('5'))).toBe(true)
  })

  it('rejects an attachment over the size limit', () => {
    const { accepted, issues } = validateAttachments([pdf('big.pdf', MAX_ATTACHMENT_BYTES + 1)])

    expect(accepted).toHaveLength(0)
    expect(issues[0].reason).toContain('too large')
  })

  it('exports the allowlist the server enforces', () => {
    expect(ALLOWED_ATTACHMENT_TYPES).toEqual([
      'application/pdf',
      'image/png',
      'image/jpeg',
      'application/vnd.android.package-archive',
    ])
    expect(MAX_ATTACHMENTS).toBe(5)
    expect(MAX_ATTACHMENT_BYTES).toBe(25 * 1024 * 1024)
  })
})

describe('createEventId', () => {
  it('produces a unique identifier for each submission', () => {
    expect(createEventId()).not.toBe(createEventId())
    expect(createEventId().length).toBeGreaterThan(8)
  })
})

describe('submitInvestigation', () => {
  it('sends event_id, message and repeated attachments as multipart form data', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ ok: true, submission_id: 'sub-1', is_duplicate: false }), {
        status: 202,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const files = [realFile('notice.pdf', 'application/pdf'), realFile('shot.png', 'image/png')]
    const result = await submitInvestigation({ eventId: 'evt-1', message: 'inspect this', files })

    expect(result).toEqual({ ok: true, submission_id: 'sub-1', is_duplicate: false })

    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/v1/investigate')
    expect(init.method).toBe('POST')
    expect(init.body).toBeInstanceOf(FormData)

    const form = init.body as FormData
    expect(form.get('event_id')).toBe('evt-1')
    expect(form.get('message')).toBe('inspect this')
    expect(form.getAll('attachments')).toHaveLength(2)
    expect((form.getAll('attachments')[0] as File).name).toBe('notice.pdf')
    expect(form.get('event_id')).not.toBeNull()
    // no JSON content-type header: the browser must set the multipart boundary
    expect(init.headers).toBeUndefined()
  })

  it('refuses to submit unsupported files before touching the network', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      submitInvestigation({
        eventId: 'evt-2',
        message: 'inspect this',
        files: [candidate('report.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')],
      }),
    ).rejects.toBeInstanceOf(ApiError)

    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('refuses to submit more than five attachments', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    const files = Array.from({ length: 6 }, (_, i) => pdf(`f${i}.pdf`))

    await expect(
      submitInvestigation({ eventId: 'evt-3', message: 'inspect this', files }),
    ).rejects.toThrow('5')

    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('surfaces the server validation message when the API rejects the request', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ detail: 'not a PDF' }), {
          status: 422,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    )

    await expect(
      submitInvestigation({ eventId: 'evt-4', message: 'inspect this', files: [realFile('notice.pdf', 'application/pdf')] }),
    ).rejects.toThrow('not a PDF')
  })

  it('reports the duplicate-submission flag from the server', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ ok: true, submission_id: 'sub-9', is_duplicate: true }), {
          status: 202,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    )

    const result = await submitInvestigation({ eventId: 'evt-5', message: 'hi', files: [] })

    expect(result.is_duplicate).toBe(true)
    expect(result.submission_id).toBe('sub-9')
  })
})
