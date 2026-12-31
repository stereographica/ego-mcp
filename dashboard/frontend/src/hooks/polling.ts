import type { DateRange } from '@/types'

const HOUR_MS = 3_600_000

/** Long ranges use wide buckets, so refreshing them often shows nothing new. */
export const pollIntervalFor = ({ from, to }: DateRange): number => {
  const span = Date.parse(to) - Date.parse(from)
  if (span <= HOUR_MS) return 2_000
  if (span <= 24 * HOUR_MS) return 10_000
  return 60_000
}

/**
 * Call `load` now and again `intervalMs` after each run has finished, so a slow
 * response never piles up requests. Returns a function that stops it.
 */
export const startPolling = (
  load: () => Promise<void>,
  intervalMs: number,
): (() => void) => {
  let stopped = false
  let timer: ReturnType<typeof setTimeout> | undefined
  const run = async () => {
    try {
      await load()
    } finally {
      if (!stopped) timer = setTimeout(() => void run(), intervalMs)
    }
  }
  void run()
  return () => {
    stopped = true
    clearTimeout(timer)
  }
}
