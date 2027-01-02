/** Uma linha por prato com a previsão de cada dia, da maior procura para a menor. */
export function forecastByDish(items, names) {
  const days = [...new Set(items.map((f) => f.forecast_for))].sort()
  const dishes = new Map()
  for (const f of items) {
    const row = dishes.get(f.dish_id) ?? { dish_id: f.dish_id, name: names[f.dish_id] ?? f.dish_id, byDay: {}, total: 0 }
    row.byDay[f.forecast_for] = (row.byDay[f.forecast_for] ?? 0) + f.predicted_servings
    row.total += f.predicted_servings
    dishes.set(f.dish_id, row)
  }
  return { days, rows: [...dishes.values()].sort((a, b) => b.total - a.total) }
}
