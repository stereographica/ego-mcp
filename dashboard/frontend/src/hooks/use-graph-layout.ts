import { useEffect, useRef, useState } from 'react'

import {
  runLayout,
  type LayoutInput,
  type LayoutMode,
  type LayoutPoint,
  type Positions,
} from '@/components/memory/memory-layout'
import type { LayoutMessage } from '@/components/memory/memory-layout.worker'
import { nodeRadius } from '@/components/memory/memory-graph-utils'
import type { MemoryNetworkResponse } from '@/types'

type UseGraphLayoutOptions = {
  network: MemoryNetworkResponse
  layout: LayoutMode
  focusNodeId?: string | null
  pinnedPositions: Record<string, LayoutPoint>
}

/** Positions always belong to `network`, which can lag behind the prop. */
export type GraphLayout = {
  network: MemoryNetworkResponse
  positions: Positions
  settled: boolean
}

const buildInput = (
  { network, layout, focusNodeId, pinnedPositions }: UseGraphLayoutOptions,
  known: Map<string, LayoutPoint>,
): LayoutInput => {
  const indexById = new Map(
    network.nodes.map((node, index) => [node.id, index]),
  )
  const links: LayoutInput['links'] = []
  const confidences: number[] = []
  for (const edge of network.edges) {
    const source = indexById.get(edge.source)
    const target = indexById.get(edge.target)
    if (source == null || target == null || source === target) continue
    links.push([source, target])
    confidences.push(edge.confidence ?? 0.5)
  }
  return {
    mode: layout,
    focusIndex: indexById.get(focusNodeId ?? '') ?? -1,
    radii: network.nodes.map(nodeRadius),
    isNotion: network.nodes.map((node) => node.is_notion),
    links,
    confidences,
    seeds: network.nodes.map((node) => known.get(node.id) ?? null),
    pins: network.nodes.map((node) => pinnedPositions[node.id] ?? null),
  }
}

/** Lays the graph out in a worker, reporting progress until it settles. */
export const useGraphLayout = ({
  network,
  layout,
  focusNodeId,
  pinnedPositions,
}: UseGraphLayoutOptions): GraphLayout | null => {
  const [result, setResult] = useState<GraphLayout | null>(null)
  // Last force-directed position of each node, so filtering does not reshuffle.
  const knownRef = useRef(new Map<string, LayoutPoint>())

  useEffect(() => {
    const input = buildInput(
      { network, layout, focusNodeId, pinnedPositions },
      knownRef.current,
    )
    const isForce =
      layout === 'force' || (layout === 'radial' && input.focusIndex < 0)
    let disposed = false

    const publish = ({ positions, settled }: LayoutMessage) => {
      if (disposed) return
      if (isForce) {
        network.nodes.forEach((node, index) => {
          knownRef.current.set(node.id, {
            x: positions[index * 2],
            y: positions[index * 2 + 1],
          })
        })
      }
      setResult({ network, positions, settled })
    }

    if (typeof Worker === 'undefined') {
      let latest: Positions | null = null
      for (const positions of runLayout(input)) latest = positions
      const positions = latest
      if (positions) {
        queueMicrotask(() => publish({ positions, settled: true }))
      }
      return () => {
        disposed = true
      }
    }

    const worker = new Worker(
      new URL('../components/memory/memory-layout.worker.ts', import.meta.url),
      { type: 'module' },
    )
    worker.onmessage = (event: MessageEvent<LayoutMessage>) =>
      publish(event.data)
    worker.postMessage(input)
    return () => {
      disposed = true
      worker.terminate()
    }
  }, [focusNodeId, layout, network, pinnedPositions])

  return result
}
