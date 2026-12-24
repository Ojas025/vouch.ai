import { useEffect, useState } from 'react'
import { listAgentPrompts, type AgentPrompt } from '../api/prompts'

export interface PromptManagerPanelProps {
  collapsed?: boolean
  onToggle?: () => void
}

export function PromptManagerPanel({ collapsed = false, onToggle }: PromptManagerPanelProps) {
  const [prompts, setPrompts] = useState<AgentPrompt[]>([])
  const [error, setError] = useState<string | null>(null)
  const [selectedRole, setSelectedRole] = useState<string | null>(null)
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')

  useEffect(() => {
    let cancelled = false
    listAgentPrompts()
      .then((data) => {
        if (!cancelled) {
          setPrompts(data)
          setError(null)
        }
      })
      .catch((cause: unknown) => {
        if (!cancelled) setError(cause instanceof Error ? cause.message : 'Could not load prompts.')
      })
    return () => {
      cancelled = true
    }
  }, [])

  const selected = prompts.find((prompt) => prompt.role === selectedRole) ?? null

  function startEdit(prompt: AgentPrompt) {
    setEditing(true)
    setDraft(prompt.content)
  }

  function cancelEdit() {
    setEditing(false)
    setDraft('')
  }

  return (
    <section className="panel panel--prompts" data-testid="panel-prompts" aria-label="Prompt manager">
      <header className="panel-head">
        <h2>Prompt manager</h2>
        {onToggle && (
          <button
            type="button"
            className="panel-toggle"
            aria-expanded={!collapsed}
            aria-label={`${collapsed ? 'Expand' : 'Collapse'} prompt manager`}
            onClick={onToggle}
          >
            {collapsed ? 'Expand' : 'Collapse'}
          </button>
        )}
      </header>

      <div className="panel-body" hidden={collapsed}>
        {error && <p className="panel-error" role="alert">{error}</p>}

        {!error && (
          <ul className="prompt-list">
            {prompts.map((prompt) => (
              <li key={prompt.role}>
                <button
                  type="button"
                  className="prompt-row"
                  aria-pressed={prompt.role === selectedRole}
                  onClick={() => {
                    setSelectedRole(prompt.role)
                    cancelEdit()
                  }}
                >
                  <span className="prompt-role">{prompt.display_name}</span>
                  <span className="prompt-version">{prompt.version}</span>
                </button>
              </li>
            ))}
          </ul>
        )}

        {selected && (
          <div className="prompt-detail">
            <div className="prompt-detail-head">
              <h3>{selected.display_name}</h3>
              <span className="prompt-version-chip">{selected.version}</span>
              {!editing && (
                <button type="button" className="prompt-edit" onClick={() => startEdit(selected)}>
                  Edit
                </button>
              )}
            </div>

            {editing ? (
              <>
                <label className="prompt-editor-label" htmlFor="prompt-editor">
                  Prompt content
                </label>
                <textarea
                  id="prompt-editor"
                  className="prompt-editor"
                  value={draft}
                  onChange={(event) => setDraft(event.target.value)}
                />
                <p className="prompt-lock" id="prompt-lock">
                  Saving prompts is disabled in this build. Prompt mutation needs an internal access boundary.
                </p>
                <div className="prompt-actions">
                  <button type="button" disabled aria-describedby="prompt-lock">
                    Save
                  </button>
                  <button type="button" onClick={cancelEdit}>
                    Cancel
                  </button>
                </div>
              </>
            ) : (
              <pre className="prompt-content">{selected.content}</pre>
            )}
          </div>
        )}
      </div>
    </section>
  )
}
