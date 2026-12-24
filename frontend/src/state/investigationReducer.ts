import { mapAgentGraphEvent, type GraphNodeStatus } from '../graph/agentGraph'
import { readSynthesis, type PersistedResult, type SynthesisResult } from '../api/investigation'
import type { SseFrame } from '../api/events'

/** Explicit lifecycle: the workspace never infers state from message text. */
export type Lifecycle = 'idle' | 'submitting' | 'queued' | 'processing' | 'completed' | 'failed'

/** Separate from lifecycle so a reconnecting stream never reads as a failed run. */
export type StreamState = 'idle' | 'connecting' | 'live' | 'reconnecting' | 'polling' | 'closed'

export interface AttachmentMeta {
  name: string
  type: string
  size: number
}

export interface ContradictionMeta {
  claim_a: string
  claim_b: string
  critical: boolean
  kind: string
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  kind: 'message' | 'progress' | 'result' | 'failure'
  text: string
  createdAt: string
  attachments?: AttachmentMeta[]
  retryable?: boolean
  decision?: string
  evidenceRefs?: string[]
  unresolvedHypotheses?: string[]
  contradictions?: ContradictionMeta[]
}

export interface LogEntry {
  id: string
  timestamp: string | null
  stage: string | null
  nodeName: string | null
  message: string | null
  terminal: boolean
}

export interface InvestigationState {
  lifecycle: Lifecycle
  stream: StreamState
  submissionId: string | null
  eventId: string | null
  lastEventId: string | null
  messages: ChatMessage[]
  logs: LogEntry[]
  graph: Record<string, GraphNodeStatus>
  error: string | null
  /** Distinguishes a composer-level validation message from a chat-level submission failure. */
  errorKind: 'validation' | 'submission' | null
  result: SynthesisResult | null
}

export type InvestigationAction =
  | { type: 'submit/start'; eventId: string; message: string; attachments: AttachmentMeta[] }
  | { type: 'submit/success'; submissionId: string; isDuplicate: boolean }
  | { type: 'submit/failure'; error: string }
  | { type: 'validation/error'; error: string }
  | { type: 'stream/open' }
  | { type: 'stream/event' }
  | { type: 'stream/error' }
  | { type: 'stream/fallback' }
  | { type: 'stream/close' }
  | { type: 'event/received'; frame: SseFrame; lastEventId: string }
  | { type: 'status/received'; status: string; investigationId: string | null; result: PersistedResult | null }
  | { type: 'result/received'; result: PersistedResult }
  | { type: 'retry'; eventId: string; message: string; attachments: AttachmentMeta[] }
  | { type: 'reset' }

export const initialState: InvestigationState = {
  lifecycle: 'idle',
  stream: 'idle',
  submissionId: null,
  eventId: null,
  lastEventId: null,
  messages: [],
  logs: [],
  graph: {},
  error: null,
  errorKind: null,
  result: null,
}

let sequence = 0

function nextId(prefix: string): string {
  sequence += 1
  return `${prefix}-${sequence}`
}

function isTerminal(lifecycle: Lifecycle): boolean {
  return lifecycle === 'completed' || lifecycle === 'failed'
}

function lifecycleFromEventType(eventType: string): Lifecycle | null {
  switch (eventType) {
    case 'accepted':
    case 'queued':
      return 'queued'
    case 'processing':
    case 'artifact_progress':
      return 'processing'
    case 'completed':
      return 'completed'
    case 'failed':
      return 'failed'
    default:
      return null
  }
}

function lifecycleFromStatus(status: string): Lifecycle {
  switch (status) {
    case 'completed':
      return 'completed'
    case 'dead':
    case 'failed':
      return 'failed'
    case 'processing':
    case 'retry':
      return 'processing'
    default:
      return 'queued'
  }
}

function applyGraphUpdate(
  graph: Record<string, GraphNodeStatus>,
  update: { nodeId: string; status: GraphNodeStatus } | null,
): Record<string, GraphNodeStatus> {
  if (!update) return graph
  const next: Record<string, GraphNodeStatus> = {}
  for (const [id, status] of Object.entries(graph)) {
    next[id] = update.status === 'active' && status === 'active' ? 'done' : status
  }
  next[update.nodeId] = update.status
  return next
}

function startMessage(state: InvestigationState, action: { eventId: string; message: string; attachments: AttachmentMeta[] }): InvestigationState {
  return {
    ...state,
    lifecycle: 'submitting',
    stream: 'idle',
    submissionId: null,
    eventId: action.eventId,
    lastEventId: null,
    error: null,
    errorKind: null,
    result: null,
    logs: [],
    graph: {},
    messages: [
      {
        id: nextId('msg'),
        role: 'user',
        kind: 'message',
        text: action.message,
        createdAt: '',
        attachments: action.attachments,
      },
    ],
  }
}

function handleEvent(state: InvestigationState, action: { frame: SseFrame; lastEventId: string }): InvestigationState {
  const envelope = action.frame.data
  const eventType = typeof envelope.event_type === 'string' ? envelope.event_type : ''
  const stage = typeof envelope.stage === 'string' ? envelope.stage : null
  const nodeName = typeof envelope.node_name === 'string' ? envelope.node_name : null
  const timestamp = typeof envelope.timestamp === 'string' ? envelope.timestamp : null
  const message =
    typeof envelope.message === 'string' && envelope.message.length > 0 ? envelope.message : null

  const logs = [
    ...state.logs,
    { id: nextId('log'), timestamp, stage, nodeName, message, terminal: action.frame.terminal },
  ]

  const messages = message
    ? [
        ...state.messages,
        {
          id: nextId('msg'),
          role: 'assistant' as const,
          kind: eventType === 'failed' ? ('failure' as const) : ('progress' as const),
          text: message,
          createdAt: timestamp ?? '',
        },
      ]
    : state.messages

  const mapped = lifecycleFromEventType(eventType)

  return {
    ...state,
    lifecycle: mapped ?? state.lifecycle,
    stream: 'live',
    lastEventId: action.lastEventId,
    messages,
    logs,
    graph: applyGraphUpdate(
      state.graph,
      mapAgentGraphEvent({ event_type: eventType, stage, node_name: nodeName }),
    ),
  }
}

function handleStatus(
  state: InvestigationState,
  action: { status: string; investigationId: string | null; result: PersistedResult | null },
): InvestigationState {
  const next = lifecycleFromStatus(action.status)
  const lifecycle = isTerminal(state.lifecycle) && !isTerminal(next) ? state.lifecycle : next
  return { ...state, lifecycle }
}

function handleResult(state: InvestigationState, result: PersistedResult): InvestigationState {
  const synthesis = readSynthesis(result)
  if (state.messages.some((message) => message.kind === 'result')) {
    return { ...state, lifecycle: 'completed', result: synthesis, error: null, errorKind: null }
  }

  const messages = [
    ...state.messages,
    {
      id: nextId('msg'),
      role: 'assistant' as const,
      kind: 'result' as const,
      text: synthesis.response ?? '',
      createdAt: '',
      decision: synthesis.decision,
      evidenceRefs: synthesis.evidence_refs ?? [],
      unresolvedHypotheses: synthesis.unresolved_hypotheses_ids ?? [],
      contradictions: synthesis.contradictions ?? [],
    },
  ]

  return { ...state, lifecycle: 'completed', result: synthesis, error: null, errorKind: null, messages }
}

export function investigationReducer(
  state: InvestigationState,
  action: InvestigationAction,
): InvestigationState {
  switch (action.type) {
    case 'submit/start':
      return startMessage(state, action)
    case 'retry':
      return startMessage(state, action)
    case 'submit/success':
      return { ...state, lifecycle: 'queued', submissionId: action.submissionId, error: null, errorKind: null }
    case 'submit/failure':
      return {
        ...state,
        lifecycle: 'failed',
        error: action.error,
        errorKind: 'submission',
        messages: [
          ...state.messages,
          {
            id: nextId('msg'),
            role: 'assistant',
            kind: 'failure',
            text: action.error,
            createdAt: '',
            retryable: true,
          },
        ],
      }
    case 'validation/error':
      return { ...state, error: action.error, errorKind: 'validation' }
    case 'stream/open':
      return { ...state, stream: 'connecting' }
    case 'stream/event':
      return { ...state, stream: 'live' }
    case 'stream/error':
      return { ...state, stream: 'reconnecting' }
    case 'stream/fallback':
      return { ...state, stream: 'polling' }
    case 'stream/close':
      return { ...state, stream: 'closed' }
    case 'event/received':
      return handleEvent(state, action)
    case 'status/received':
      return handleStatus(state, action)
    case 'result/received':
      return handleResult(state, action.result)
    case 'reset':
      return { ...initialState, messages: [], logs: [], graph: {} }
    default:
      return state
  }
}
