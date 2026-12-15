const configuredTimeZone = () => document.documentElement.dataset.timezone || 'Asia/Shanghai'

const formatDate = (value: string | number | Date, options: Intl.DateTimeFormatOptions) => {
  try {
    return new Intl.DateTimeFormat('zh-CN', { ...options, timeZone: configuredTimeZone() }).format(new Date(value))
  } catch {
    return new Intl.DateTimeFormat('zh-CN', { ...options, timeZone: 'Asia/Shanghai' }).format(new Date(value))
  }
}

export const formatTime = (value: string | number | Date) =>
  formatDate(value, { hour: '2-digit', minute: '2-digit', second: '2-digit' })

export const formatDateTime = (value: string | number | Date) =>
  formatDate(value, {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit'
  })

export function formatSpectrumTime(value: string | null | undefined, kind?: 'raw' | 'result' | 'sample') {
  if (!value) return ''
  // 旧谱的无时区时间保留仪器读数。PDT/DAT 的 Delphi 日期也没有时区，
  // result_migration._time 只在序列化时附加了 +00:00。
  if (kind === 'result' || !/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value)) return value.replace('T', ' ').slice(0, 19)
  const instant = Date.parse(value)
  return Number.isFinite(instant) ? formatDateTime(instant).replace(/\//g, '-') : ''
}
