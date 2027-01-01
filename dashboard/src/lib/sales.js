/** Junta as duas séries de vendas da API por dia, com zero nos dias sem vendas. */
export function salesByDay({ history, orders }, field) {
  const days = [...new Set([...history, ...orders].map((r) => r.day))].sort()
  const values = (rows) => {
    const byDay = new Map(rows.map((r) => [r.day, r[field]]))
    return days.map((d) => byDay.get(d) ?? 0)
  }
  return { days, history: values(history), orders: values(orders) }
}
