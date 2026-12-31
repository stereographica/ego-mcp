import {
  boundsOf,
  fitCamera,
  nodeAt,
  visibleBounds,
  zoomCamera,
} from '@/components/memory/graph-camera'

const size = { width: 800, height: 600 }

describe('graph camera', () => {
  it('fits even a very large graph into the view', () => {
    const bounds = boundsOf(new Float32Array([-40000, -100, 40000, 9000]))
    const view = visibleBounds(fitCamera(bounds, size), size)

    expect(view.x0).toBeLessThan(-40000)
    expect(view.x1).toBeGreaterThan(40000)
    expect(view.y0).toBeLessThan(-100)
    expect(view.y1).toBeGreaterThan(9000)
  })

  it('keeps the point under the cursor while zooming, within limits', () => {
    const camera = { x: 10, y: 20, k: 1 }
    const zoomed = zoomCamera(camera, 2, 300, 200)

    expect((300 - zoomed.x) / zoomed.k).toBeCloseTo(290)
    expect((200 - zoomed.y) / zoomed.k).toBeCloseTo(180)
    expect(zoomCamera(camera, 1000, 0, 0).k).toBe(4)
  })

  it('finds the node under the cursor, preferring the best centred one', () => {
    const positions = new Float32Array([0, 0, 15, 0, 500, 500])
    const camera = { x: 100, y: 100, k: 1 }

    expect(nodeAt(positions, [20, 20, 10], camera, 102, 100)).toBe(0)
    expect(nodeAt(positions, [20, 20, 10], camera, 112, 100)).toBe(1)
    expect(nodeAt(positions, [20, 20, 10], camera, 300, 300)).toBe(-1)
  })
})
