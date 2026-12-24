import type { InvestigationState } from '../state/investigationReducer'

const STAGE_SEQUENCE = [
  'received',
  'queued',
  'started',
  'artifacts',
  'extracted',
  'planning',
  'investigating',
  'evidence',
  'hypotheses',
  'verifying',
  'synthesizing',
  'completed',
] as const

const STAGE_LABELS: Record<string, string> = {
  received: 'Request received',
  queued: 'Queued',
  started: 'Started',
  artifacts: 'Extracting artifacts',
  extracted: 'Artifacts extracted',
  planning: 'Planning',
  investigating: 'Investigating',
  evidence: 'Gathering evidence',
  hypotheses: 'Testing hypotheses',
  verifying: 'Verifying',
  synthesizing: 'Synthesizing',
  retrying: 'Retrying',
  completed: 'Completed',
  failed: 'Failed',
}

const LIFECYCLE_LABELS: Record<string, string> = {
  idle: 'Idle',
  submitting: 'Submitting',
  queued: 'Queued',
  processing: 'Running',
  completed: 'Completed',
  failed: 'Failed',
}

const STREAM_LABELS: Record<string, string> = {
  idle: 'Not connected',
  connecting: 'Connecting',
  live: 'Live',
  reconnecting: 'Reconnecting',
  polling: 'Polling',
  closed: 'Closed',
}

export interface InvestigationStatusProps {
  state: InvestigationState
}

export function InvestigationStatus({ state }: InvestigationStatusProps) {
  const lastStage = [...state.logs].reverse().find((entry) => entry.stage)?.stage ?? null
  const stageIndex = lastStage ? STAGE_SEQUENCE.indexOf(lastStage as (typeof STAGE_SEQUENCE)[number]) : -1
  const progress = stageIndex < 0 ? 0 : Math.round(((stageIndex + 1) / STAGE_SEQUENCE.length) * 100)

  return (
    <section className="status-panel" data-testid="investigation-status" aria-label="Investigation status">
      <dl className="status-rows">
        <div className="status-row">
          <dt>Status</dt>
          <dd>{LIFECYCLE_LABELS[state.lifecycle] ?? state.lifecycle}</dd>
        </div>
        <div className="status-row">
          <dt>Stage</dt>
          <dd>
            {lastStage ? (
              <>
                <span className="stage-label">{STAGE_LABELS[lastStage] ?? lastStage}</span>
                <code className="stage-code">{lastStage}</code>
              </>
            ) : (
              'Waiting for the first event'
            )}
          </dd>
        </div>
        <div className="status-row">
          <dt>Stream</dt>
          <dd>{STREAM_LABELS[state.stream] ?? state.stream}</dd>
        </div>
      </dl>

      <div
        className="progress-track"
        role="progressbar"
        aria-label="Investigation progress"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={progress}
      >
        <span style={{ transform: `scaleX(${progress / 100})` }} />
      </div>
    </section>
  )
}
