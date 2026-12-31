import { pollIntervalFor, startPolling } from '@/hooks/polling'

const rangeOf = (hours: number) => ({
  from: new Date(0).toISOString(),
  to: new Date(hours * 3_600_000).toISOString(),
})

describe('polling', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('refreshes long ranges less often', () => {
    expect(pollIntervalFor(rangeOf(1))).toBe(2_000)
    expect(pollIntervalFor(rangeOf(24))).toBe(10_000)
    expect(pollIntervalFor(rangeOf(24 * 7))).toBe(60_000)
  })

  it('waits for a slow response before asking again', async () => {
    let finish = () => {}
    const load = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve
        }),
    )
    const stop = startPolling(load, 1_000)

    await vi.advanceTimersByTimeAsync(5_000)
    expect(load).toHaveBeenCalledTimes(1)

    finish()
    await vi.advanceTimersByTimeAsync(1_000)
    expect(load).toHaveBeenCalledTimes(2)

    stop()
    finish()
    await vi.advanceTimersByTimeAsync(5_000)
    expect(load).toHaveBeenCalledTimes(2)
  })
})
