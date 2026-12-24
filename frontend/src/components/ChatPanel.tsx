import { useState } from 'react'
import { validateAttachments } from '../api/investigate'
import type { InvestigationState } from '../state/investigationReducer'
import { AttachmentPicker } from './AttachmentPicker'
import { FailureState } from './FailureState'
import { ResultCard } from './ResultCard'

export interface ChatPanelProps {
  state: InvestigationState
  onSend: (message: string, files: File[]) => void
  onValidationError: (error: string) => void
  onRetry: () => void
}

export function ChatPanel({ state, onSend, onValidationError, onRetry }: ChatPanelProps) {
  const [draft, setDraft] = useState('')
  const [pending, setPending] = useState<File[]>([])

  const submitting = state.lifecycle === 'submitting'
  const composerError = state.errorKind === 'validation' ? state.error : null

  function handleAdd(incoming: File[]) {
    const next = [...pending, ...incoming]
    const { issues } = validateAttachments(next)
    if (issues.length > 0) {
      onValidationError(issues.map((issue) => issue.reason).join(' '))
      return
    }
    setPending(next)
  }

  function submit() {
    const message = draft.trim()
    if (!message || submitting) return
    const { accepted, issues } = validateAttachments(pending)
    if (issues.length > 0) {
      onValidationError(issues.map((issue) => issue.reason).join(' '))
      return
    }
    onSend(message, accepted)
    setDraft('')
    setPending([])
  }

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault()
    submit()
  }

  function handleKeyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== 'Enter' || event.shiftKey) return
    event.preventDefault()
    submit()
  }

  const showRetry =
    state.messages.length > 0 && state.messages.at(-1)?.kind === 'failure' && state.messages.at(-1)?.retryable === true

  return (
    <section className="panel panel--chat" data-testid="panel-chat" aria-label="Chat">
      <header className="panel-head">
        <h2>Conversation</h2>
      </header>

      <div className="panel-body">
        {state.messages.length === 0 ? (
          <div className="empty-state">
            <h3>Start an investigation</h3>
            <p>Paste a message and attach a PDF, PNG, JPEG or APK. The workspace streams progress as it runs.</p>
          </div>
        ) : (
          <ol className="message-list">
            {state.messages.map((message) => (
              <li key={message.id} className={`message message--${message.role}`}>
                {message.kind === 'result' ? (
                  <ResultCard message={message} />
                ) : message.kind === 'failure' ? (
                  <FailureState message={message.text} onRetry={showRetry ? onRetry : undefined} />
                ) : (
                  <>
                    <p className="message-text">{message.text}</p>
                    {message.attachments && message.attachments.length > 0 && (
                      <ul className="attachment-list attachment-list--sent">
                        {message.attachments.map((attachment) => (
                          <li className="attachment-chip" key={`${attachment.name}-${attachment.size}`}>
                            <span className="attachment-name">{attachment.name}</span>
                            <span className="attachment-meta">{attachment.type}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </>
                )}
              </li>
            ))}
          </ol>
        )}
      </div>

      <form className="composer" onSubmit={handleSubmit}>
        {state.submissionId && (
          <p className="submission-line">
            Submission <strong>{state.submissionId}</strong>
          </p>
        )}

        <label className="composer-label" htmlFor="workspace-message">
          Message
        </label>
        <textarea
          id="workspace-message"
          value={draft}
          disabled={submitting}
          placeholder="Describe what you want investigated"
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={handleKeyDown}
        />

        <AttachmentPicker files={pending} disabled={submitting} onAdd={handleAdd} onRemove={(index) => setPending(pending.filter((_, i) => i !== index))} />

        {composerError && (
          <p className="composer-error" role="alert">
            {composerError}
          </p>
        )}

        <div className="composer-actions">
          <button type="submit" disabled={submitting || draft.trim().length === 0}>
            Send
          </button>
          {submitting && (
            <span className="composer-status" aria-live="polite">
              Sending…
            </span>
          )}
        </div>
      </form>
    </section>
  )
}
