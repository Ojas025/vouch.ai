import { describe, expect, it } from 'vitest'
import { AGENT_GRAPH_NODES, mapAgentGraphEvent } from './agentGraph'

describe('AGENT_GRAPH_NODES', () => {
  it('ships the static architecture the workspace renders', () => {
    expect(AGENT_GRAPH_NODES.map((n) => n.id)).toEqual([
      'intake',
      'orchestrator',
      'artifact-extraction',
      'entity-extraction',
      'web-worker',
      'apk-worker',
      'document-worker',
      'verifier',
      'synthesis',
      'result',
    ])
  })

  it('gives every node a display label', () => {
    expect(AGENT_GRAPH_NODES.every((n) => n.label.length > 0)).toBe(true)
  })

  it('only wires edges between nodes that exist', () => {
    const ids = new Set(AGENT_GRAPH_NODES.map((n) => n.id))
    const edges = AGENT_GRAPH_NODES.flatMap((n) => n.edges)
    expect(edges.every((e) => ids.has(e))).toBe(true)
  })
})

describe('mapAgentGraphEvent', () => {
  it('routes agent node names onto their graph nodes', () => {
    expect(mapAgentGraphEvent({ event_type: 'processing', node_name: 'orchestrator' })).toEqual({
      nodeId: 'orchestrator',
      status: 'active',
    })
    expect(mapAgentGraphEvent({ event_type: 'processing', node_name: 'web_agent' })).toEqual({
      nodeId: 'web-worker',
      status: 'active',
    })
    expect(mapAgentGraphEvent({ event_type: 'processing', node_name: 'apk_agent' })).toEqual({
      nodeId: 'apk-worker',
      status: 'active',
    })
    expect(mapAgentGraphEvent({ event_type: 'processing', node_name: 'artifact_agent' })).toEqual({
      nodeId: 'document-worker',
      status: 'active',
    })
    expect(mapAgentGraphEvent({ event_type: 'processing', node_name: 'verifier' })).toEqual({
      nodeId: 'verifier',
      status: 'active',
    })
    expect(mapAgentGraphEvent({ event_type: 'processing', node_name: 'synthesis' })).toEqual({
      nodeId: 'synthesis',
      status: 'active',
    })
  })

  it('falls back to the stage when no node name is available', () => {
    expect(mapAgentGraphEvent({ event_type: 'processing', stage: 'received' })).toEqual({
      nodeId: 'intake',
      status: 'active',
    })
    expect(mapAgentGraphEvent({ event_type: 'processing', stage: 'artifacts' })).toEqual({
      nodeId: 'artifact-extraction',
      status: 'active',
    })
    expect(mapAgentGraphEvent({ event_type: 'processing', stage: 'extracted' })).toEqual({
      nodeId: 'entity-extraction',
      status: 'active',
    })
    expect(mapAgentGraphEvent({ event_type: 'processing', stage: 'verifying' })).toEqual({
      nodeId: 'verifier',
      status: 'active',
    })
    expect(mapAgentGraphEvent({ event_type: 'processing', stage: 'synthesizing' })).toEqual({
      nodeId: 'synthesis',
      status: 'active',
    })
  })

  it('completes the result node on a completed event', () => {
    expect(mapAgentGraphEvent({ event_type: 'completed', stage: 'completed' })).toEqual({
      nodeId: 'result',
      status: 'done',
    })
  })

  it('marks the named node failed on a failed event', () => {
    expect(mapAgentGraphEvent({ event_type: 'failed', node_name: 'web_agent' })).toEqual({
      nodeId: 'web-worker',
      status: 'failed',
    })
  })

  it('returns null for a node name it does not know', () => {
    expect(mapAgentGraphEvent({ event_type: 'processing', node_name: 'brand_new_agent' })).toBeNull()
  })

  it('returns null for a stage it does not know', () => {
    expect(mapAgentGraphEvent({ event_type: 'processing', stage: 'teleporting' })).toBeNull()
  })

  it('returns null when neither node name nor stage maps anywhere', () => {
    expect(mapAgentGraphEvent({ event_type: 'artifact_progress' })).toBeNull()
    expect(mapAgentGraphEvent({ event_type: 'mystery_event', stage: 'mystery' })).toBeNull()
  })

  it('exposes only the node id and status, never the raw event', () => {
    const update = mapAgentGraphEvent({
      event_type: 'processing',
      stage: 'investigating',
      node_name: 'web_agent',
      details: { tool: 'web_search', query: 'secret' },
      message: 'internal narration',
    })

    expect(update).not.toBeNull()
    expect(Object.keys(update ?? {}).sort()).toEqual(['nodeId', 'status'])
  })
})
