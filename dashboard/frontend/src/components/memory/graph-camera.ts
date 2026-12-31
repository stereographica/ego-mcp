/** Screen position = world position * k + (x, y). */
export type Camera = { x: number; y: number; k: number }
export type Size = { width: number; height: number }
export type Bounds = { x0: number; y0: number; x1: number; y1: number }

const MIN_ZOOM = 0.01
const MAX_ZOOM = 4

const clampZoom = (k: number) => Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, k))

export const boundsOf = (positions: Float32Array): Bounds => {
  const bounds = { x0: Infinity, y0: Infinity, x1: -Infinity, y1: -Infinity }
  for (let i = 0; i < positions.length; i += 2) {
    bounds.x0 = Math.min(bounds.x0, positions[i])
    bounds.x1 = Math.max(bounds.x1, positions[i])
    bounds.y0 = Math.min(bounds.y0, positions[i + 1])
    bounds.y1 = Math.max(bounds.y1, positions[i + 1])
  }
  return bounds
}

export const fitCamera = (bounds: Bounds, size: Size, margin = 48): Camera => {
  const k = Math.min(
    1.5,
    size.width / (bounds.x1 - bounds.x0 + margin * 2),
    size.height / (bounds.y1 - bounds.y0 + margin * 2),
  )
  return centerCamera(
    { x: (bounds.x0 + bounds.x1) / 2, y: (bounds.y0 + bounds.y1) / 2 },
    size,
    k,
  )
}

export const centerCamera = (
  point: { x: number; y: number },
  size: Size,
  k: number,
): Camera => ({
  x: size.width / 2 - point.x * k,
  y: size.height / 2 - point.y * k,
  k,
})

/** Zoom while keeping the world point under (x, y) in place. */
export const zoomCamera = (
  camera: Camera,
  factor: number,
  x: number,
  y: number,
): Camera => {
  const k = clampZoom(camera.k * factor)
  const ratio = k / camera.k
  return {
    x: x - (x - camera.x) * ratio,
    y: y - (y - camera.y) * ratio,
    k,
  }
}

export const visibleBounds = (camera: Camera, size: Size): Bounds => ({
  x0: -camera.x / camera.k,
  y0: -camera.y / camera.k,
  x1: (size.width - camera.x) / camera.k,
  y1: (size.height - camera.y) / camera.k,
})

/** Node under a screen point, or -1. Small nodes get some slack. */
export const nodeAt = (
  positions: Float32Array,
  radii: ArrayLike<number>,
  camera: Camera,
  x: number,
  y: number,
): number => {
  const worldX = (x - camera.x) / camera.k
  const worldY = (y - camera.y) / camera.k
  const slack = 5 / camera.k
  let best = -1
  let bestDistance = 1
  for (let i = 0; i < radii.length; i += 1) {
    const dx = positions[i * 2] - worldX
    const dy = positions[i * 2 + 1] - worldY
    // Relative to the node's size: where nodes overlap, the best centred wins.
    const distance = Math.hypot(dx, dy) / (radii[i] + slack)
    if (distance <= bestDistance) {
      best = i
      bestDistance = distance
    }
  }
  return best
}
