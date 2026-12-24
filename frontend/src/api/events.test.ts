import { describe, expect, it, vi } from 'vitest'
import { SSE_EVENT_TYPES, subscribeInvestigationEvents, type EventSourceLike } from './events'

class FakeEventSource {
  static instances: FakeEventSource[] = []

  CONNECTING = 0
  OPEN = 1
  CLOSED = 2

  readyState = 1
  url: string
  closed = false
  listeners = new Map<string, (event: { data: string; lastEventId: string }) => void>()
  onerror: (() => void) | null = null

  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }

  addEventListener(type: string, listener: (event: { data: string; lastEventId: string }) => void) {
    this.listeners.set(type, listener)
  }

  close() {
    this.readyState = 2
    this.closed = true
  }

  emit(type: string, payload: unknown, lastEventId = '1-0') {
    this.listeners.get(type)?.({ data: JSON.stringify(payload), lastEventId })
  }

  fail(readyState = 2) {
    this.readyState = readyState
    this.onerror?.()
  }
}

function frame(data: Record<string, unknown>, terminal = false) {
  return { data, terminal }
}

function fresh() {
  FakeEventSource.instances = []
  const created: FakeEventSource[] = []
  return {
    created,
    factory: (url: string) => {
      const source = new FakeEventSource(url)
      created.push(source)
      return source as unknown as EventSourceLike
    },
  }
}

describe('SSE_EVENT_TYPES', () => {
  it('covers every event name the server publishes', () => {
    expect([...SSE_EVENT_TYPES].sort()).toEqual([
      'accepted',
      'artifact_progress',
      'completed',
      'failed',
      'processing',
      'queued',
    ])
  })
})

describe('subscribeInvestigationEvents', () => {
  it('subscribes to the public events endpoint for the submission', () => {
    const { factory, created } = fresh()
    const handlers = { onEvent: vi.fn(), onStreamError: vi.fn(), onClosed: vi.fn() }

    subscribeInvestigationEvents('sub-1', handlers, { createEventSource: factory })

    expect(created[0].url).toBe('/v1/investigations/sub-1/events')
    expect(created[0].listeners.size).toBe(SSE_EVENT_TYPES.length)
  })

  it('parses the data envelope and forwards the last event id', () => {
    const { factory, created } = fresh()
    const onEvent = vi.fn()

    subscribeInvestigationEvents(
      'sub-1',
      { onEvent, onStreamError: vi.fn(), onClosed: vi.fn() },
      { createEventSource: factory },
    )

    created[0].emit(
      'processing',
      frame({ event_type: 'processing', stage: 'investigating', message: 'Looking closer' }),
      '7-3',
    )

    expect(onEvent).toHaveBeenCalledTimes(1)
    const [payload, meta] = onEvent.mock.calls[0]
    expect(payload.data.message).toBe('Looking closer')
    expect(payload.terminal).toBe(false)
    expect(meta.lastEventId).toBe('7-3')
  })

  it('closes the stream and reports a terminal close on a terminal event', () => {
    const { factory, created } = fresh()
    const onClosed = vi.fn()

    subscribeInvestigationEvents(
      'sub-1',
      { onEvent: vi.fn(), onStreamError: vi.fn(), onClosed },
      { createEventSource: factory },
    )

    created[0].emit('completed', frame({ event_type: 'completed', stage: 'completed' }, true))

    expect(created[0].closed).toBe(true)
    expect(onClosed).toHaveBeenCalledWith('terminal')
  })

  it('reports a reconnecting state while the browser is still retrying', () => {
    const { factory, created } = fresh()
    const onStreamError = vi.fn()
    const onClosed = vi.fn()

    subscribeInvestigationEvents(
      'sub-1',
      { onEvent: vi.fn(), onStreamError, onClosed },
      { createEventSource: factory },
    )

    created[0].fail(0)

    expect(onStreamError).toHaveBeenCalledTimes(1)
    expect(onClosed).not.toHaveBeenCalled()
  })

  it('falls back to polling once the stream gives up', () => {
    const { factory, created } = fresh()
    const onClosed = vi.fn()

    subscribeInvestigationEvents(
      'sub-1',
      { onEvent: vi.fn(), onStreamError: vi.fn(), onClosed },
      { createEventSource: factory },
    )

    created[0].fail(2)

    expect(created[0].closed).toBe(true)
    expect(onClosed).toHaveBeenCalledWith('error')
  })

  it('ignores a malformed frame instead of crashing the stream', () => {
    const { factory, created } = fresh()
    const onEvent = vi.fn()

    subscribeInvestigationEvents(
      'sub-1',
      { onEvent, onStreamError: vi.fn(), onClosed: vi.fn() },
      { createEventSource: factory },
    )

    created[0].listeners.get('processing')?.({ data: 'not json', lastEventId: '1-1' })

    expect(onEvent).not.toHaveBeenCalled()
  })

  it('stops delivering events after close()', () => {
    const { factory, created } = fresh()
    const onEvent = vi.fn()

    const subscription = subscribeInvestigationEvents(
      'sub-1',
      { onEvent, onStreamError: vi.fn(), onClosed: vi.fn() },
      { createEventSource: factory },
    )
    subscription.close()

    expect(created[0].closed).toBe(true)
    created[0].emit('processing', frame({ event_type: 'processing' }))
    expect(onEvent).not.toHaveBeenCalled()
  })
})
