import { runLayout, type LayoutInput } from '@/components/memory/memory-layout'

const input = (overrides: Partial<LayoutInput> = {}): LayoutInput => {
  const count = overrides.radii?.length ?? 6
  const empty = Array.from({ length: count }, () => null)
  return {
    mode: 'force',
    focusIndex: -1,
    radii: Array.from({ length: count }, () => 10),
    isNotion: Array.from({ length: count }, (_, index) => index === 0),
    links: [
      [0, 1],
      [1, 2],
    ],
    confidences: [0.5, 0.9],
    seeds: empty,
    pins: empty,
    ...overrides,
  }
}

const settle = (value: LayoutInput) => {
  const steps = [...runLayout(value)]
  const positions = steps[steps.length - 1]
  return {
    steps,
    at: (index: number) => ({
      x: positions[index * 2],
      y: positions[index * 2 + 1],
    }),
  }
}

const distance = (
  left: { x: number; y: number },
  right: { x: number; y: number },
) => Math.hypot(left.x - right.x, left.y - right.y)

const smallestGap = (
  at: (index: number) => { x: number; y: number },
  count: number,
) => {
  let smallest = Infinity
  for (let i = 0; i < count; i += 1) {
    for (let j = 0; j < i; j += 1) {
      smallest = Math.min(smallest, distance(at(i), at(j)))
    }
  }
  return smallest
}

describe('runLayout', () => {
  it('reports progress and keeps nodes apart', () => {
    const { steps, at } = settle(input())

    expect(steps.length).toBeGreaterThan(10)
    expect(smallestGap(at, 6)).toBeGreaterThan(20)
  })

  it('separates the nodes of a graph large enough for the coarse layout', () => {
    const count = 2100
    const { at } = settle(
      input({
        radii: Array.from({ length: count }, () => 12),
        links: Array.from({ length: count - 1 }, (_, index) => [
          index + 1,
          index % 40,
        ]),
        confidences: Array.from({ length: count - 1 }, () => 0.8),
      }),
    )

    expect(smallestGap(at, count)).toBeGreaterThan(20)
  })

  it('leaves pinned nodes in place', () => {
    const pins = [null, null, { x: 300, y: -40 }, null, null, null]

    expect(settle(input({ pins })).at(2)).toEqual({ x: 300, y: -40 })
  })

  it('puts neighbors on rings around the focus and widens crowded rings', () => {
    const count = 200
    const { at } = settle(
      input({
        mode: 'radial',
        focusIndex: 0,
        radii: Array.from({ length: count }, () => 10),
        links: Array.from({ length: count - 1 }, (_, index) => [0, index + 1]),
      }),
    )

    expect(at(0)).toEqual({ x: 0, y: 0 })
    expect(distance(at(0), at(1))).toBeCloseTo(distance(at(0), at(150)), 1)
    expect(smallestGap(at, count)).toBeGreaterThan(20)
  })

  it('wraps hierarchical rows and keeps notions above memories', () => {
    const count = 300
    const { at } = settle(
      input({
        mode: 'hierarchical',
        radii: Array.from({ length: count }, () => 10),
        isNotion: Array.from({ length: count }, (_, index) => index < 50),
      }),
    )
    const rows = (from: number, to: number) =>
      Array.from({ length: to - from }, (_, index) => at(from + index).y)

    expect(smallestGap(at, count)).toBeGreaterThan(20)
    expect(Math.max(...rows(0, 50))).toBeLessThan(Math.min(...rows(50, count)))
  })

  it('yields nothing for an empty graph', () => {
    expect([...runLayout(input({ radii: [], links: [] }))]).toEqual([])
  })
})
