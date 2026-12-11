import { Button } from '@heroui/react'
import { useId, useState } from 'react'
import type { PointerEvent } from 'react'
import type { IdeaRelation, Neighborhood } from './api'

export const relationLabels: Record<IdeaRelation, string> = {
  is_a: '上下位', composed_of: '组成', depends_on: '依赖', derived_from: '衍生',
  complements: '互补', applied_in: '论文应用',
}

export function LocalGraph({ graph, onSelect }: { graph: Neighborhood; onSelect: (id: string) => void }) {
  const [zoom, setZoom] = useState(1)
  const [shift, setShift] = useState({ x: 0, y: 0 })
  const [drag, setDrag] = useState<{ id: number; x: number; y: number } | null>(null)
  const arrow = useId()
  const count = graph.ideas.length - 1
  const positions = new Map(graph.ideas.map((node, index) => {
    const angle = (index - 1) * 2 * Math.PI / Math.max(count, 1) - Math.PI / 2
    return [node.id, index ? {
      x: 340 + (count > 10 && index % 2 ? 185 : 255) * Math.cos(angle),
      y: 210 + (count > 10 && index % 2 ? 106 : 151) * Math.sin(angle),
    } : { x: 340, y: 210 }]
  }))
  function move(event: PointerEvent<SVGSVGElement>) {
    if (drag?.id !== event.pointerId) return
    const ratio = 680 / event.currentTarget.getBoundingClientRect().width
    setShift({ x: (event.clientX - drag.x) * ratio, y: (event.clientY - drag.y) * ratio })
  }
  function scale(amount: number) {
    setZoom((current) => Math.max(0.5, Math.min(3, current + amount)))
  }
  return <div className="local-graph">
    <div className="graph-tools">
      <Button variant="outline" size="sm" onPress={() => scale(-0.2)} aria-label="缩小关系图">−</Button>
      <Button variant="outline" size="sm" onPress={() => scale(0.2)} aria-label="放大关系图">＋</Button>
      <Button variant="outline" size="sm" onPress={() => { setZoom(1); setShift({ x: 0, y: 0 }) }}>复位</Button>
    </div>
    <svg viewBox="0 0 680 420" aria-label="局部思想关系图" className={drag ? 'dragging' : ''}
      onPointerDown={(event) => {
        if ((event.target as Element).closest('[data-graph-node]')) return
        const ratio = event.currentTarget.getBoundingClientRect().width / 680
        event.currentTarget.setPointerCapture(event.pointerId)
        setDrag({ id: event.pointerId, x: event.clientX - shift.x * ratio, y: event.clientY - shift.y * ratio })
      }} onPointerMove={move} onPointerUp={() => setDrag(null)} onPointerCancel={() => setDrag(null)}
      onLostPointerCapture={() => setDrag(null)}>
      <defs><marker id={arrow} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
        <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--muted)" />
      </marker></defs>
      <g transform={`translate(${shift.x} ${shift.y}) translate(340 210) scale(${zoom}) translate(-340 -210)`}>
        {graph.relations.map(([from, to, relation], index) => {
          const a = positions.get(from)!
          const b = positions.get(to)!
          const dx = b.x - a.x
          const dy = b.y - a.y
          const edge = Math.max(Math.abs(dx) / 59, Math.abs(dy) / 18)
          return <g key={`${from}:${to}:${relation}`} className={`graph-edge edge-${relation}`}>
            <line x1={a.x + dx / edge} y1={a.y + dy / edge} x2={b.x - dx / edge} y2={b.y - dy / edge}
              markerEnd={relation === 'complements' ? undefined : `url(#${arrow})`} />
            <text x={(a.x + b.x) / 2} y={(a.y + b.y) / 2 - (index % 2 ? -8 : 5)}>{relationLabels[relation]}</text>
          </g>
        })}
        {graph.ideas.map((node, index) => {
          const point = positions.get(node.id)!
          return <g key={node.id} data-graph-node="" role="button" tabIndex={0} aria-label={node.name}
            className={`graph-node ${index ? '' : 'graph-center'} ${node.level === 3 ? 'graph-application' : ''}`}
            transform={`translate(${point.x} ${point.y})`} onClick={() => onSelect(node.id)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault()
                onSelect(node.id)
              }
            }}>
            <title>{node.name}</title><rect x="-57" y="-16" width="114" height="32" rx="7" />
            <text y="4">{node.name.length > 14 ? node.name.slice(0, 12) + '…' : node.name}</text>
          </g>
        })}
      </g>
    </svg>
  </div>
}
