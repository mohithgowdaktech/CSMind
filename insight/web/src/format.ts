export function show(value: number | null | undefined, unit: string, compact = false) {
  if (value == null) return 'n/a'
  if (unit === 'percent') return `${(value * 100).toFixed(1)}%`
  const options: Intl.NumberFormatOptions = compact && Math.abs(value) >= 1000
    ? { notation: 'compact', maximumFractionDigits: 1 } : { maximumFractionDigits: Math.abs(value) < 1000 && unit === 'currency' ? 2 : 0 }
  const text = Math.abs(value).toLocaleString('en-AU', options)
  return `${value < 0 ? '\u2212' : ''}${unit === 'currency' ? '$' : ''}${text}`
}

export function signed(value: number, unit: string, compact = false) {
  if (unit === 'percent') return `${value < 0 ? '\u2212' : '+'}${Math.abs(value * 100).toFixed(1)} pts`
  return `${value > 0 ? '+' : ''}${show(value, unit, compact)}`
}

const day = (iso: string) => new Date(`${iso}T00:00:00`).toLocaleDateString('en-AU', { day: 'numeric', month: 'short', year: 'numeric' })
export const range = (period: [string, string]) => `${day(period[0])} to ${day(period[1])}`
export const month = (value: string) => /^\d{4}-\d{2}$/.test(value)
  ? new Date(`${value}-01T00:00:00`).toLocaleDateString('en-AU', { month: 'short', year: '2-digit' }) : value

export const UNITS: Record<string, string> = {
  revenue: 'currency', average_order_value: 'currency', gross_profit: 'currency', refunds: 'currency', revenue_target: 'currency',
  discount_rate: 'percent', return_rate: 'percent', gross_margin: 'percent', out_of_stock_rate: 'percent', target_attainment: 'percent',
}
export const unitOf = (name: string) => UNITS[name] ?? 'count'
export const words = (name: string) => name.replaceAll('_', ' ').replace(/^./, c => c.toUpperCase())
