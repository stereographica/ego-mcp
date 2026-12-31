import {
  boundsOf,
  centerCamera,
  fitCamera,
  nodeAt,
  visibleBounds,
  zoomCamera,
  type Camera,
  type Size,
} from '@/components/memory/graph-camera'
import {
  drawGraph,
  type Frame,
  type GraphEmphasis,
} from '@/components/memory/graph-renderer'
import type { GraphScene } from '@/components/memory/graph-scene'

export type GraphPointer = { nodeId: string; x: number; y: number }

export type GraphViewEvents = {
  onClick: (nodeId: string | null) => void
  onDoubleClick: (nodeId: string) => void
  onContextMenu: (target: GraphPointer) => void
  onHover: (target: GraphPointer | null) => void
}

const HOVER_DELAY_MS = 200
const CLICK_TOLERANCE_PX = 4
const FOCUS_ZOOM = 1.15
const FOCUS_DURATION_MS = 350
/** A slower frame than this is panned as an image and redrawn when idle. */
const SMOOTH_FRAME_MS = 12
const IDLE_REDRAW_MS = 120
const MINIMAP: Size = { width: 160, height: 110 }

const NO_EMPHASIS: GraphEmphasis = {
  selected: -1,
  highlighted: new Set(),
  searching: false,
  matches: new Set(),
  pathEdges: new Set(),
  showEdgeLabels: false,
}

/** Owns the canvas: camera, pointer input and drawing, outside of React. */
export class GraphView {
  private scene: GraphScene | null = null
  private positions: Float32Array = new Float32Array()
  private emphasis = NO_EMPHASIS
  private camera: Camera = { x: 0, y: 0, k: 1 }
  private size: Size = { width: 0, height: 0 }
  /** Keep the whole graph in view until the user moves the camera. */
  private autoFit = true
  private frameRequest = 0
  private animation = 0
  private hoverTimer = 0
  private idleTimer = 0
  private lastDrawMs = 0
  private moving = false
  private readonly snapshot = document.createElement('canvas')
  private snapshotCamera: Camera | null = null
  private readonly minimapDots = document.createElement('canvas')
  private minimapCamera: Camera | null = null
  private readonly pointers = new Map<number, { x: number; y: number }>()
  private pressedAt: { x: number; y: number } | null = null
  private readonly listeners = new AbortController()
  private readonly resizeObserver: ResizeObserver
  private readonly canvas: HTMLCanvasElement
  private readonly minimap: HTMLCanvasElement
  private readonly events: GraphViewEvents

  constructor(
    canvas: HTMLCanvasElement,
    minimap: HTMLCanvasElement,
    events: GraphViewEvents,
  ) {
    this.canvas = canvas
    this.minimap = minimap
    this.events = events
    this.resizeObserver = new ResizeObserver(() => this.resize())
    this.resizeObserver.observe(canvas)
    this.resize()
    this.listen()
  }

  destroy() {
    this.listeners.abort()
    this.resizeObserver.disconnect()
    cancelAnimationFrame(this.frameRequest)
    cancelAnimationFrame(this.animation)
    window.clearTimeout(this.hoverTimer)
    window.clearTimeout(this.idleTimer)
  }

  setGraph(scene: GraphScene, positions: Float32Array) {
    this.scene = scene
    this.positions = positions
    if (this.autoFit) this.camera = this.fittedCamera()
    this.renderMinimapDots()
    // Mid-gesture, the idle timer picks up the new positions.
    if (!this.moving) this.redraw()
  }

  setEmphasis(emphasis: GraphEmphasis) {
    this.emphasis = emphasis
    this.redraw()
  }

  /** Fit now, and keep fitting while the layout is still moving. */
  fit() {
    this.autoFit = true
    this.moveTo(this.fittedCamera())
  }

  zoomBy(factor: number) {
    this.autoFit = false
    const { width, height } = this.size
    this.moveTo(zoomCamera(this.camera, factor, width / 2, height / 2))
  }

  panBy(dx: number, dy: number) {
    this.autoFit = false
    this.moveTo({
      ...this.camera,
      x: this.camera.x + dx,
      y: this.camera.y + dy,
    })
  }

  centerOn(nodeId: string) {
    const index = this.scene?.indexById.get(nodeId)
    if (index == null) return
    this.autoFit = false
    const from = this.camera
    const to = centerCamera(
      { x: this.positions[index * 2], y: this.positions[index * 2 + 1] },
      this.size,
      Math.max(from.k, FOCUS_ZOOM),
    )
    const start = performance.now()
    const step = (now: number) => {
      const t = Math.min(1, Math.max(0, (now - start) / FOCUS_DURATION_MS))
      const eased = 1 - (1 - t) ** 3
      this.move({
        x: from.x + (to.x - from.x) * eased,
        y: from.y + (to.y - from.y) * eased,
        k: from.k + (to.k - from.k) * eased,
      })
      if (t < 1) this.animation = requestAnimationFrame(step)
    }
    cancelAnimationFrame(this.animation)
    this.animation = requestAnimationFrame(step)
  }

  private fittedCamera(): Camera {
    if (this.positions.length === 0 || this.size.width === 0) return this.camera
    return fitCamera(boundsOf(this.positions), this.size)
  }

  private resize() {
    const { clientWidth: width, clientHeight: height } = this.canvas
    if (width === this.size.width && height === this.size.height) return
    this.size = { width, height }
    const ratio = window.devicePixelRatio || 1
    for (const canvas of [this.canvas, this.snapshot]) {
      canvas.width = Math.round(width * ratio)
      canvas.height = Math.round(height * ratio)
    }
    for (const canvas of [this.minimap, this.minimapDots]) {
      canvas.width = Math.round(MINIMAP.width * ratio)
      canvas.height = Math.round(MINIMAP.height * ratio)
    }
    if (this.autoFit) this.camera = this.fittedCamera()
    this.renderMinimapDots()
    this.redraw()
  }

  /** Move because of the user: stops any running camera animation. */
  private moveTo(camera: Camera) {
    cancelAnimationFrame(this.animation)
    this.move(camera)
  }

  private move(camera: Camera) {
    this.camera = camera
    this.moving = true
    window.clearTimeout(this.idleTimer)
    this.idleTimer = window.setTimeout(() => this.redraw(), IDLE_REDRAW_MS)
    this.events.onHover(null)
    this.requestFrame()
  }

  private redraw() {
    this.moving = false
    this.requestFrame()
  }

  private requestFrame() {
    if (this.frameRequest) return
    this.frameRequest = requestAnimationFrame(() => {
      this.frameRequest = 0
      this.draw()
    })
  }

  private draw() {
    const ctx = this.canvas.getContext('2d')
    if (!ctx || !this.scene || this.size.width === 0) return
    const ratio = window.devicePixelRatio || 1
    if (
      this.moving &&
      this.snapshotCamera &&
      this.lastDrawMs > SMOOTH_FRAME_MS
    ) {
      const { camera, snapshotCamera: from, size } = this
      const scale = camera.k / from.k
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0)
      ctx.clearRect(0, 0, size.width, size.height)
      ctx.drawImage(
        this.snapshot,
        camera.x - from.x * scale,
        camera.y - from.y * scale,
        size.width * scale,
        size.height * scale,
      )
    } else {
      const start = performance.now()
      const frame: Frame = {
        scene: this.scene,
        positions: this.positions,
        camera: this.camera,
        size: this.size,
        emphasis: this.emphasis,
      }
      drawGraph(ctx, frame, ratio)
      const snapshotCtx = this.snapshot.getContext('2d')
      if (snapshotCtx) {
        snapshotCtx.clearRect(0, 0, this.snapshot.width, this.snapshot.height)
        // Also waits for the canvas work, which makes the timing honest.
        snapshotCtx.drawImage(this.canvas, 0, 0)
        this.snapshotCamera = this.camera
      }
      this.lastDrawMs = performance.now() - start
    }
    this.drawMinimap(ratio)
    this.canvas.dataset.ready = 'true'
  }

  private renderMinimapDots() {
    const ctx = this.minimapDots.getContext('2d')
    if (!ctx || !this.scene || this.positions.length === 0) return
    const ratio = window.devicePixelRatio || 1
    const camera = fitCamera(boundsOf(this.positions), MINIMAP)
    this.minimapCamera = camera
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0)
    ctx.clearRect(0, 0, MINIMAP.width, MINIMAP.height)
    this.scene.nodes.forEach((node, index) => {
      const side = Math.max(1, node.radius * 2 * camera.k)
      ctx.fillStyle = node.fill
      ctx.fillRect(
        this.positions[index * 2] * camera.k + camera.x - side / 2,
        this.positions[index * 2 + 1] * camera.k + camera.y - side / 2,
        side,
        side,
      )
    })
  }

  private drawMinimap(ratio: number) {
    const ctx = this.minimap.getContext('2d')
    const map = this.minimapCamera
    if (!ctx || !map) return
    ctx.setTransform(1, 0, 0, 1, 0, 0)
    ctx.clearRect(0, 0, this.minimap.width, this.minimap.height)
    ctx.drawImage(this.minimapDots, 0, 0)
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0)
    const view = visibleBounds(this.camera, this.size)
    ctx.strokeStyle = 'rgba(226, 232, 240, 0.9)'
    ctx.lineWidth = 1
    ctx.strokeRect(
      view.x0 * map.k + map.x,
      view.y0 * map.k + map.y,
      (view.x1 - view.x0) * map.k,
      (view.y1 - view.y0) * map.k,
    )
  }

  private pointOf(event: MouseEvent) {
    const rect = this.canvas.getBoundingClientRect()
    return { x: event.clientX - rect.left, y: event.clientY - rect.top }
  }

  private hit(point: { x: number; y: number }): GraphPointer | null {
    if (!this.scene) return null
    const { x, y } = point
    const index = nodeAt(this.positions, this.scene.radii, this.camera, x, y)
    return index < 0 ? null : { nodeId: this.scene.nodes[index].id, x, y }
  }

  private listen() {
    const { canvas, minimap } = this
    const { signal } = this.listeners

    canvas.addEventListener(
      'wheel',
      (event) => {
        event.preventDefault()
        this.autoFit = false
        const { x, y } = this.pointOf(event)
        const pixels = event.deltaMode === 1 ? event.deltaY * 20 : event.deltaY
        // A trackpad pinch arrives as small ctrl+wheel steps.
        const speed = event.ctrlKey ? 0.01 : 0.002
        this.moveTo(zoomCamera(this.camera, Math.exp(-pixels * speed), x, y))
      },
      { signal, passive: false },
    )
    canvas.addEventListener(
      'pointerdown',
      (event) => {
        if (event.button !== 0) return
        const point = this.pointOf(event)
        this.pointers.set(event.pointerId, point)
        this.pressedAt = this.pointers.size === 1 ? point : null
        canvas.setPointerCapture(event.pointerId)
      },
      { signal },
    )
    canvas.addEventListener('pointermove', (event) => this.handleMove(event), {
      signal,
    })
    canvas.addEventListener(
      'pointerup',
      (event) => {
        this.pointers.delete(event.pointerId)
        if (!this.pressedAt) return
        this.pressedAt = null
        this.events.onClick(this.hit(this.pointOf(event))?.nodeId ?? null)
      },
      { signal },
    )
    canvas.addEventListener(
      'pointercancel',
      (event) => {
        this.pointers.delete(event.pointerId)
        this.pressedAt = null
      },
      { signal },
    )
    canvas.addEventListener('pointerleave', () => this.hover(null), { signal })
    canvas.addEventListener(
      'dblclick',
      (event) => {
        const target = this.hit(this.pointOf(event))
        if (target) this.events.onDoubleClick(target.nodeId)
      },
      { signal },
    )
    canvas.addEventListener(
      'contextmenu',
      (event) => {
        const target = this.hit(this.pointOf(event))
        if (!target) return
        event.preventDefault()
        this.events.onContextMenu(target)
      },
      { signal },
    )

    const recenter = (event: PointerEvent) => {
      const map = this.minimapCamera
      if (!map || event.buttons === 0) return
      const rect = minimap.getBoundingClientRect()
      const point = {
        x: (event.clientX - rect.left - map.x) / map.k,
        y: (event.clientY - rect.top - map.y) / map.k,
      }
      this.autoFit = false
      this.moveTo(centerCamera(point, this.size, this.camera.k))
    }
    minimap.addEventListener('pointerdown', recenter, { signal })
    minimap.addEventListener('pointermove', recenter, { signal })
  }

  private handleMove(event: PointerEvent) {
    const point = this.pointOf(event)
    const previous = this.pointers.get(event.pointerId)
    if (!previous) {
      this.hover(point)
      return
    }
    if (this.pressedAt) {
      const distance = Math.hypot(
        point.x - this.pressedAt.x,
        point.y - this.pressedAt.y,
      )
      if (distance <= CLICK_TOLERANCE_PX) return
      this.pressedAt = null
    }
    const other = [...this.pointers].find(([id]) => id !== event.pointerId)?.[1]
    this.pointers.set(event.pointerId, point)
    if (!other) {
      this.panBy(point.x - previous.x, point.y - previous.y)
      return
    }
    const before = Math.hypot(previous.x - other.x, previous.y - other.y)
    const after = Math.hypot(point.x - other.x, point.y - other.y)
    this.autoFit = false
    this.moveTo(
      zoomCamera(
        {
          ...this.camera,
          x: this.camera.x + (point.x - previous.x) / 2,
          y: this.camera.y + (point.y - previous.y) / 2,
        },
        before > 0 ? after / before : 1,
        (point.x + other.x) / 2,
        (point.y + other.y) / 2,
      ),
    )
  }

  private hover(point: { x: number; y: number } | null) {
    window.clearTimeout(this.hoverTimer)
    const target = point ? this.hit(point) : null
    this.canvas.style.cursor = target ? 'pointer' : 'grab'
    this.events.onHover(null)
    if (!target) return
    this.hoverTimer = window.setTimeout(
      () => this.events.onHover(target),
      HOVER_DELAY_MS,
    )
  }
}
