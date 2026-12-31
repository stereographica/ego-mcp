import type { StringPoint, UsagePoint } from '@/types'

type TooltipPayloadItem = {
  dataKey?: unknown
  type?: string
  value?: unknown
}

export const shouldShowToolUsageTooltip = (
  payload: readonly TooltipPayloadItem[] | undefined,
  visibleKeys: string[],
) =>
  (payload ?? []).some((item) => {
    if (item.type === 'none') return false

    const key = String(item.dataKey ?? '')
    if (key.length > 0 && !visibleKeys.includes(key)) {
      return false
    }

    return typeof item.value === 'number'
      ? item.value !== 0
      : item.value !== null && item.value !== undefined
  })

/** About two weeks of phases; more than this is only visual noise. */
const MAX_PHASE_SPANS = 100

export type PhaseSpan = { x1: string; x2: string; phase: string }

/**
 * Merge consecutive points of one phase into bands. The time axis is made of
 * the usage buckets, so each edge moves to the bucket that contains it. Returns nothing when the bands would be too narrow to read.
 */
export const buildPhaseSpans = (
  timeline: StringPoint[],
  usage: UsagePoint[],
): PhaseSpan[] => {
  if (usage.length === 0) return []
  const spans: PhaseSpan[] = []
  let bucket = 0
  for (const point of timeline) {
    while (bucket + 1 < usage.length && usage[bucket + 1].ts <= point.ts) {
      bucket += 1
    }
    const x = usage[bucket].ts
    const current = spans.at(-1)
    if (current) current.x2 = x
    if (current?.phase !== point.value) {
      spans.push({ x1: x, x2: x, phase: point.value })
    }
  }
  const visible = spans.filter((span) => span.x1 !== span.x2)
  return visible.length > MAX_PHASE_SPANS ? [] : visible
}
