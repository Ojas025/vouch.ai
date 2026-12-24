import { describe, expect, it } from 'vitest'
import { initialState, investigationReducer, type InvestigationAction, type InvestigationState } from './investigationReducer'

const userFiles = [{ name: 'notice.pdf', type: 'application/pdf', size: 2048 }]

function submitting(state: InvestigationState = initialState) {
  return investigationReducer(state, {
    type: 'submit/start',
    eventId: 'evt-1',
    message: 'inspect this',
    attachments: userFiles,
  })
}

function accepted(state: InvestigationState) {
  return investigationReducer(state, {
    type: 'submit/success',
    submissionId: 'sub-1',
    isDuplicate: false,
  })
}

function sse(
  state: InvestigationState,
  eventType: string,
  message: string | null,
  stage: string | null = eventType,
  nodeName: string | null = null,
) {
  return investigationReducer(state, {
    type: 'event/received',
    frame: {
      data: {
        event_id: 'e1',
        submission_id: 'sub-1',
        event_type: eventType,
        stage,
        message,
        node_name: nodeName,
        timestamp: '2026-01-01T00:00:00Z',
      },
      terminal: eventType === 'completed' || eventType === 'failed',
    },
    lastEventId: '1-0',
  })
}

describe('initialState', () => {
  it('starts idle with an empty workspace', () => {
    expect(initialState.lifecycle).toBe('idle')
    expect(initialState.stream).toBe('idle')
    expect(initialState.submissionId).toBeNull()
    expect(initialState.messages).toEqual([])
    expect(initialState.logs).toEqual([])
    expect(initialState.graph).toEqual({})
    expect(initialState.error).toBeNull()
  })
})

describe('submission', () => {
  it('moves to submitting and keeps the sent message and attachments as a user message', () => {
    const state = submitting()

    expect(state.lifecycle).toBe('submitting')
    expect(state.error).toBeNull()
    expect(state.messages).toHaveLength(1)
    expect(state.messages[0].role).toBe('user')
    expect(state.messages[0].text).toBe('inspect this')
    expect(state.messages[0].attachments).toEqual(userFiles)
  })

  it('shows the submission id as soon as the API responds', () => {
    const state = accepted(submitting())

    expect(state.lifecycle).toBe('queued')
    expect(state.submissionId).toBe('sub-1')
    expect(state.eventId).toBe('evt-1')
  })

  it('records a failure message with retry when the POST fails', () => {
    const state = investigationReducer(submitting(), {
      type: 'submit/failure',
      error: 'File too large',
    })

    expect(state.lifecycle).toBe('failed')
    expect(state.error).toBe('File too large')
    expect(state.errorKind).toBe('submission')
    const last = state.messages.at(-1)
    expect(last?.kind).toBe('failure')
    expect(last?.role).toBe('assistant')
    expect(last?.text).toBe('File too large')
    expect(last?.retryable).toBe(true)
  })

  it('surfaces validation errors beside the composer without sending', () => {
    const state = investigationReducer(initialState, {
      type: 'validation/error',
      error: 'Attach a PDF, PNG, JPEG or APK.',
    })

    expect(state.error).toBe('Attach a PDF, PNG, JPEG or APK.')
    expect(state.errorKind).toBe('validation')
    expect(state.lifecycle).toBe('idle')
    expect(state.messages).toEqual([])
  })

  it('clears the validation error as soon as a new submission starts', () => {
    const state = investigationReducer(
      investigationReducer(initialState, { type: 'validation/error', error: 'bad file' }),
      { type: 'submit/start', eventId: 'evt', message: 'go', attachments: [] },
    )

    expect(state.error).toBeNull()
  })
})

describe('stream state', () => {
  it('walks connecting → live → reconnecting → polling → closed', () => {
    let state = submitting()
    state = investigationReducer(state, { type: 'stream/open' })
    expect(state.stream).toBe('connecting')

    state = investigationReducer(state, { type: 'stream/event' })
    expect(state.stream).toBe('live')

    state = investigationReducer(state, { type: 'stream/error' })
    expect(state.stream).toBe('reconnecting')

    state = investigationReducer(state, { type: 'stream/fallback' })
    expect(state.stream).toBe('polling')

    state = investigationReducer(state, { type: 'stream/close' })
    expect(state.stream).toBe('closed')
  })

  it('keeps the lifecycle untouched when only the stream flag changes', () => {
    const state = investigationReducer(accepted(submitting()), { type: 'stream/error' })

    expect(state.lifecycle).toBe('queued')
    expect(state.stream).toBe('reconnecting')
  })
})

describe('sse events', () => {
  it('maps accepted and queued events to the queued lifecycle', () => {
    let state = accepted(submitting())
    state = sse(state, 'accepted', 'Got your request. Starting up.')
    expect(state.lifecycle).toBe('queued')

    state = sse(state, 'queued', 'Waiting for a worker.')
    expect(state.lifecycle).toBe('queued')
  })

  it('maps processing and artifact progress to the processing lifecycle', () => {
    let state = accepted(submitting())
    state = sse(state, 'processing', 'Looking closer.')
    expect(state.lifecycle).toBe('processing')

    state = sse(state, 'artifact_progress', 'Downloading attachment.')
    expect(state.lifecycle).toBe('processing')
  })

  it('maps a completed event to the completed lifecycle', () => {
    const state = sse(accepted(submitting()), 'completed', 'Done.')

    expect(state.lifecycle).toBe('completed')
  })

  it('maps a failed event to the failed lifecycle with an assistant failure message', () => {
    const state = sse(accepted(submitting()), 'failed', 'Worker crashed.')

    expect(state.lifecycle).toBe('failed')
    const last = state.messages.at(-1)
    expect(last?.kind).toBe('failure')
    expect(last?.text).toBe('Worker crashed.')
  })

  it('appends an assistant progress message and a log line for every event with a message', () => {
    const state = sse(accepted(submitting()), 'processing', 'Reading the document.', 'artifacts', 'web_agent')

    expect(state.messages.at(-1)?.kind).toBe('progress')
    expect(state.messages.at(-1)?.text).toBe('Reading the document.')
    expect(state.logs).toHaveLength(1)
    expect(state.logs[0]).toMatchObject({ stage: 'artifacts', nodeName: 'web_agent', message: 'Reading the document.' })
    expect(state.logs[0].terminal).toBe(false)
  })

  it('records a log line even when the event carries no message', () => {
    const state = sse(accepted(submitting()), 'processing', null, 'planning', 'orchestrator')

    expect(state.logs).toHaveLength(1)
    expect(state.logs[0].message).toBeNull()
    expect(state.messages.filter((m) => m.role === 'assistant')).toHaveLength(0)
  })

  it('marks terminal log lines', () => {
    const state = sse(accepted(submitting()), 'completed', 'Done.')

    expect(state.logs.at(-1)?.terminal).toBe(true)
  })

  it('applies a graph update when the mapper returns one', () => {
    const state = sse(accepted(submitting()), 'processing', 'Working', 'investigating', 'web_agent')

    expect(state.graph).toEqual({ 'web-worker': 'active' })
  })

  it('closes out the previously active node when a new one activates', () => {
    let state = sse(accepted(submitting()), 'processing', 'a', 'artifacts', null)
    state = sse(state, 'processing', 'b', 'investigating', 'web_agent')

    expect(state.graph).toEqual({ 'artifact-extraction': 'done', 'web-worker': 'active' })
  })

  it('leaves a failed node marked failed when work moves on', () => {
    let state = sse(accepted(submitting()), 'failed', 'a', 'investigating', 'web_agent')
    state = sse(state, 'processing', 'b', 'synthesizing', null)

    expect(state.graph).toEqual({ 'web-worker': 'failed', 'synthesis': 'active' })
  })

  it('ignores an event with no graph mapping instead of clearing the graph', () => {
    let state = sse(accepted(submitting()), 'processing', 'Working', 'investigating', 'web_agent')
    state = sse(state, 'processing', 'Still working', 'investigating', null)

    expect(state.graph).toEqual({ 'web-worker': 'active' })
  })

  it('does not throw on an unknown event type', () => {
    expect(() => sse(accepted(submitting()), 'something_new', 'hello')).not.toThrow()
  })
})

describe('status polling fallback', () => {
  it('keeps a non-terminal polled status from clobbering a completed lifecycle', () => {
    const state = investigationReducer(sse(accepted(submitting()), 'completed', 'Done.'), {
      type: 'status/received',
      status: 'processing',
      investigationId: null,
      result: null,
    })

    expect(state.lifecycle).toBe('completed')
  })

  it('adopts a terminal polled status when there is no SSE conclusion yet', () => {
    const state = investigationReducer(accepted(submitting()), {
      type: 'status/received',
      status: 'dead',
      investigationId: 'inv-1',
      result: null,
    })

    expect(state.lifecycle).toBe('failed')
  })

  it('queues from a polled received status', () => {
    const state = investigationReducer(accepted(submitting()), {
      type: 'status/received',
      status: 'received',
      investigationId: null,
      result: null,
    })

    expect(state.lifecycle).toBe('queued')
  })
})

describe('persisted result', () => {
  it('renders the persisted synthesis as a result message', () => {
    const state = investigationReducer(accepted(submitting()), {
      type: 'result/received',
      result: {
        synthesis: {
          response: 'This looks risky.',
          decision: 'risky',
          evidence_refs: ['ev-1', 'ev-2'],
          unresolved_hypotheses_ids: ['h-7'],
          contradictions: [{ claim_a: 'a', claim_b: 'b', critical: true, kind: 'direct_negation' }],
        },
        status: 'completed',
      },
    })

    expect(state.lifecycle).toBe('completed')
    const last = state.messages.at(-1)
    expect(last?.kind).toBe('result')
    expect(last?.text).toBe('This looks risky.')
    expect(last?.decision).toBe('risky')
    expect(last?.evidenceRefs).toEqual(['ev-1', 'ev-2'])
    expect(last?.unresolvedHypotheses).toEqual(['h-7'])
    expect(last?.contradictions).toHaveLength(1)
  })

  it('renders a result message with only the fields it recognises', () => {
    const state = investigationReducer(accepted(submitting()), {
      type: 'result/received',
      result: { synthesis: { response: 'ok', decision: 'safe', something_new: 1 }, future: {} },
    })

    const last = state.messages.at(-1)
    expect(last?.text).toBe('ok')
    expect(last?.decision).toBe('safe')
    expect(last?.evidenceRefs).toEqual([])
    expect(last?.unresolvedHypotheses).toEqual([])
    expect(last?.contradictions).toEqual([])
  })

  it('does not append a duplicate result message for a repeated poll', () => {
    const action: InvestigationAction = {
      type: 'result/received',
      result: { synthesis: { response: 'ok', decision: 'safe' } },
    }
    const once = investigationReducer(accepted(submitting()), action)
    const twice = investigationReducer(once, action)

    expect(twice.messages.filter((m) => m.kind === 'result')).toHaveLength(1)
  })
})

describe('retry and reset', () => {
  it('retry returns to submitting and keeps the original user message', () => {
    const failed = investigationReducer(submitting(), { type: 'submit/failure', error: 'boom' })

    const state = investigationReducer(failed, {
      type: 'retry',
      eventId: 'evt-2',
      message: 'inspect this',
      attachments: userFiles,
    })

    expect(state.lifecycle).toBe('submitting')
    expect(state.error).toBeNull()
    expect(state.submissionId).toBeNull()
    expect(state.messages.filter((m) => m.role === 'user')).toHaveLength(1)
  })

  it('reset clears everything back to the initial state', () => {
    const state = investigationReducer(
      investigationReducer(sse(accepted(submitting()), 'completed', 'Done.'), {
        type: 'result/received',
        result: { synthesis: { response: 'ok', decision: 'safe' } },
      }),
      { type: 'reset' },
    )

    expect(state).toEqual(initialState)
  })
})
