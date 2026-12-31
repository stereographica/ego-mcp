import {
  getEdgeDashArray,
  getEdgeStroke,
  getEdgeStrokeWidth,
  getNodeBorderColor,
  getNodeFillColor,
  getNodeTextColor,
  wasAccessedRecently,
} from '@/components/memory/memory-graph-palette'
import { nodeRadius } from '@/components/memory/memory-graph-utils'
import type { MemoryNetworkResponse } from '@/types'

export type SceneNode = {
  id: string
  label: string
  radius: number
  fill: string
  border: string
  text: string
  hexagon: boolean
  conviction: boolean
  isPrivate: boolean
  recent: boolean
  opacity: number
}

/** Edges that share a stroke style, drawn with a single path. */
export type EdgeGroup = {
  linkType: string
  color: string
  dash: number[]
  width: number
  opacity: number
  directed: boolean
  /** Node indices, two per edge. */
  ends: number[]
}

export type GraphScene = {
  nodes: SceneNode[]
  radii: Float32Array
  indexById: Map<string, number>
  edgeGroups: EdgeGroup[]
  edgeCount: number
  /** Node indices from most to least connected; labels are placed in turn. */
  byDegree: number[]
}

const UNDIRECTED = new Set(['related', 'similar', 'notion_related'])

/** Confidence is drawn in steps so that edges can share a path. */
const CONFIDENCE_STEPS = 4

export const buildScene = (network: MemoryNetworkResponse): GraphScene => {
  const nodes = network.nodes.map((node): SceneNode => {
    const fill = getNodeFillColor(node)
    return {
      id: node.id,
      label: node.label ?? node.id,
      radius: nodeRadius(node),
      fill,
      border: getNodeBorderColor(node, fill),
      text: getNodeTextColor(fill),
      hexagon: node.is_notion,
      conviction: Boolean(node.is_conviction),
      isPrivate: Boolean(node.is_private),
      recent: !node.is_notion && wasAccessedRecently(node.last_accessed),
      opacity: !node.is_notion && (node.decay ?? 1) < 0.3 ? 0.4 : 1,
    }
  })
  const indexById = new Map(nodes.map((node, index) => [node.id, index]))

  const groups = new Map<string, EdgeGroup>()
  let edgeCount = 0
  for (const edge of network.edges) {
    const source = indexById.get(edge.source)
    const target = indexById.get(edge.target)
    if (source == null || target == null || source === target) continue
    const step = Math.ceil((edge.confidence ?? 0.4) * CONFIDENCE_STEPS)
    const key = `${edge.link_type}:${step}`
    let group = groups.get(key)
    if (!group) {
      const confidence = step / CONFIDENCE_STEPS
      group = {
        linkType: edge.link_type,
        color: getEdgeStroke(edge.link_type),
        dash: (getEdgeDashArray(edge.link_type) ?? '')
          .split(' ')
          .filter(Boolean)
          .map(Number),
        width: getEdgeStrokeWidth(edge.link_type, confidence),
        opacity: Math.max(0.2, confidence),
        directed: !UNDIRECTED.has(edge.link_type),
        ends: [],
      }
      groups.set(key, group)
    }
    group.ends.push(source, target)
    edgeCount += 1
  }

  return {
    nodes,
    radii: Float32Array.from(nodes, (node) => node.radius),
    indexById,
    edgeGroups: [...groups.values()],
    edgeCount,
    byDegree: network.nodes
      .map((_, index) => index)
      .sort(
        (left, right) =>
          network.nodes[right].degree - network.nodes[left].degree,
      ),
  }
}
