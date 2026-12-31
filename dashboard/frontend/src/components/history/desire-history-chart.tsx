import { useMemo, useState } from 'react'
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  XAxis,
  YAxis,
} from 'recharts'

import {
  ChartContainer,
  ChartLegend,
  ChartLegendContent,
  ChartTooltip,
  ChartTooltipContent,
} from '@/components/ui/chart'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import {
  buildDesireHistoryChartConfig,
  buildDesireHistorySeriesKeys,
} from '@/desires'
import { formatTooltipTimestampLabel } from '@/components/relationships/tooltip-utils'
import { useTimestampFormatter } from '@/hooks/use-timestamp-formatter'
import type { DesireCatalogItem, HistoryMarker } from '@/types'
import { resolveDesireSeriesColor } from '@/components/history/desire-history-chart-utils'

type DesireHistoryChartProps = {
  desireChartData: Record<string, number | string>[]
  desireKeys: string[]
  desireCatalog: DesireCatalogItem[]
  markers?: HistoryMarker[]
}

export const DesireHistoryChart = ({
  desireChartData,
  desireKeys,
  desireCatalog,
  markers = [],
}: DesireHistoryChartProps) => {
  const { formatTs } = useTimestampFormatter()
  const [hiddenKeys, setHiddenKeys] = useState<Set<string>>(new Set())
  const sortedCatalog = useMemo(
    () =>
      desireCatalog
        .slice()
        .sort(
          (lhs, rhs) =>
            lhs.maslow_level - rhs.maslow_level || lhs.id.localeCompare(rhs.id),
        ),
    [desireCatalog],
  )
  const chartConfig = useMemo(
    () => buildDesireHistoryChartConfig(desireCatalog, desireKeys),
    [desireCatalog, desireKeys],
  )
  const allSeriesKeys = useMemo(
    () => buildDesireHistorySeriesKeys(desireCatalog, desireKeys),
    [desireCatalog, desireKeys],
  )
  const dynamicKeys = useMemo(
    () => allSeriesKeys.slice(sortedCatalog.length),
    [allSeriesKeys, sortedCatalog.length],
  )
  const desireMarkers = useMemo(
    () =>
      markers.filter(
        (marker) =>
          marker.kind === 'impulse' ||
          marker.kind === 'emergent' ||
          marker.kind === 'proust',
      ),
    [markers],
  )
  const visibleKeys = useMemo(
    () => allSeriesKeys.filter((key) => !hiddenKeys.has(key)),
    [allSeriesKeys, hiddenKeys],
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

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm">Desire parameter history</CardTitle>
      </CardHeader>
      <CardContent>
        {desireChartData.length === 0 ? (
          <p className="text-muted-foreground mt-2 text-xs">
            No desire metric data in selected range.
          </p>
        ) : (
          <ChartContainer config={chartConfig} className="h-[340px] w-full">
            <LineChart data={desireChartData}>
              <CartesianGrid strokeDasharray="3 3" />
              <XAxis dataKey="ts" hide />
              <YAxis domain={[0, 1]} />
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
              {desireMarkers.map((marker) => (
                <ReferenceLine
                  key={`${marker.kind}-${marker.ts}-${marker.desire_key ?? marker.detail ?? ''}`}
                  x={marker.ts}
                  stroke={
                    marker.kind === 'impulse'
                      ? 'var(--color-chart-1)'
                      : marker.kind === 'proust'
                        ? 'var(--color-chart-3)'
                        : 'var(--color-chart-4)'
                  }
                  strokeDasharray="3 3"
                  ifOverflow="extendDomain"
                  label={{
                    value:
                      marker.kind === 'impulse'
                        ? `Impulse: ${marker.detail ?? marker.desire_key ?? ''}`
                        : marker.kind === 'proust'
                          ? `Proust: ${marker.detail ?? marker.memory_id ?? ''}`
                          : (marker.detail ?? 'Emergent'),
                    position: 'top',
                    fill: 'var(--color-muted-foreground)',
                    fontSize: 10,
                  }}
                />
              ))}
              {sortedCatalog.map((item, index) => (
                <Line
                  key={item.id}
                  type="monotone"
                  isAnimationActive={false}
                  dataKey={item.id}
                  stroke={resolveDesireSeriesColor(item.id, chartConfig, index)}
                  dot={false}
                  connectNulls
                  hide={hiddenKeys.has(item.id)}
                />
              ))}
              {dynamicKeys.map((key, index) => (
                <Line
                  key={key}
                  type="monotone"
                  isAnimationActive={false}
                  dataKey={key}
                  stroke={resolveDesireSeriesColor(key, chartConfig, index)}
                  strokeWidth={2}
                  strokeDasharray="4 2"
                  dot={false}
                  connectNulls
                  hide={hiddenKeys.has(key)}
                />
              ))}
            </LineChart>
          </ChartContainer>
        )}
      </CardContent>
    </Card>
  )
}
