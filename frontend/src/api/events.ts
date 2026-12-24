import { API_BASE } from './http'

/** Every event name the investigation SSE endpoint emits. */
export const SSE_EVENT_TYPES = [
  'accepted',
  'queued',
  'processing',
  'artifact_progress',
  'completed',
  'failed',
] as const

export type SseEventType = (typeof SSE_EVENT_TYPES)[number]

const STATE_CLOSED = 2

/** Only the fields the workspace is allowed to read; everything else is dropped. */
export interface InvestigationEnvelope {
  event_id?: string
  submission_id?: string
  investigation_id?: string | null
  event_type?: string
  timestamp?: string | null
  task_id?: string | null
  node_execution_id?: string | null
  node_name?: string | null
  stage?: string | null
  message?: string | null
}

export interface SseFrame {
  data: InvestigationEnvelope
  terminal: boolean
}

export interface SseEventMeta {
  lastEventId: string
}

export type CloseReason = 'terminal' | 'error' | 'closed'

export interface SubscriptionHandlers {
  onEvent: (frame: SseFrame, meta: SseEventMeta) => void
  onStreamError: () => void
  onClosed: (reason: CloseReason) => void
}

export interface EventSourceLike {
  readyState: number
  onerror: (() => void) | null
  addEventListener(
    type: string,
    listener: (event: { data: string; lastEventId: string }) => void,
  ): void
  close(): void
}

export type EventSourceFactory = (url: string) => EventSourceLike

export interface SubscribeOptions {
  createEventSource?: EventSourceFactory
}

function defaultFactory(url: string): EventSourceLike {
  return new EventSource(url) as unknown as EventSourceLike
}

/**
 * The browser cannot set `Last-Event-ID` itself, so it is only carried on the
 * auto-reconnect the browser performs. Manual reconnects read it from the last
 * frame they saw.
 */
function parseFrame(raw: string): SseFrame | null {
  try {
    const parsed = JSON.parse(raw) as { data?: unknown; terminal?: unknown }
    if (!isRecord(parsed) || !isRecord(parsed.data)) return null
    return { data: parsed.data as InvestigationEnvelope, terminal: parsed.terminal === true }
  } catch {
    return null
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export interface Subscription {
  close: () => void
}

export function subscribeInvestigationEvents(
  submissionId: string,
  handlers: SubscriptionHandlers,
  options: SubscribeOptions = {},
): Subscription {
  const create = options.createEventSource ?? defaultFactory
  const source = create(
    `${API_BASE}/v1/investigations/${encodeURIComponent(submissionId)}/events`,
  )

  let disposed = false

  const shutdown = (reason: CloseReason, notify: boolean) => {
    if (disposed) return
    disposed = true
    source.close()
    if (notify) handlers.onClosed(reason)
  }

  for (const type of SSE_EVENT_TYPES) {
    source.addEventListener(type, (event) => {
      if (disposed) return
      const frame = parseFrame(event.data)
      if (!frame) return
      handlers.onEvent(frame, { lastEventId: event.lastEventId })
      if (frame.terminal) shutdown('terminal', true)
    })
  }

  source.onerror = () => {
    if (disposed) return
    if (source.readyState === STATE_CLOSED) shutdown('error', true)
    else handlers.onStreamError()
  }

  return {
    close: () => shutdown('closed', false),
  }
}
