import type { InvestigationState } from '../state/investigationReducer'

export interface SystemLogsPanelProps {
  state: InvestigationState
  collapsed?: boolean
  onToggle?: () => void
}

/**
 * Chronological stream of only the fields the public endpoint exposes:
 * timestamp, stage, node name and message. Nothing else reaches the DOM.
 */
export function SystemLogsPanel({ state, collapsed = false, onToggle }: SystemLogsPanelProps) {
  return (
    <section className="panel panel--logs" data-testid="panel-logs" aria-label="System logs">
      <header className="panel-head">
        <h2>System logs</h2>
        {onToggle && (
          <button
            type="button"
            className="panel-toggle"
            aria-expanded={!collapsed}
            aria-label={`${collapsed ? 'Expand' : 'Collapse'} system logs`}
            onClick={onToggle}
          >
            {collapsed ? 'Expand' : 'Collapse'}
          </button>
        )}
      </header>

      <div className="panel-body" hidden={collapsed}>
        {state.logs.length === 0 ? (
          <p className="empty-note">Events appear here as the investigation reports progress.</p>
        ) : (
          <ol className="log-list">
            {state.logs.map((entry) => (
              <li key={entry.id} className={`log-entry${entry.terminal ? ' log-entry--terminal' : ''}`}>
                <time className="log-time">{entry.timestamp ? new Date(entry.timestamp).toLocaleTimeString() : '—'}</time>
                <span className="log-stage">{entry.stage ?? '—'}</span>
                {entry.nodeName && <span className="log-node">{entry.nodeName}</span>}
                <span className="log-message">{entry.message ?? '…'}</span>
              </li>
            ))}
          </ol>
        )}
      </div>
    </section>
  )
}
