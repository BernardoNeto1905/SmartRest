/** Soma os lotes utilizáveis de cada ingrediente e compara com o mínimo e o objetivo. */
export function stockLevels(ingredients, batches) {
  const totals = new Map()
  for (const b of batches) {
    if (b.usable) totals.set(b.ingredient_id, (totals.get(b.ingredient_id) ?? 0) + b.quantity_remaining)
  }
  return ingredients.map((i) => {
    const stock = totals.get(i.ingredient_id) ?? 0
    const state = stock <= 0 ? { key: 'out', label: 'Sem stock', tone: 'critical', rank: 0 }
      : stock <= i.reorder_threshold ? { key: 'low', label: 'Abaixo do mínimo', tone: 'warning', rank: 1 }
        : stock > i.target_stock ? { key: 'over', label: 'Acima do objetivo', tone: 'neutral', rank: 2 }
          : { key: 'ok', label: 'Normal', tone: 'good', rank: 3 }
    return { ...i, stock, state, fill: i.target_stock ? stock / i.target_stock : 0 }
  }).sort((a, b) => a.state.rank - b.state.rank || a.fill - b.fill)
}

/** Pesquisa sem distinguir maiúsculas nem acentos. */
export const plain = (text) => text.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase()
