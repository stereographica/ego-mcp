import {
  runLayout,
  type LayoutInput,
  type Positions,
} from '@/components/memory/memory-layout'

export type LayoutMessage = { positions: Positions; settled: boolean }

const PROGRESS_INTERVAL_MS = 200

const post = (message: LayoutMessage) =>
  self.postMessage(message, { transfer: [message.positions.buffer] })

self.onmessage = (event: MessageEvent<LayoutInput>) => {
  let lastPost = performance.now()
  let latest: Positions | null = null
  for (const positions of runLayout(event.data)) {
    const now = performance.now()
    if (now - lastPost >= PROGRESS_INTERVAL_MS) {
      lastPost = now
      post({ positions: positions.slice(), settled: false })
    }
    latest = positions
  }
  if (latest) post({ positions: latest, settled: true })
}
