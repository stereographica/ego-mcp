import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { ComponentProps } from 'react'

import { buildScene } from '@/components/memory/graph-scene'
import { wrapLabel } from '@/components/memory/graph-renderer'
import { MemoryGraph } from '@/components/memory/memory-graph'
import type { MemoryNetworkResponse } from '@/types'

const NODE_COUNT = 3000

const largeNetwork: MemoryNetworkResponse = {
  nodes: Array.from({ length: NODE_COUNT }, (_, index) => ({
    id: `mem-${index}`,
    label: `Memory ${index}`,
    category: 'TECHNICAL',
    is_notion: false,
    importance: 3,
    degree: index,
    betweenness: 0,
  })),
  edges: [
    { source: 'mem-0', target: 'mem-1', link_type: 'similar', confidence: 0.6 },
    { source: 'mem-1', target: 'mem-2', link_type: 'similar', confidence: 0.7 },
    { source: 'mem-2', target: 'gone', link_type: 'similar', confidence: 0.7 },
  ],
  stats: {
    node_count: NODE_COUNT,
    memory_count: NODE_COUNT,
    notion_count: 0,
    edge_count: 3,
    conviction_count: 0,
    avg_memory_decay: 0,
    graph_density: 0,
    top_hub_degree: 0,
    top_category_ratio: 0,
  },
}

const renderGraph = (
  props: Partial<ComponentProps<typeof MemoryGraph>> = {},
) => {
  const handlers = {
    onLayoutChange: vi.fn(),
    onShowEdgeLabelsChange: vi.fn(),
    onSelectNode: vi.fn(),
    onFocusNeighborhood: vi.fn(),
    onResetFocus: vi.fn(),
    onSetPathStart: vi.fn(),
    onSetPathEnd: vi.fn(),
    onPinNode: vi.fn(),
  }
  // The first node sits in the middle of the radial layout, and of the view.
  const view = render(
    <MemoryGraph
      network={largeNetwork}
      focusedNodeId="mem-0"
      layout="radial"
      searchQuery=""
      path={null}
      pinnedPositions={{}}
      showEdgeLabels={false}
      {...handlers}
      {...props}
    />,
  )
  return { ...view, handlers }
}

const center = { clientX: 400, clientY: 320, button: 0, pointerId: 1 }

describe('MemoryGraph', () => {
  beforeEach(() => {
    vi.spyOn(HTMLCanvasElement.prototype, 'clientWidth', 'get').mockReturnValue(
      800,
    )
    vi.spyOn(
      HTMLCanvasElement.prototype,
      'clientHeight',
      'get',
    ).mockReturnValue(640)
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
    HTMLCanvasElement.prototype.setPointerCapture = vi.fn()
  })
  afterEach(() => vi.restoreAllMocks())

  it('keeps the DOM small for thousands of nodes and selects by click', async () => {
    const { container, handlers } = renderGraph()
    const canvas = screen.getByRole('img', {
      name: /Memory graph with 3000 nodes/,
    })
    await waitFor(() =>
      expect(screen.queryByRole('status')).not.toBeInTheDocument(),
    )

    expect(container.querySelectorAll('*').length).toBeLessThan(60)

    fireEvent.pointerDown(canvas, center)
    fireEvent.pointerUp(canvas, center)
    expect(handlers.onSelectNode).toHaveBeenCalledWith(largeNetwork.nodes[0])

    fireEvent.doubleClick(canvas, center)
    expect(handlers.onFocusNeighborhood).toHaveBeenCalledWith('mem-0')
  })

  it('does not select a node when the view is dragged', async () => {
    const { handlers } = renderGraph()
    const canvas = screen.getByRole('img', { name: /Memory graph/ })
    await waitFor(() =>
      expect(screen.queryByRole('status')).not.toBeInTheDocument(),
    )

    fireEvent.pointerDown(canvas, center)
    fireEvent.pointerMove(canvas, { ...center, clientX: 460 })
    fireEvent.pointerUp(canvas, { ...center, clientX: 460 })

    expect(handlers.onSelectNode).not.toHaveBeenCalled()
  })

  it('offers node actions in a context menu', async () => {
    const { handlers } = renderGraph()
    const canvas = screen.getByRole('img', { name: /Memory graph/ })
    await waitFor(() =>
      expect(screen.queryByRole('status')).not.toBeInTheDocument(),
    )

    act(() => {
      fireEvent.contextMenu(canvas, center)
    })
    fireEvent.click(screen.getByRole('button', { name: 'Pin this node' }))

    expect(handlers.onPinNode).toHaveBeenCalledWith('mem-0', { x: 0, y: 0 })
    expect(
      screen.queryByRole('button', { name: 'Pin this node' }),
    ).not.toBeInTheDocument()
  })
})

describe('buildScene', () => {
  it('shares strokes between similar edges and skips dangling ones', () => {
    const scene = buildScene(largeNetwork)

    expect(scene.edgeGroups).toHaveLength(1)
    expect(scene.edgeGroups[0].ends).toEqual([0, 1, 1, 2])
    expect(scene.byDegree[0]).toBe(NODE_COUNT - 1)
  })
})

describe('wrapLabel', () => {
  const measure = (text: string) => text.length

  it('wraps at spaces, splits long words and marks what was cut', () => {
    expect(wrapLabel('one two three', 7, 3, measure)).toEqual([
      'one two',
      'three',
    ])
    expect(wrapLabel('長い記憶の見出し', 4, 1, measure)).toEqual(['長い記…'])
  })
})
