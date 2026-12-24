/**
 * Static architecture the workspace renders. It is deliberately fixed: SSE
 * events only change node status, never the shape of the graph.
 */
export const AGENT_GRAPH_NODES = [
  { id: 'intake', label: 'Intake', edges: ['orchestrator'] },
  {
    id: 'orchestrator',
    label: 'Orchestrator',
    edges: ['artifact-extraction', 'entity-extraction', 'web-worker', 'apk-worker', 'document-worker'],
  },
  { id: 'artifact-extraction', label: 'Artifact extraction', edges: ['verifier'] },
  { id: 'entity-extraction', label: 'Entity extraction', edges: ['verifier'] },
  { id: 'web-worker', label: 'Web worker', edges: ['verifier'] },
  { id: 'apk-worker', label: 'APK worker', edges: ['verifier'] },
  { id: 'document-worker', label: 'Document worker', edges: ['verifier'] },
  { id: 'verifier', label: 'Verifier', edges: ['synthesis'] },
  { id: 'synthesis', label: 'Synthesis', edges: ['result'] },
  { id: 'result', label: 'Result', edges: [] },
] as const

export type GraphNodeStatus = 'idle' | 'active' | 'done' | 'failed'

export interface GraphNodeStatusUpdate {
  nodeId: string
  status: GraphNodeStatus
}

/** The slice of an SSE envelope the mapper is allowed to see. */
export interface AgentGraphEvent {
  event_type?: string
  stage?: string | null
  node_name?: string | null
  [key: string]: unknown
}

const NODE_BY_NAME: Record<string, string> = {
  orchestrator: 'orchestrator',
  web_agent: 'web-worker',
  apk_agent: 'apk-worker',
  artifact_agent: 'document-worker',
  entity_extractor: 'entity-extraction',
  verifier: 'verifier',
  synthesis: 'synthesis',
}

const NODE_BY_STAGE: Record<string, string> = {
  received: 'intake',
  queued: 'intake',
  started: 'orchestrator',
  planning: 'orchestrator',
  artifacts: 'artifact-extraction',
  extracted: 'entity-extraction',
  evidence: 'verifier',
  hypotheses: 'verifier',
  verifying: 'verifier',
  synthesizing: 'synthesis',
  completed: 'result',
}

function statusForEventType(eventType: string | undefined): GraphNodeStatus {
  if (eventType === 'completed') return 'done'
  if (eventType === 'failed') return 'failed'
  return 'active'
}

/**
 * Single typed boundary between raw SSE payloads and the graph. Anything not
 * on the allowlists returns null, so tool arguments, prompts and free-form
 * details can never reach the canvas.
 */
export function mapAgentGraphEvent(event: AgentGraphEvent): GraphNodeStatusUpdate | null {
  const nodeName = typeof event.node_name === 'string' ? event.node_name : null
  const stage = typeof event.stage === 'string' ? event.stage : null

  const nodeId = (nodeName && NODE_BY_NAME[nodeName]) || (stage && NODE_BY_STAGE[stage]) || null
  if (!nodeId) return null

  return { nodeId, status: statusForEventType(event.event_type) }
}
