export interface FailureStateProps {
  message: string
  onRetry?: () => void
}

/** Terminal failure shown in the conversation, with recovery when a retry is possible. */
export function FailureState({ message, onRetry }: FailureStateProps) {
  return (
    <div className="failure-state" role="alert">
      <p>{message}</p>
      {onRetry && (
        <button type="button" className="retry-button" onClick={onRetry}>
          Try again
        </button>
      )}
    </div>
  )
}
