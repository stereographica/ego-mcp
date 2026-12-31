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
