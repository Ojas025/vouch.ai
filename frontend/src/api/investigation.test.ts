import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  TERMINAL_STATUSES,
  getInvestigation,
  isTerminalStatus,
  pollUntilTerminal,
  readSynthesis,
} from './investigation'

afterEach(() => {
  vi.unstubAllGlobals()
})

function respond(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('isTerminalStatus', () => {
  it('treats completed, dead and failed as terminal', () => {
    expect(isTerminalStatus('completed')).toBe(true)
    expect(isTerminalStatus('dead')).toBe(true)
    expect(isTerminalStatus('failed')).toBe(true)
  })

  it('keeps received, processing and retry non-terminal', () => {
    expect(isTerminalStatus('received')).toBe(false)
    expect(isTerminalStatus('processing')).toBe(false)
    expect(isTerminalStatus('retry')).toBe(false)
    expect(isTerminalStatus('queued')).toBe(false)
  })

  it('exports the terminal set it uses', () => {
    expect([...TERMINAL_STATUSES].sort()).toEqual(['completed', 'dead', 'failed'])
  })
})

describe('getInvestigation', () => {
  it('returns the submission status payload', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        respond({
          submission_id: 'sub-1',
          investigation_id: 'inv-1',
          status: 'processing',
          result: null,
        }),
      ),
    )

    const status = await getInvestigation('sub-1')

    expect(status.status).toBe('processing')
    expect(status.result).toBeNull()
    expect(fetch).toHaveBeenCalledWith('/v1/investigations/sub-1', expect.anything())
  })

  it('passes an abort signal through to fetch', async () => {
    const fetchMock = vi.fn().mockResolvedValue(respond({ submission_id: 'sub-1', status: 'received' }))
    vi.stubGlobal('fetch', fetchMock)
    const controller = new AbortController()

    await getInvestigation('sub-1', controller.signal)

    expect(fetchMock.mock.calls[0][1].signal).toBe(controller.signal)
  })
})

describe('pollUntilTerminal', () => {
  it('polls until a terminal status and reports every tick', async () => {
    const statuses = ['received', 'processing', 'completed']
    let call = 0
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() => {
        const status = statuses[Math.min(call, statuses.length - 1)]
        call += 1
        return Promise.resolve(
          respond({ submission_id: 'sub-1', investigation_id: 'inv-1', status, result: null }),
        )
      }),
    )
    const onStatus = vi.fn()

    const final = await pollUntilTerminal('sub-1', { onStatus, intervalMs: 0 })

    expect(final.status).toBe('completed')
    expect(onStatus).toHaveBeenCalledTimes(3)
    expect(fetch).toHaveBeenCalledTimes(3)
  })

  it('stops immediately when the first status is already terminal', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(respond({ submission_id: 'sub-1', status: 'dead' })),
    )
    const onStatus = vi.fn()

    const final = await pollUntilTerminal('sub-1', { onStatus, intervalMs: 0 })

    expect(final.status).toBe('dead')
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(onStatus).toHaveBeenCalledTimes(1)
  })

  it('stops polling once the caller aborts', async () => {
    const controller = new AbortController()
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() => {
        controller.abort()
        return Promise.resolve(respond({ submission_id: 'sub-1', status: 'processing' }))
      }),
    )

    await expect(
      pollUntilTerminal('sub-1', { signal: controller.signal, intervalMs: 0 }),
    ).rejects.toThrow()
  })
})

describe('readSynthesis', () => {
  it('reads the nested synthesis block the API actually persists', () => {
    const synthesis = readSynthesis({
      synthesis: {
        response: 'looks risky',
        decision: 'risky',
        evidence_refs: ['ev-1'],
        unresolved_hypotheses_ids: ['h-2'],
        contradictions: [{ claim_a: 'a', claim_b: 'b', critical: true, kind: 'direct_negation' }],
      },
      submission_id: 'sub-1',
      status: 'completed',
    })

    expect(synthesis.response).toBe('looks risky')
    expect(synthesis.decision).toBe('risky')
    expect(synthesis.evidence_refs).toEqual(['ev-1'])
    expect(synthesis.unresolved_hypotheses_ids).toEqual(['h-2'])
    expect(synthesis.contradictions).toHaveLength(1)
  })

  it('falls back to top-level keys when the payload is not nested', () => {
    const synthesis = readSynthesis({ response: 'flat', decision: 'safe' })

    expect(synthesis.response).toBe('flat')
    expect(synthesis.decision).toBe('safe')
  })

  it('returns an empty object for a null or unknown result instead of throwing', () => {
    expect(readSynthesis(null)).toEqual({})
    expect(readSynthesis({ something: 'else' })).toEqual({})
  })

  it('ignores unknown fields without breaking', () => {
    const synthesis = readSynthesis({
      synthesis: { response: 'ok', decision: 'inconclusive', future_field: 42 },
      brand_new: { nested: true },
    })

    expect(synthesis.response).toBe('ok')
    expect(synthesis.decision).toBe('inconclusive')
  })
})
