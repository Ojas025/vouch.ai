import { request } from './http'

export const TERMINAL_STATUSES: ReadonlySet<string> = new Set(['completed', 'dead', 'failed'])

const DEFAULT_POLL_INTERVAL_MS = 2500

export function isTerminalStatus(status: string): boolean {
  return TERMINAL_STATUSES.has(status)
}

export interface Contradiction {
  claim_a: string
  claim_b: string
  critical: boolean
  kind: string
}

export interface SynthesisResult {
  response?: string
  decision?: 'safe' | 'risky' | 'inconclusive'
  evidence_refs?: string[]
  resolved_hypotheses_ids?: string[]
  unresolved_hypotheses_ids?: string[]
  contradictions?: Contradiction[]
  /** Unknown fields are tolerated so a newer payload never breaks rendering. */
  [key: string]: unknown
}

/** The persisted `InvestigationOutput` blob; unknown keys are tolerated on purpose. */
export interface PersistedResult {
  synthesis?: SynthesisResult
  submission_id?: string
  investigation_id?: string
  channel?: string
  status?: string
  response?: string
  decision?: 'safe' | 'risky' | 'inconclusive'
  evidence_refs?: string[]
  unresolved_hypotheses_ids?: string[]
  contradictions?: Contradiction[]
  [key: string]: unknown
}

export interface InvestigationStatusResponse {
  submission_id: string
  investigation_id: string | null
  status: string
  result: PersistedResult | null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function stringList(value: unknown): string[] | undefined {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : undefined
}

function contradictionList(value: unknown): Contradiction[] | undefined {
  return Array.isArray(value) ? (value.filter(isRecord) as unknown as Contradiction[]) : undefined
}

/**
 * The API persists `InvestigationOutput`, so the fields live under `synthesis`.
 * Top-level keys are accepted as a fallback so a payload shape change degrades
 * instead of blanking the result card.
 */
export function readSynthesis(result: unknown): SynthesisResult {
  if (!isRecord(result)) return {}

  const nested = isRecord(result.synthesis) ? result.synthesis : null
  const source = nested && Object.keys(nested).length > 0 ? nested : result

  const synthesis: SynthesisResult = {}
  if (typeof source.response === 'string') synthesis.response = source.response
  if (source.decision === 'safe' || source.decision === 'risky' || source.decision === 'inconclusive') {
    synthesis.decision = source.decision
  }
  const evidenceRefs = stringList(source.evidence_refs)
  if (evidenceRefs) synthesis.evidence_refs = evidenceRefs
  const resolved = stringList(source.resolved_hypotheses_ids)
  if (resolved) synthesis.resolved_hypotheses_ids = resolved
  const unresolved = stringList(source.unresolved_hypotheses_ids)
  if (unresolved) synthesis.unresolved_hypotheses_ids = unresolved
  const contradictions = contradictionList(source.contradictions)
  if (contradictions) synthesis.contradictions = contradictions

  return synthesis
}

export function getInvestigation(
  submissionId: string,
  signal?: AbortSignal,
): Promise<InvestigationStatusResponse> {
  const init: RequestInit = {}
  if (signal) init.signal = signal
  return request<InvestigationStatusResponse>(
    `/v1/investigations/${encodeURIComponent(submissionId)}`,
    init,
  )
}

function abortReason(): Error {
  if (typeof DOMException === 'function') return new DOMException('Aborted', 'AbortError')
  return new Error('Aborted')
}

function delay(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    if (signal?.aborted) {
      reject(abortReason())
      return
    }
    const onAbort = () => {
      clearTimeout(timer)
      signal?.removeEventListener('abort', onAbort)
      reject(abortReason())
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    signal?.addEventListener('abort', onAbort)
  })
}

export interface PollUntilTerminalOptions {
  signal?: AbortSignal
  intervalMs?: number
  onStatus?: (status: InvestigationStatusResponse) => void
}

/**
 * Fallback path once the SSE stream gives up: keeps asking for the persisted
 * status until it lands on a terminal one.
 */
export async function pollUntilTerminal(
  submissionId: string,
  options: PollUntilTerminalOptions = {},
): Promise<InvestigationStatusResponse> {
  const { signal, intervalMs = DEFAULT_POLL_INTERVAL_MS, onStatus } = options

  for (;;) {
    const status = await getInvestigation(submissionId, signal)
    onStatus?.(status)
    if (isTerminalStatus(status.status)) return status
    await delay(intervalMs, signal)
  }
}
