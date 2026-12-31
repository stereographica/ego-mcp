import { buildPhaseSpans } from '@/components/history/tool-usage-chart-utils'

const at = (minute: number, second = 0) =>
  new Date(Date.UTC(2026, 0, 1, 12, minute, second)).toISOString()

describe('buildPhaseSpans', () => {
  it('moves band edges onto the usage buckets', () => {
    const usage = [0, 5, 10, 15].map((minute) => ({
      ts: at(minute),
      recall: 1,
    }))
    const timeline = [
      { ts: at(1), value: 'morning' },
      { ts: at(7), value: 'morning' },
      { ts: at(12, 30), value: 'afternoon' },
      { ts: at(19), value: 'afternoon' },
    ]

    expect(buildPhaseSpans(timeline, usage)).toEqual([
      { x1: at(0), x2: at(10), phase: 'morning' },
      { x1: at(10), x2: at(15), phase: 'afternoon' },
    ])
    expect(buildPhaseSpans(timeline, [])).toEqual([])
  })

  it('omits bands that would be too narrow to read', () => {
    const usage = Array.from({ length: 300 }, (_, i) => ({ ts: at(i) }))
    const timeline = usage.map(({ ts }, i) => ({ ts, value: `phase-${i % 2}` }))

    expect(buildPhaseSpans(timeline.slice(0, 50), usage)).toHaveLength(49)
    expect(buildPhaseSpans(timeline, usage)).toEqual([])
  })
})
