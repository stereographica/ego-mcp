import {
  visibleBounds,
  type Bounds,
  type Camera,
  type Size,
} from '@/components/memory/graph-camera'
import type { GraphScene, SceneNode } from '@/components/memory/graph-scene'
import { SEARCH_HIGHLIGHT_COLOR } from '@/components/memory/memory-graph-palette'

export type GraphEmphasis = {
  selected: number
  /** Nodes with a highlight ring: search matches, path and focus. */
  highlighted: ReadonlySet<number>
  /** While searching, every other node is dimmed. */
  searching: boolean
  matches: ReadonlySet<number>
  /** `${source}:${target}` for both directions of each path edge. */
  pathEdges: ReadonlySet<string>
  showEdgeLabels: boolean
}

export type Frame = {
  scene: GraphScene
  positions: Float32Array
  camera: Camera
  size: Size
  emphasis: GraphEmphasis
}

const TAU = Math.PI * 2
const PATH_COLOR = '#f59e0b'
const LABEL_COLOR = '#e2e8f0'
const FONT = 'Inter, system-ui, sans-serif'
/** A node this large on screen has room for its label. */
const INNER_LABEL_RADIUS = 14
const MAX_OUTER_LABELS = 24
/** Behind translucent nodes, so that edges do not show through them. */
const BACKDROP = '#0f172a'
const MAX_EDGE_LABELS = 200
/** Beyond this many edges in view, strokes fade so that nodes stay readable. */
const FULL_OPACITY_EDGES = 1500

const contains = (bounds: Bounds, x: number, y: number, radius: number) =>
  x + radius >= bounds.x0 &&
  x - radius <= bounds.x1 &&
  y + radius >= bounds.y0 &&
  y - radius <= bounds.y1

const nodePath = (
  path: CanvasPath,
  node: SceneNode,
  x: number,
  y: number,
  radius: number,
) => {
  if (!node.hexagon) {
    path.moveTo(x + radius, y)
    path.arc(x, y, radius, 0, TAU)
    return
  }
  path.moveTo(x + radius, y)
  path.lineTo(x + radius / 2, y + radius)
  path.lineTo(x - radius / 2, y + radius)
  path.lineTo(x - radius, y)
  path.lineTo(x - radius / 2, y - radius)
  path.lineTo(x + radius / 2, y - radius)
  path.closePath()
}

const arrowPath = (
  path: CanvasPath,
  x1: number,
  y1: number,
  x2: number,
  y2: number,
  targetRadius: number,
) => {
  const length = Math.hypot(x2 - x1, y2 - y1)
  if (length <= targetRadius) return
  const ux = (x2 - x1) / length
  const uy = (y2 - y1) / length
  const tipX = x2 - ux * (targetRadius + 2)
  const tipY = y2 - uy * (targetRadius + 2)
  const baseX = tipX - ux * 9
  const baseY = tipY - uy * 9
  path.moveTo(tipX, tipY)
  path.lineTo(baseX - uy * 4.5, baseY + ux * 4.5)
  path.lineTo(baseX + uy * 4.5, baseY - ux * 4.5)
  path.closePath()
}

const drawEdges = (ctx: CanvasRenderingContext2D, frame: Frame) => {
  const { scene, positions, camera, size, emphasis } = frame
  const view = visibleBounds(camera, size)
  const detailed = camera.k > 0.35
  const highlighted = new Path2D()
  const labels: { text: string; x: number; y: number }[] = []
  const batches: {
    group: GraphScene['edgeGroups'][number]
    lines: Path2D
    arrows: Path2D
  }[] = []
  let visible = 0

  for (const group of scene.edgeGroups) {
    const lines = new Path2D()
    const arrows = new Path2D()
    for (let i = 0; i < group.ends.length; i += 2) {
      const source = group.ends[i]
      const target = group.ends[i + 1]
      const x1 = positions[source * 2]
      const y1 = positions[source * 2 + 1]
      const x2 = positions[target * 2]
      const y2 = positions[target * 2 + 1]
      if (
        Math.max(x1, x2) < view.x0 ||
        Math.min(x1, x2) > view.x1 ||
        Math.max(y1, y2) < view.y0 ||
        Math.min(y1, y2) > view.y1
      ) {
        continue
      }
      visible += 1
      const onPath =
        emphasis.pathEdges.size > 0 &&
        emphasis.pathEdges.has(`${source}:${target}`)
      const line = onPath ? highlighted : lines
      line.moveTo(x1, y1)
      line.lineTo(x2, y2)
      if (group.directed && detailed) {
        arrowPath(arrows, x1, y1, x2, y2, scene.radii[target])
      }
      if (
        emphasis.showEdgeLabels &&
        detailed &&
        labels.length < MAX_EDGE_LABELS
      ) {
        labels.push({
          text: group.linkType,
          x: (x1 + x2) / 2,
          y: (y1 + y2) / 2,
        })
      }
    }
    batches.push({ group, lines, arrows })
  }

  const crowding =
    Math.max(0.2, Math.min(1, FULL_OPACITY_EDGES / visible)) *
    (emphasis.searching ? 0.4 : 1)
  for (const { group, lines, arrows } of batches) {
    ctx.globalAlpha = group.opacity * crowding
    ctx.strokeStyle = group.color
    ctx.fillStyle = group.color
    ctx.lineWidth = Math.max(group.width * Math.sqrt(crowding), 0.6 / camera.k)
    ctx.setLineDash(detailed ? group.dash : [])
    ctx.stroke(lines)
    ctx.fill(arrows)
  }
  ctx.setLineDash([])
  ctx.globalAlpha = 1
  ctx.strokeStyle = PATH_COLOR
  ctx.lineWidth = Math.max(4, 3 / camera.k)
  ctx.stroke(highlighted)
  return labels
}

const drawNodes = (ctx: CanvasRenderingContext2D, frame: Frame) => {
  const { scene, positions, camera, size, emphasis } = frame
  const view = visibleBounds(camera, size)
  // Zoomed out, a node never gets smaller than a visible dot.
  const minRadius = 1.6 / camera.k
  const bordered = camera.k > 0.25
  const visible: number[] = []
  const batches = new Map<
    string,
    { path: Path2D; node: SceneNode; opacity: number }
  >()
  const recent = new Path2D()
  const rings = new Path2D()
  const ringWidth = Math.max(4, 2 / camera.k)

  scene.nodes.forEach((node, index) => {
    const x = positions[index * 2]
    const y = positions[index * 2 + 1]
    const radius = Math.max(node.radius, minRadius)
    if (!contains(view, x, y, radius + 8)) return
    visible.push(index)
    const dimmed = emphasis.searching && !emphasis.matches.has(index)
    const opacity = dimmed ? 0.15 : node.opacity
    const key = `${node.fill}|${node.border}|${opacity}`
    let batch = batches.get(key)
    if (!batch) {
      batch = { path: new Path2D(), node, opacity }
      batches.set(key, batch)
    }
    nodePath(batch.path, node, x, y, radius)
    if (node.recent && !dimmed) nodePath(recent, node, x, y, radius + 5)
    if (emphasis.highlighted.has(index)) {
      nodePath(rings, node, x, y, radius + ringWidth / 2)
    }
  })

  ctx.lineWidth = 2
  if (bordered) {
    ctx.strokeStyle = 'rgba(248, 250, 252, 0.35)'
    ctx.stroke(recent)
  }
  // Fainter nodes first, so that they never cover the ones that matter.
  const ordered = [...batches.values()].sort(
    (left, right) => left.opacity - right.opacity,
  )
  for (const { path, node, opacity } of ordered) {
    if (opacity < 1) {
      ctx.globalAlpha = 1
      ctx.fillStyle = BACKDROP
      ctx.fill(path)
    }
    ctx.globalAlpha = opacity
    ctx.fillStyle = node.fill
    ctx.fill(path)
    if (bordered || node.conviction) {
      ctx.strokeStyle = node.border
      ctx.lineWidth = node.conviction ? Math.max(3, 1 / camera.k) : 2
      ctx.stroke(path)
    }
  }
  ctx.globalAlpha = 1
  ctx.strokeStyle = SEARCH_HIGHLIGHT_COLOR
  ctx.lineWidth = ringWidth
  ctx.stroke(rings)
  const selected = scene.nodes[emphasis.selected]
  if (selected) {
    const path = new Path2D()
    nodePath(
      path,
      selected,
      positions[emphasis.selected * 2],
      positions[emphasis.selected * 2 + 1],
      Math.max(selected.radius, minRadius) + ringWidth / 2,
    )
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.95)'
    ctx.stroke(path)
  }
  return visible
}

/** Break text into at most `maxLines` lines, at spaces where possible. */
export const wrapLabel = (
  text: string,
  maxWidth: number,
  maxLines: number,
  measure: (text: string) => number,
): string[] => {
  const lines: string[] = []
  let rest = text.trim()
  while (rest.length > 0 && lines.length < maxLines) {
    let end = rest.length
    if (measure(rest) > maxWidth) {
      end = 1
      while (end < rest.length && measure(rest.slice(0, end + 1)) <= maxWidth) {
        end += 1
      }
      const space = rest.lastIndexOf(' ', end)
      if (space > 0) end = space
    }
    lines.push(rest.slice(0, end).trimEnd())
    rest = rest.slice(end).trimStart()
  }
  if (rest.length > 0 && lines.length > 0) {
    lines[lines.length - 1] = `${lines[lines.length - 1].slice(0, -1)}…`
  }
  return lines
}

const drawLabels = (
  ctx: CanvasRenderingContext2D,
  { scene, positions, camera, emphasis }: Frame,
  visible: number[],
) => {
  const inView = new Set(visible)
  const measure = (text: string) => ctx.measureText(text).width
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'

  const withoutRoom: number[] = []
  for (const index of scene.byDegree) {
    if (!inView.has(index)) continue
    if (emphasis.searching && !emphasis.highlighted.has(index)) continue
    const node = scene.nodes[index]
    const radius = node.radius * camera.k
    if (radius < INNER_LABEL_RADIUS) {
      withoutRoom.push(index)
      continue
    }
    const x = positions[index * 2] * camera.k + camera.x
    const y = positions[index * 2 + 1] * camera.k + camera.y
    const fontSize = Math.max(9, Math.min(15, radius / 2.4))
    ctx.font = `600 ${fontSize}px ${FONT}`
    ctx.fillStyle = node.text
    ctx.globalAlpha = node.opacity
    const lines = wrapLabel(node.label, radius * 1.5, 3, measure)
    lines.forEach((line, row) => {
      const offset = (row - (lines.length - 1) / 2) * fontSize * 1.15
      ctx.fillText(line, x, y + offset)
    })
    if (node.isPrivate) {
      ctx.font = `${fontSize}px ${FONT}`
      ctx.fillText('🔒', x + radius * 0.75, y - radius * 0.75)
    }
  }
  ctx.globalAlpha = 1

  // Name the landmarks: what was searched for or selected, then the hubs.
  const wanted = [
    ...(inView.has(emphasis.selected) ? [emphasis.selected] : []),
    ...withoutRoom.filter((index) => emphasis.highlighted.has(index)),
    ...withoutRoom,
  ]
  const placed: Bounds[] = []
  ctx.font = `500 11px ${FONT}`
  ctx.lineWidth = 3
  ctx.strokeStyle = 'rgba(2, 6, 23, 0.85)'
  ctx.fillStyle = LABEL_COLOR
  for (const index of new Set(wanted.slice(0, 200))) {
    if (placed.length >= MAX_OUTER_LABELS) break
    const node = scene.nodes[index]
    if (node.radius * camera.k >= INNER_LABEL_RADIUS) continue
    const [text] = wrapLabel(node.label, 130, 1, measure)
    if (!text) continue
    const x = positions[index * 2] * camera.k + camera.x
    const y =
      (positions[index * 2 + 1] + node.radius) * camera.k + camera.y + 10
    const half = measure(text) / 2 + 4
    const box = { x0: x - half, y0: y - 9, x1: x + half, y1: y + 9 }
    const overlaps = placed.some(
      (other) =>
        box.x0 < other.x1 &&
        box.x1 > other.x0 &&
        box.y0 < other.y1 &&
        box.y1 > other.y0,
    )
    if (overlaps) continue
    placed.push(box)
    ctx.strokeText(text, x, y)
    ctx.fillText(text, x, y)
  }
}

export const drawGraph = (
  ctx: CanvasRenderingContext2D,
  frame: Frame,
  pixelRatio: number,
) => {
  const { camera, size } = frame
  ctx.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0)
  ctx.clearRect(0, 0, size.width, size.height)
  ctx.translate(camera.x, camera.y)
  ctx.scale(camera.k, camera.k)
  const edgeLabels = drawEdges(ctx, frame)
  const visible = drawNodes(ctx, frame)
  ctx.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0)
  drawLabels(ctx, frame, visible)
  ctx.font = `10px ${FONT}`
  for (const label of edgeLabels) {
    const x = label.x * camera.k + camera.x
    const y = label.y * camera.k + camera.y
    const width = ctx.measureText(label.text).width + 8
    ctx.fillStyle = 'rgba(2, 6, 23, 0.9)'
    ctx.fillRect(x - width / 2, y - 8, width, 16)
    ctx.fillStyle = LABEL_COLOR
    ctx.fillText(label.text, x, y)
  }
}
