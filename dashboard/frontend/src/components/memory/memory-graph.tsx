import { useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'

import { Maximize, Minus, Plus } from 'lucide-react'

import { nodeMatchesQuery } from '@/components/memory/memory-graph-utils'
import type { LayoutMode } from '@/components/memory/memory-layout'
import { useGraphLayout } from '@/hooks/use-graph-layout'
import type {
  MemoryNetworkNode,
  MemoryNetworkPath,
  MemoryNetworkResponse,
} from '@/types'
import { buildScene } from './graph-scene'
import { GraphView, type GraphPointer } from './graph-view'

type MemoryGraphProps = {
  network: MemoryNetworkResponse
  selectedNodeId?: string | null
  focusedNodeId?: string | null
  searchFocusNodeId?: string | null
  searchQuery: string
  path: MemoryNetworkPath | null
  pinnedPositions: Record<string, { x: number; y: number }>
  layout: LayoutMode
  showEdgeLabels: boolean
  onLayoutChange: (layout: LayoutMode) => void
  onShowEdgeLabelsChange: (value: boolean) => void
  onSelectNode: (node: MemoryNetworkNode) => void
  onFocusNeighborhood: (nodeId: string) => void
  onResetFocus: () => void
  onSetPathStart: (nodeId: string) => void
  onSetPathEnd: (nodeId: string) => void
  onPinNode: (nodeId: string, point: { x: number; y: number }) => void
}

const buildNodeTooltipLines = (node: MemoryNetworkNode) => {
  if (node.is_notion) {
    return [
      node.is_conviction ? '[CONVICTION]' : 'Notion',
      node.label ?? node.id,
      `Confidence: ${(node.confidence ?? 0).toFixed(2)}`,
      `Reinforced: ${node.reinforcement_count ?? 0}`,
      `Sources: ${node.source_count ?? 0}`,
      node.emotion_tone ? `Emotion: ${node.emotion_tone}` : null,
    ].filter((line): line is string => Boolean(line))
  }

  return [
    node.category,
    node.content_preview ?? node.label ?? node.id,
    `Importance: ${node.importance ?? 0}`,
    `Decay: ${(node.decay ?? 0).toFixed(2)}`,
    `Access: ${node.access_count ?? 0}`,
    `Links: ${node.degree}`,
    node.tags && node.tags.length > 0
      ? `Tags: ${node.tags.map((tag) => `#${tag}`).join(' ')}`
      : null,
  ].filter((line): line is string => Boolean(line))
}

const ZOOM_STEP = 1.4
const PAN_STEP = 60

const controlClass =
  'flex h-8 w-8 items-center justify-center border-slate-700 bg-slate-950/90 text-slate-200 hover:bg-slate-800'

export const MemoryGraph = ({
  network,
  selectedNodeId,
  focusedNodeId,
  searchFocusNodeId,
  searchQuery,
  path,
  pinnedPositions,
  layout,
  showEdgeLabels,
  onLayoutChange,
  onShowEdgeLabelsChange,
  onSelectNode,
  onFocusNeighborhood,
  onResetFocus,
  onSetPathStart,
  onSetPathEnd,
  onPinNode,
}: MemoryGraphProps) => {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const minimapRef = useRef<HTMLCanvasElement>(null)
  const viewRef = useRef<GraphView | null>(null)
  const [contextMenu, setContextMenu] = useState<GraphPointer | null>(null)
  const [hover, setHover] = useState<GraphPointer | null>(null)

  const graph = useGraphLayout({
    network,
    layout,
    focusNodeId: focusedNodeId,
    pinnedPositions,
  })
  // While a new layout is computed, the previous graph stays on screen.
  const shownNetwork = graph?.network
  const scene = useMemo(
    () => (shownNetwork ? buildScene(shownNetwork) : null),
    [shownNetwork],
  )

  const emphasis = useMemo(() => {
    const searching = searchQuery.trim().length > 0
    const matches = new Set<number>()
    if (searching) {
      shownNetwork?.nodes.forEach((node, index) => {
        if (nodeMatchesQuery(node, searchQuery)) matches.add(index)
      })
    }
    const indexOf = (id: string | null | undefined) =>
      scene?.indexById.get(id ?? '') ?? -1
    const pathEdges = new Set<string>()
    for (const [source, target] of path?.edge_pairs ?? []) {
      pathEdges.add(`${indexOf(source)}:${indexOf(target)}`)
      pathEdges.add(`${indexOf(target)}:${indexOf(source)}`)
    }
    return {
      selected: indexOf(selectedNodeId),
      highlighted: new Set([
        ...matches,
        ...(path?.node_ids ?? []).map(indexOf),
        indexOf(focusedNodeId),
      ]),
      searching,
      matches,
      pathEdges,
      showEdgeLabels,
    }
  }, [
    focusedNodeId,
    path,
    scene,
    searchQuery,
    selectedNodeId,
    showEdgeLabels,
    shownNetwork,
  ])

  const nodeFor = (nodeId: string | undefined) => {
    const index = scene?.indexById.get(nodeId ?? '')
    return index == null ? undefined : shownNetwork?.nodes[index]
  }

  const handleClick = useEffectEvent((nodeId: string | null) => {
    setContextMenu(null)
    const node = nodeFor(nodeId ?? undefined)
    if (node) onSelectNode(node)
  })
  const handleDoubleClick = useEffectEvent((nodeId: string) => {
    setContextMenu(null)
    onFocusNeighborhood(nodeId)
  })

  useEffect(() => {
    if (!canvasRef.current || !minimapRef.current) return
    const view = new GraphView(canvasRef.current, minimapRef.current, {
      onClick: (nodeId) => handleClick(nodeId),
      onDoubleClick: (nodeId) => handleDoubleClick(nodeId),
      onContextMenu: setContextMenu,
      onHover: setHover,
    })
    viewRef.current = view
    return () => {
      view.destroy()
      viewRef.current = null
    }
  }, [])

  useEffect(() => {
    if (scene && graph) viewRef.current?.setGraph(scene, graph.positions)
  }, [graph, scene])

  useEffect(() => {
    viewRef.current?.setEmphasis(emphasis)
  }, [emphasis])

  useEffect(() => {
    viewRef.current?.fit()
  }, [focusedNodeId, layout])

  const targetNodeId = searchFocusNodeId ?? selectedNodeId
  useEffect(() => {
    if (targetNodeId) viewRef.current?.centerOn(targetNodeId)
  }, [targetNodeId])

  const handleKeyDown = (event: React.KeyboardEvent) => {
    const view = viewRef.current
    const actions: Record<string, () => void> = {
      '+': () => view?.zoomBy(ZOOM_STEP),
      '=': () => view?.zoomBy(ZOOM_STEP),
      '-': () => view?.zoomBy(1 / ZOOM_STEP),
      '0': () => view?.fit(),
      ArrowLeft: () => view?.panBy(PAN_STEP, 0),
      ArrowRight: () => view?.panBy(-PAN_STEP, 0),
      ArrowUp: () => view?.panBy(0, PAN_STEP),
      ArrowDown: () => view?.panBy(0, -PAN_STEP),
    }
    const action = actions[event.key]
    if (!action || event.ctrlKey || event.metaKey) return
    event.preventDefault()
    action()
  }

  const pinNode = (nodeId: string) => {
    const index = scene?.indexById.get(nodeId)
    if (index == null || !graph) return
    onPinNode(nodeId, {
      x: graph.positions[index * 2],
      y: graph.positions[index * 2 + 1],
    })
  }

  const hoveredNode = contextMenu ? undefined : nodeFor(hover?.nodeId)

  return (
    <div className="memory-graph-surface relative min-w-0 overflow-hidden rounded-xl border bg-gradient-to-br from-slate-950 via-slate-900 to-slate-800">
      <div className="flex flex-wrap items-center gap-2 border-b px-4 py-3 text-sm">
        <label className="flex items-center gap-2">
          <span className="text-slate-400 text-xs">Layout</span>
          <select
            value={layout}
            className="h-8 rounded-md border border-slate-700 bg-slate-950/70 px-2 text-sm text-slate-100"
            onChange={(event) =>
              onLayoutChange(event.currentTarget.value as LayoutMode)
            }
          >
            <option value="force">Force-directed</option>
            <option value="hierarchical">Hierarchical</option>
            <option value="radial">Radial</option>
          </select>
        </label>

        <label className="ml-auto flex items-center gap-2 text-xs">
          <input
            type="checkbox"
            checked={showEdgeLabels}
            onChange={(event) =>
              onShowEdgeLabelsChange(event.currentTarget.checked)
            }
          />
          <span>Show edge labels</span>
        </label>

        {focusedNodeId ? (
          <button
            type="button"
            className="rounded-md border border-slate-700 px-3 py-1.5 text-xs text-slate-100 hover:bg-slate-800"
            onClick={onResetFocus}
          >
            Return to full graph
          </button>
        ) : null}
      </div>

      <div className="relative h-[640px] w-full overflow-hidden">
        <canvas
          ref={canvasRef}
          role="img"
          tabIndex={0}
          aria-label={`Memory graph with ${network.nodes.length} nodes and ${network.edges.length} edges. Use the search box to select a node.`}
          className="block h-full w-full touch-none focus-visible:outline-2 focus-visible:-outline-offset-2"
          onKeyDown={handleKeyDown}
        />
        <div className="absolute bottom-3 left-3 divide-y divide-slate-700 overflow-hidden rounded-md border border-slate-700">
          <button
            type="button"
            aria-label="Zoom in"
            className={controlClass}
            onClick={() => viewRef.current?.zoomBy(ZOOM_STEP)}
          >
            <Plus className="h-4 w-4" />
          </button>
          <button
            type="button"
            aria-label="Zoom out"
            className={controlClass}
            onClick={() => viewRef.current?.zoomBy(1 / ZOOM_STEP)}
          >
            <Minus className="h-4 w-4" />
          </button>
          <button
            type="button"
            aria-label="Fit graph to view"
            className={controlClass}
            onClick={() => viewRef.current?.fit()}
          >
            <Maximize className="h-4 w-4" />
          </button>
        </div>
        <canvas
          ref={minimapRef}
          aria-hidden
          className="absolute right-3 bottom-3 h-[110px] w-[160px] cursor-pointer touch-none rounded-md border border-slate-600 bg-slate-950/90"
        />
        {graph?.settled ? null : (
          <p
            role="status"
            className="pointer-events-none absolute top-3 left-3 rounded bg-slate-950/80 px-2 py-1 text-xs text-slate-300"
          >
            Arranging nodes...
          </p>
        )}

        {hover && hoveredNode ? (
          <div
            role="tooltip"
            className="bg-popover text-popover-foreground pointer-events-none absolute z-30 w-max max-w-64 min-w-48 rounded-lg border px-3 py-2 text-left text-[11px] leading-relaxed shadow-xl"
            style={{
              left: `clamp(8rem, ${hover.x}px, calc(100% - 8rem))`,
              top: hover.y,
              transform:
                hover.y > 200
                  ? 'translate(-50%, calc(-100% - 14px))'
                  : 'translate(-50%, 18px)',
            }}
          >
            {buildNodeTooltipLines(hoveredNode).map((line) => (
              <p key={line}>{line}</p>
            ))}
          </div>
        ) : null}

        {contextMenu ? (
          <div
            className="bg-popover text-popover-foreground absolute z-20 w-44 rounded-lg border p-1 shadow-lg"
            style={{
              left: `min(${contextMenu.x}px, calc(100% - 11.5rem))`,
              top: `min(${contextMenu.y}px, calc(100% - 10rem))`,
            }}
          >
            <button
              type="button"
              className="hover:bg-muted flex w-full rounded-md px-3 py-2 text-left text-sm"
              onClick={() => {
                pinNode(contextMenu.nodeId)
                setContextMenu(null)
              }}
            >
              Pin this node
            </button>
            <button
              type="button"
              className="hover:bg-muted flex w-full rounded-md px-3 py-2 text-left text-sm"
              onClick={() => {
                onFocusNeighborhood(contextMenu.nodeId)
                onLayoutChange('radial')
                setContextMenu(null)
              }}
            >
              Show neighborhood
            </button>
            <button
              type="button"
              className="hover:bg-muted flex w-full rounded-md px-3 py-2 text-left text-sm"
              onClick={() => {
                onSetPathStart(contextMenu.nodeId)
                setContextMenu(null)
              }}
            >
              Set path start
            </button>
            <button
              type="button"
              className="hover:bg-muted flex w-full rounded-md px-3 py-2 text-left text-sm"
              onClick={() => {
                onSetPathEnd(contextMenu.nodeId)
                setContextMenu(null)
              }}
            >
              Set path end
            </button>
          </div>
        ) : null}
      </div>
    </div>
  )
}
