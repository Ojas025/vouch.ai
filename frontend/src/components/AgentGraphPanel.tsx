import { useEffect, useRef } from 'react'
import { gsap } from 'gsap'
import { AGENT_GRAPH_NODES, type GraphNodeStatus } from '../graph/agentGraph'
import { useMediaQuery } from '../hooks/useMediaQuery'

/** Design units. Positions are converted to percentages so the canvas scales with its column. */
const CANVAS_WIDTH = 460
const CANVAS_HEIGHT = 570
const NODE_WIDTH = 180
const NODE_HEIGHT = 40
/** Vertical channel between the centre column and the worker column. */
const BUS_X = 237

/** Fixed coordinates keep the architecture readable; events never move nodes. */
const POSITIONS: Record<string, { x: number; y: number }> = {
  intake: { x: 130, y: 24 },
  orchestrator: { x: 130, y: 74 },
  'artifact-extraction': { x: 345, y: 138 },
  'entity-extraction': { x: 345, y: 196 },
  'web-worker': { x: 345, y: 254 },
  'apk-worker': { x: 345, y: 312 },
  'document-worker': { x: 345, y: 370 },
  verifier: { x: 130, y: 434 },
  synthesis: { x: 130, y: 486 },
  result: { x: 130, y: 538 },
}

const STATE_LABELS: Record<GraphNodeStatus, string> = {
  idle: 'Waiting',
  active: 'Running',
  done: 'Done',
  failed: 'Failed',
}

const LEGEND: { status: GraphNodeStatus; label: string }[] = [
  { status: 'idle', label: 'Waiting' },
  { status: 'active', label: 'Running' },
  { status: 'done', label: 'Done' },
  { status: 'failed', label: 'Failed' },
]

function percent(value: number, total: number): string {
  return `${((value / total) * 100).toFixed(3)}%`
}

/** Orthogonal link that runs through the bus channel so it never crosses a card. */
function edgePath(fromId: string, toId: string): string {
  const from = POSITIONS[fromId]
  const to = POSITIONS[toId]
  if (!from || !to) return ''

  const startY = from.y + NODE_HEIGHT / 2
  const endY = to.y - NODE_HEIGHT / 2

  if (from.x === to.x) return `M ${from.x} ${startY} L ${to.x} ${endY}`
  return `M ${from.x} ${startY} L ${BUS_X} ${startY} L ${BUS_X} ${endY} L ${to.x} ${endY}`
}

export interface AgentGraphPanelProps {
  graph: Record<string, GraphNodeStatus>
}

export function AgentGraphPanel({ graph }: AgentGraphPanelProps) {
  const nodeRefs = useRef<Record<string, HTMLLIElement | null>>({})
  const previous = useRef<Record<string, GraphNodeStatus>>({})
  const reduceMotion = useMediaQuery('(prefers-reduced-motion: reduce)')

  useEffect(() => {
    if (reduceMotion) return

    for (const node of AGENT_GRAPH_NODES) {
      const next = graph[node.id] ?? 'idle'
      const before = previous.current[node.id] ?? 'idle'
      previous.current[node.id] = next
      if (before === next) continue

      const element = nodeRefs.current[node.id]
      if (!element) continue
      gsap.fromTo(element, { scale: 0.94 }, { scale: 1, duration: 0.2, ease: 'power2.out', overwrite: true })
    }
  }, [graph, reduceMotion])

  return (
    <section className="panel panel--graph" data-testid="panel-graph" aria-label="Agent graph">
      <header className="panel-head">
        <h2>Agent graph</h2>
      </header>

      <div className="panel-body panel-body--graph">
        <div className="graph-canvas" data-testid="agent-graph">
          <svg
            className="graph-edges"
            viewBox={`0 0 ${CANVAS_WIDTH} ${CANVAS_HEIGHT}`}
            preserveAspectRatio="none"
            aria-hidden="true"
            focusable="false"
          >
            {AGENT_GRAPH_NODES.flatMap((node) =>
              node.edges.map((target) => (
                <path key={`${node.id}-${target}`} className="graph-edge" d={edgePath(node.id, target)} />
              )),
            )}
          </svg>

          <ol className="graph-nodes">
            {AGENT_GRAPH_NODES.map((node) => {
              const position = POSITIONS[node.id]
              const status = graph[node.id] ?? 'idle'
              return (
                <li
                  key={node.id}
                  ref={(element) => {
                    nodeRefs.current[node.id] = element
                  }}
                  className={`graph-node graph-node--${status}`}
                  data-status={status}
                  style={{
                    left: percent(position.x - NODE_WIDTH / 2, CANVAS_WIDTH),
                    top: percent(position.y - NODE_HEIGHT / 2, CANVAS_HEIGHT),
                    width: percent(NODE_WIDTH, CANVAS_WIDTH),
                    height: percent(NODE_HEIGHT, CANVAS_HEIGHT),
                  }}
                >
                  <span className="graph-node-label">{node.label}</span>
                  <span className="graph-node-state">{STATE_LABELS[status]}</span>
                </li>
              )
            })}
          </ol>
        </div>

        <ul className="graph-legend">
          {LEGEND.map((item) => (
            <li key={item.status} className={`graph-legend-item graph-legend-item--${item.status}`}>
              <span className="graph-swatch" aria-hidden="true" />
              {item.label}
            </li>
          ))}
        </ul>
      </div>
    </section>
  )
}
