import type { ChatMessage } from '../state/investigationReducer'

const DECISION_LABELS: Record<string, string> = {
  safe: 'Safe',
  risky: 'Risky',
  inconclusive: 'Inconclusive',
}

export interface ResultCardProps {
  message: ChatMessage
}

/**
 * Renders only the persisted fields the workspace knows about, so an
 * unknown key added upstream can never break the card.
 */
export function ResultCard({ message }: ResultCardProps) {
  const decision = message.decision ?? 'inconclusive'
  const evidence = message.evidenceRefs ?? []
  const unresolved = message.unresolvedHypotheses ?? []
  const contradictions = message.contradictions ?? []

  return (
    <section className="result-card">
      <header className="result-head">
        <h3>Result</h3>
        <span className={`decision decision--${decision}`}>{DECISION_LABELS[decision] ?? decision}</span>
      </header>

      <p className="result-response">{message.text}</p>

      {evidence.length > 0 && (
        <div className="result-group">
          <h4>Evidence</h4>
          <ul className="ref-list">
            {evidence.map((ref) => (
              <li key={ref}>{ref}</li>
            ))}
          </ul>
        </div>
      )}

      {unresolved.length > 0 && (
        <div className="result-group">
          <h4>Unresolved hypotheses</h4>
          <ul className="ref-list">
            {unresolved.map((ref) => (
              <li key={ref}>{ref}</li>
            ))}
          </ul>
        </div>
      )}

      {contradictions.length > 0 && (
        <div className="result-group">
          <h4>Contradictions</h4>
          <ul className="contradiction-list">
            {contradictions.map((item, index) => (
              <li key={`${item.claim_a}-${index}`}>
                <span>{item.claim_a}</span>
                <span>{item.claim_b}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  )
}
