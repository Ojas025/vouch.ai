import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import { createEventId, submitInvestigation } from '../api/investigate'
import { subscribeInvestigationEvents, type EventSourceFactory } from '../api/events'
import { getInvestigation, pollUntilTerminal } from '../api/investigation'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { initialState, investigationReducer } from '../state/investigationReducer'
import { ChatPanel } from './ChatPanel'
import { InvestigationStatus } from './InvestigationStatus'
import { SystemLogsPanel } from './SystemLogsPanel'
import { AgentGraphPanel } from './AgentGraphPanel'
import { PromptManagerPanel } from './PromptManagerPanel'

const NARROW_QUERY = '(max-width: 1024px)'
const NARROW_POLL_DELAY_MS = 2000

type PanelId = 'chat' | 'logs' | 'graph'

const PANEL_LABELS: Record<PanelId, string> = {
  chat: 'Chat',
  logs: 'System logs',
  graph: 'Agent graph',
}

export interface InvestigationWorkspaceProps {
  createEventSource?: EventSourceFactory
}

export function InvestigationWorkspace({ createEventSource }: InvestigationWorkspaceProps) {
  const [state, dispatch] = useReducer(investigationReducer, initialState)
  const narrow = useMediaQuery(NARROW_QUERY)
  const [activePanel, setActivePanel] = useState<PanelId>('chat')
  const [collapsed, setCollapsed] = useState<Record<PanelId, boolean>>({ chat: false, logs: false, graph: false })
  const [promptsCollapsed, setPromptsCollapsed] = useState(true)
  const payloadRef = useRef<{ message: string; files: File[] } | null>(null)
  const pollingRef = useRef<AbortController | null>(null)
  const fallbackTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const stopPolling = useCallback(() => {
    pollingRef.current?.abort()
    pollingRef.current = null
    if (fallbackTimer.current) {
      clearTimeout(fallbackTimer.current)
      fallbackTimer.current = null
    }
  }, [])

  const refreshOnce = useCallback(async (submissionId: string) => {
    try {
      const status = await getInvestigation(submissionId)
      dispatch({ type: 'status/received', status: status.status, investigationId: status.investigation_id, result: status.result })
      if (status.result) dispatch({ type: 'result/received', result: status.result })
    } catch {
      dispatch({ type: 'stream/error' })
    }
  }, [])

  const startPolling = useCallback(
    (submissionId: string) => {
      if (pollingRef.current) return
      const controller = new AbortController()
      pollingRef.current = controller
      dispatch({ type: 'stream/fallback' })
      pollUntilTerminal(submissionId, {
        signal: controller.signal,
        onStatus: (status) => {
          dispatch({ type: 'status/received', status: status.status, investigationId: status.investigation_id, result: status.result })
          if (status.result) dispatch({ type: 'result/received', result: status.result })
        },
      })
        .catch(() => undefined)
        .finally(() => {
          if (pollingRef.current === controller) pollingRef.current = null
        })
    },
    [],
  )

  const send = useCallback(async (message: string, files: File[]) => {
    const eventId = createEventId()
    payloadRef.current = { message, files }
    stopPolling()
    dispatch({
      type: 'submit/start',
      eventId,
      message,
      attachments: files.map((file) => ({ name: file.name, type: file.type, size: file.size })),
    })

    try {
      const result = await submitInvestigation({ eventId, message, files })
      dispatch({ type: 'submit/success', submissionId: result.submission_id, isDuplicate: result.is_duplicate })
    } catch (error) {
      dispatch({ type: 'submit/failure', error: error instanceof Error ? error.message : 'Submission failed.' })
    }
  }, [stopPolling])

  const retry = useCallback(() => {
    const payload = payloadRef.current
    if (payload) void send(payload.message, payload.files)
  }, [send])

  const submissionId = state.submissionId

  useEffect(() => {
    if (!submissionId) return
    dispatch({ type: 'stream/open' })

    const subscription = subscribeInvestigationEvents(
      submissionId,
      {
        onEvent: (frame, meta) => dispatch({ type: 'event/received', frame, lastEventId: meta.lastEventId }),
        onStreamError: () => {
          dispatch({ type: 'stream/error' })
          if (fallbackTimer.current) clearTimeout(fallbackTimer.current)
          fallbackTimer.current = setTimeout(() => startPolling(submissionId), NARROW_POLL_DELAY_MS)
        },
        onClosed: (reason) => {
          if (reason === 'terminal') {
            dispatch({ type: 'stream/close' })
            void refreshOnce(submissionId)
            return
          }
          dispatch({ type: 'stream/error' })
          startPolling(submissionId)
        },
      },
      { createEventSource },
    )

    return () => {
      subscription.close()
      stopPolling()
    }
  }, [submissionId, createEventSource, refreshOnce, startPolling, stopPolling])

  const hidden = (id: PanelId) => narrow && activePanel !== id

  return (
    <div className="workspace">
      {narrow && (
        <div className="workspace-toolbar" role="toolbar" aria-label="Workspace panels">
          {(Object.keys(PANEL_LABELS) as PanelId[]).map((id) => (
            <button
              key={id}
              type="button"
              aria-pressed={activePanel === id}
              onClick={() => setActivePanel(id)}
            >
              {PANEL_LABELS[id]}
            </button>
          ))}
        </div>
      )}

      <div className="workspace-grid">
        <div className="workspace-col workspace-col--chat" hidden={hidden('chat')}>
          <ChatPanel
            state={state}
            onSend={(message, files) => void send(message, files)}
            onValidationError={(error) => dispatch({ type: 'validation/error', error })}
            onRetry={retry}
          />
        </div>

        <div className="workspace-col workspace-col--rail" hidden={hidden('logs')}>
          <InvestigationStatus state={state} />
          <SystemLogsPanel
            state={state}
            collapsed={collapsed.logs}
            onToggle={() => setCollapsed((current) => ({ ...current, logs: !current.logs }))}
          />
        </div>

        <div className="workspace-col workspace-col--graph" hidden={hidden('graph')}>
          <AgentGraphPanel graph={state.graph} />
        </div>
      </div>

      <PromptManagerPanel collapsed={promptsCollapsed} onToggle={() => setPromptsCollapsed((value) => !value)} />
    </div>
  )
}
