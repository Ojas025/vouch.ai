import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { AgentGraphPanel } from './AgentGraphPanel'
import { AGENT_GRAPH_NODES, mapAgentGraphEvent } from '../graph/agentGraph'

describe('AgentGraphPanel', () => {
  it('renders every node of the static architecture', () => {
    render(<AgentGraphPanel graph={{}} />)

    for (const node of AGENT_GRAPH_NODES) {
      expect(screen.getByText(node.label)).toBeInTheDocument()
    }
    expect(screen.getAllByRole('listitem')).toHaveLength(AGENT_GRAPH_NODES.length + 4)
  })

  it('marks the node the mapper selected', () => {
    render(<AgentGraphPanel graph={{ 'web-worker': 'active' }} />)

    const node = screen.getByText('Web worker').closest('li')
    expect(node).toHaveAttribute('data-status', 'active')
    expect(node).toHaveTextContent('Running')
  })

  it('marks failed and completed nodes', () => {
    render(<AgentGraphPanel graph={{ 'apk-worker': 'failed', result: 'done' }} />)

    expect(screen.getByText('APK worker').closest('li')).toHaveAttribute('data-status', 'failed')
    expect(screen.getByText('Result').closest('li')).toHaveAttribute('data-status', 'done')
  })

  it('never renders event payloads, only ids and statuses', () => {
    const update = mapAgentGraphEvent({
      event_type: 'processing',
      stage: 'investigating',
      node_name: 'web_agent',
      message: 'Looking up a private record',
      details: { tool: 'web_search', query: 'confidential' },
    })

    render(<AgentGraphPanel graph={{ [update!.nodeId]: update!.status }} />)

    const text = screen.getByTestId('agent-graph').textContent ?? ''
    expect(text).not.toContain('confidential')
    expect(text).not.toContain('web_search')
    expect(text).not.toContain('Looking up')
    expect(text).not.toContain('details')
  })

  it('draws an edge for every link in the architecture', () => {
    const { container } = render(<AgentGraphPanel graph={{}} />)

    const paths = container.querySelectorAll('path.graph-edge')
    const expected = AGENT_GRAPH_NODES.reduce((total, node) => total + node.edges.length, 0)
    expect(paths).toHaveLength(expected)
    for (const path of paths) {
      expect(path.getAttribute('d')).toMatch(/^M \d+/)
    }
  })
})
