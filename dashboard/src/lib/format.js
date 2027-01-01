const LOCALE = 'pt-PT'
const euros = new Intl.NumberFormat(LOCALE, { style: 'currency', currency: 'EUR' })
const whole = new Intl.NumberFormat(LOCALE, { style: 'currency', currency: 'EUR', maximumFractionDigits: 0 })
const numbers = [0, 1, 2].map((digits) => new Intl.NumberFormat(LOCALE, { maximumFractionDigits: digits }))
const fixed = new Intl.NumberFormat(LOCALE, { minimumFractionDigits: 1, maximumFractionDigits: 1 })
const clock = new Intl.DateTimeFormat(LOCALE, { hour: '2-digit', minute: '2-digit' })
const clockSeconds = new Intl.DateTimeFormat(LOCALE, { hour: '2-digit', minute: '2-digit', second: '2-digit' })
// Uma data sem hora é lida como UTC; mostrá-la noutro fuso podia trocar o dia.
const day = new Intl.DateTimeFormat(LOCALE, { day: 'numeric', month: 'short', timeZone: 'UTC' })
const longDay = new Intl.DateTimeFormat(LOCALE, { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' })
const weekday = new Intl.DateTimeFormat(LOCALE, { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' })

export const eur = (v) => euros.format(v)
export const eur0 = (v) => whole.format(v)
export const num = (v, digits = 0) => numbers[digits].format(v)
export const temp = (v) => `${fixed.format(v)} °C`
export const pct = (v) => `${numbers[0].format(v)}%`
export const date = (iso) => day.format(new Date(iso))
export const dateLong = (iso) => longDay.format(new Date(iso))
export const dateWeekday = (iso) => weekday.format(new Date(iso))
export const time = (iso) => clock.format(new Date(iso))
export const timeSeconds = (iso) => clockSeconds.format(new Date(iso))
export const plural = (n, one, many) => `${num(n)} ${n === 1 ? one : many}`

/** 1500 g passa a 1,5 kg; 1500 ml a 1,5 l. */
export function amount(value, unit) {
  const size = Math.abs(value)
  if (unit === 'g' && size >= 1000) return `${num(value / 1000, 2)} kg`
  if (unit === 'ml' && size >= 1000) return `${num(value / 1000, 2)} l`
  return `${num(value, 1)} ${unit}`
}

export function daysLeft(n) {
  if (n < 0) return `expirou há ${plural(-n, 'dia', 'dias')}`
  if (n === 0) return 'expira hoje'
  return `${n === 1 ? 'falta' : 'faltam'} ${plural(n, 'dia', 'dias')}`
}

/** Limites redondos para um eixo, com cerca de `count` marcas. */
export function ticks(min, max, count = 5) {
  const span = max - min || 1
  const raw = span / count
  const power = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 2.5, 5, 10].find((m) => m * power >= raw) * power
  const first = Math.floor(min / step)
  const last = Math.ceil(max / step)
  return Array.from({ length: Math.max(1, last - first) + 1 }, (_, i) => Number(((first + i) * step).toFixed(6)))
}
