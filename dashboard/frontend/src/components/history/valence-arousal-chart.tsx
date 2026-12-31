import { CartesianGrid, Line, LineChart, XAxis, YAxis } from 'recharts'

import {
  ChartContainer,
  ChartLegend,
  ChartLegendContent,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from '@/components/ui/chart'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { formatTooltipTimestampLabel } from '@/components/relationships/tooltip-utils'
import { useTimestampFormatter } from '@/hooks/use-timestamp-formatter'
import type { SeriesPoint } from '@/types'
import { useMemo, useState } from 'react'

type ValenceArousalChartProps = {
  valence: SeriesPoint[]
  arousal: SeriesPoint[]
}

const config: ChartConfig = {
  valence: { label: 'valence', color: 'var(--color-chart-2)' },
  arousal: { label: 'arousal', color: 'var(--color-chart-4)' },
}

export const ValenceArousalChart = ({
  valence,
  arousal,
}: ValenceArousalChartProps) => {
  const { formatTs } = useTimestampFormatter()
  const [hiddenKeys, setHiddenKeys] = useState<Set<string>>(new Set())

  const data = useMemo(() => {
    const byTs = new Map<
      string,
      { ts: string; valence?: number; arousal?: number }
    >()
    for (const p of valence) {
      const row = byTs.get(p.ts) ?? { ts: p.ts }
      row.valence = p.value
      byTs.set(p.ts, row)
    }
    for (const p of arousal) {
      const row = byTs.get(p.ts) ?? { ts: p.ts }
      row.arousal = p.value
      byTs.set(p.ts, row)
    }
    return Array.from(byTs.values()).sort((a, b) => a.ts.localeCompare(b.ts))
  }, [valence, arousal])
  const visibleKeys = useMemo(
    () => ['valence', 'arousal'].filter((key) => !hiddenKeys.has(key)),
    [hiddenKeys],
  )

  const toggleSeries = (key: string) => {
    setHiddenKeys((current) => {
      const next = new Set(current)
      if (next.has(key)) {
        next.delete(key)
      } else {
        next.add(key)
      }
      return next
    })
  }

  if (data.length === 0) return null

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm">Valence / Arousal history</CardTitle>
      </CardHeader>
      <CardContent>
        <ChartContainer config={config} className="h-[260px] w-full">
          <LineChart data={data}>
            <CartesianGrid strokeDasharray="3 3" />
            <XAxis dataKey="ts" hide />
            <YAxis domain={[-1, 1]} />
            <ChartTooltip
              content={
                <ChartTooltipContent
                  labelFormatter={(label) =>
                    formatTooltipTimestampLabel(label, formatTs)
                  }
                  showAllSeries
                  missingValueLabel="-"
                  visibleKeys={visibleKeys}
                />
              }
            />
            <ChartLegend
              itemSorter={null}
              content={<ChartLegendContent onSeriesToggle={toggleSeries} />}
            />
            <Line
              type="monotone"
              isAnimationActive={false}
              dataKey="valence"
              stroke="var(--color-valence)"
              dot={false}
              connectNulls
              hide={hiddenKeys.has('valence')}
            />
            <Line
              type="monotone"
              isAnimationActive={false}
              dataKey="arousal"
              stroke="var(--color-arousal)"
              dot={false}
              connectNulls
              hide={hiddenKeys.has('arousal')}
            />
          </LineChart>
        </ChartContainer>
      </CardContent>
    </Card>
  )
}
