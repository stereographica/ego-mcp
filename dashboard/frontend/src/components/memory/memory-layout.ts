import {
  forceCollide,
  forceLink,
  forceManyBody,
  forceSimulation,
  forceX,
  forceY,
  type SimulationNodeDatum,
} from 'd3-force'

export type LayoutMode = 'force' | 'hierarchical' | 'radial'

export type LayoutPoint = { x: number; y: number }

/** Plain data only: this is posted to the layout worker. */
export type LayoutInput = {
  mode: LayoutMode
  /** Index of the node a radial layout is centred on, or -1. */
  focusIndex: number
  radii: number[]
  isNotion: boolean[]
  /** Pairs of node indices, one pair per edge. */
  links: [source: number, target: number][]
  confidences: number[]
  /** Known starting points, by node index. */
  seeds: (LayoutPoint | null)[]
  pins: (LayoutPoint | null)[]
}

/** x and y of every node, interleaved. */
export type Positions = Float32Array

const ROW_GAP = 72
const RING_GAP = 110
const SEPARATION_TICKS = 40

const spacingFor = (radii: number[]) =>
  2 * radii.reduce((max, radius) => Math.max(max, radius), 8) + 12

const radialLayout = ({ radii, links, focusIndex }: LayoutInput): Positions => {
  const neighbors: number[][] = radii.map(() => [])
  for (const [source, target] of links) {
    neighbors[source].push(target)
    neighbors[target].push(source)
  }
  const visited = new Uint8Array(radii.length)
  visited[focusIndex] = 1
  const rings: number[][] = []
  let ring = [focusIndex]
  while (ring.length > 0) {
    rings.push(ring)
    const next: number[] = []
    for (const node of ring) {
      for (const neighbor of neighbors[node]) {
        if (visited[neighbor]) continue
        visited[neighbor] = 1
        next.push(neighbor)
      }
    }
    ring = next
  }
  const unreachable = radii.flatMap((_, node) => (visited[node] ? [] : [node]))
  if (unreachable.length > 0) rings.push(unreachable)

  const positions = new Float32Array(radii.length * 2)
  const spacing = spacingFor(radii)
  let distance = 0
  for (const members of rings.slice(1)) {
    // A crowded ring grows until its members no longer overlap.
    distance = Math.max(
      distance + RING_GAP,
      (members.length * spacing) / (2 * Math.PI),
    )
    members.forEach((node, index) => {
      const angle = (index / members.length) * Math.PI * 2
      positions[node * 2] = Math.cos(angle) * distance
      positions[node * 2 + 1] = Math.sin(angle) * distance
    })
  }
  return positions
}

const hierarchicalLayout = ({ radii, isNotion }: LayoutInput): Positions => {
  const positions = new Float32Array(radii.length * 2)
  const spacing = spacingFor(radii)
  const columns = Math.max(12, Math.ceil(Math.sqrt(radii.length * 2)))
  let top = 0
  for (const notionRow of [true, false]) {
    const members = radii.flatMap((_, node) =>
      isNotion[node] === notionRow ? [node] : [],
    )
    members.forEach((node, index) => {
      const row = Math.floor(index / columns)
      const rowSize = Math.min(columns, members.length - row * columns)
      positions[node * 2] = ((index % columns) - (rowSize - 1) / 2) * spacing
      positions[node * 2 + 1] = top + row * spacing
    })
    top += Math.ceil(members.length / columns) * spacing + ROW_GAP * 2
  }
  return positions
}

/** Even spread wide enough that nodes start out barely touching. */
const spiralPoint = (index: number): LayoutPoint => {
  const distance = 44 * Math.sqrt(index + 0.5)
  const angle = index * Math.PI * (3 - Math.sqrt(5))
  return { x: distance * Math.cos(angle), y: distance * Math.sin(angle) }
}

type SimulationNode = SimulationNodeDatum & { radius: number; notion: boolean }

/** How much to enlarge the layout so that all nodes fit side by side. */
const roomyScale = (nodes: SimulationNode[]) => {
  const distances = nodes
    .map((node) => Math.hypot(node.x ?? 0, node.y ?? 0))
    .sort((left, right) => left - right)
  // Half of a disc's area lies within this distance; outliers do not matter.
  const median = distances[Math.floor(distances.length / 2)]
  const available = 2 * median ** 2
  const needed = nodes.reduce((sum, node) => sum + (node.radius + 8) ** 2, 0)
  return Math.max(1, Math.sqrt((needed * 1.8) / available))
}

/** Yields the positions after each tick, ending with the settled layout. */
function* forceLayout(input: LayoutInput): Generator<Positions> {
  const nodes: SimulationNode[] = input.radii.map((radius, index) => {
    const pin = input.pins[index]
    const start = pin ?? input.seeds[index] ?? spiralPoint(index)
    return {
      radius,
      notion: input.isNotion[index],
      x: start.x,
      y: start.y,
      ...(pin ? { fx: pin.x, fy: pin.y } : {}),
    }
  })
  const degrees = new Uint32Array(nodes.length)
  for (const [source, target] of input.links) {
    degrees[source] += 1
    degrees[target] += 1
  }
  const links = input.links.map(([source, target], index) => ({
    source,
    target,
    // Full-strength links to a hub would add up and crush its neighbours.
    sharedBy: Math.min(degrees[source], degrees[target]),
    confidence: input.confidences[index],
    distance:
      (input.isNotion[source] || input.isNotion[target] ? 96 : 132) -
      input.confidences[index] * 48,
  }))
  const seeded = input.seeds.filter((seed) => seed != null).length
  // Mostly known positions only need to settle, which keeps the map familiar.
  const alpha = seeded >= nodes.length * 0.8 ? 0.3 : 1
  const large = nodes.length > 2000
  const ticks = large ? 120 : 250
  // The pull adds up with distance from the centre, so big graphs need less.
  const gravity = Math.min(1, 600 / nodes.length)

  const simulation = forceSimulation(nodes)
    .alpha(alpha)
    .alphaDecay(1 - Math.pow(0.001, 1 / ticks))
    .force(
      'link',
      forceLink<SimulationNode, (typeof links)[number]>(links)
        .distance((link) => link.distance)
        .strength((link) => {
          const strength = 0.18 + link.confidence * 0.7
          return large ? (strength * 0.4) / link.sharedBy : strength
        }),
    )
    .force(
      'charge',
      forceManyBody()
        .strength(-280)
        .distanceMax(large ? 3000 : 1000),
    )
    .force(
      'x',
      forceX<SimulationNode>(0).strength(
        (node) => (node.notion ? 0.08 : 0.03) * gravity,
      ),
    )
    .force(
      'y',
      forceY<SimulationNode>(0).strength(
        (node) => (node.notion ? 0.06 : 0.03) * gravity,
      ),
    )
    .stop()

  const collide = forceCollide<SimulationNode>(
    (node) => node.radius + (large ? 8 : 18),
  )
  const tick = () => {
    simulation.tick()
    const positions = new Float32Array(nodes.length * 2)
    nodes.forEach((node, index) => {
      positions[index * 2] = node.x ?? 0
      positions[index * 2 + 1] = node.y ?? 0
    })
    return positions
  }

  if (!large) simulation.force('collide', collide)
  while (simulation.alpha() > simulation.alphaMin()) yield tick()
  if (!large) return

  // Collisions cost the most, so a big graph is only untangled at the end,
  // without the links pulling the nodes back together.
  for (const name of ['link', 'charge', 'x', 'y']) simulation.force(name, null)
  simulation.force('collide', collide)
  const scale = roomyScale(nodes)
  for (const node of nodes) {
    node.x = (node.x ?? 0) * scale
    node.y = (node.y ?? 0) * scale
  }
  for (let i = 0; i < SEPARATION_TICKS; i += 1) yield tick()
}

export function* runLayout(input: LayoutInput): Generator<Positions> {
  if (input.radii.length === 0) return
  if (input.mode === 'hierarchical') {
    yield hierarchicalLayout(input)
  } else if (input.mode === 'radial' && input.focusIndex >= 0) {
    yield radialLayout(input)
  } else {
    yield* forceLayout(input)
  }
}
