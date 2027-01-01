import assert from 'node:assert/strict'
import { test } from 'node:test'
import { forecastByDish } from '../src/lib/forecast.js'
import { amount, date, daysLeft, ticks } from '../src/lib/format.js'
import { batchState, reasonText } from '../src/lib/labels.js'
import { salesByDay } from '../src/lib/sales.js'
import { plain, stockLevels } from '../src/lib/stock.js'
import { mergeReadings, shelve, temperatureColor } from '../src/twin/layout.js'

test('eixos com marcas redondas que cobrem os dados', () => {
  assert.deepEqual(ticks(0, 4290), [0, 1000, 2000, 3000, 4000, 5000])
  assert.deepEqual(ticks(0, 1), [0, 0.2, 0.4, 0.6, 0.8, 1])
  const marks = ticks(2.4, 9.1)
  assert.ok(marks[0] <= 2.4 && marks.at(-1) >= 9.1)
  assert.ok(ticks(5, 5).length >= 2)
})

test('quantidades, datas e validades em português', () => {
  assert.equal(amount(1500, 'g'), '1,5 kg')
  assert.equal(amount(-250, 'ml'), '-250 ml')
  assert.match(date('2026-12-02'), /^2/)
  assert.equal(daysLeft(1), 'falta 1 dia')
  assert.equal(daysLeft(-2), 'expirou há 2 dias')
})

test('vendas das duas origens alinhadas por dia', () => {
  const result = salesByDay({
    history: [{ day: '2026-12-01', servings: 5 }], orders: [{ day: '2026-12-02', servings: 2 }],
  }, 'servings')
  assert.deepEqual(result, { days: ['2026-12-01', '2026-12-02'], history: [5, 0], orders: [0, 2] })
})

test('o stock só conta lotes utilizáveis e põe primeiro o que falta', () => {
  const kinds = ['a', 'b'].map((id) => ({ ingredient_id: id, reorder_threshold: 10, target_stock: 100 }))
  const rows = stockLevels(kinds, [
    { ingredient_id: 'a', quantity_remaining: 50, usable: true },
    { ingredient_id: 'b', quantity_remaining: 50, usable: false },
  ])
  assert.deepEqual(rows.map((r) => [r.ingredient_id, r.state.key]), [['b', 'out'], ['a', 'ok']])
  assert.equal(plain('Camarão'), 'camarao')
})

test('a quarentena pesa mais do que a validade', () => {
  assert.equal(batchState({ thermal_status: 'quarantined', days_left: -1 }, 3).key, 'quarantined')
  assert.equal(batchState({ thermal_status: 'ok', days_left: -1 }, 3).key, 'expired')
  assert.equal(batchState({ thermal_status: 'ok', days_left: 3 }, 3).key, 'expiring')
  assert.equal(reasonText('expiring:ING1', { ING1: 'Tomate' }), 'validade próxima: Tomate')
})

test('previsões somadas por prato, da maior para a menor', () => {
  const { days, rows } = forecastByDish([
    { dish_id: 'x', forecast_for: '2026-12-03', predicted_servings: 1 },
    { dish_id: 'y', forecast_for: '2026-12-03', predicted_servings: 4 },
    { dish_id: 'x', forecast_for: '2026-12-04', predicted_servings: 2 },
  ], { x: 'Sopa' })
  assert.deepEqual(days, ['2026-12-03', '2026-12-04'])
  assert.deepEqual(rows.map((r) => [r.name, r.total]), [['y', 4], ['Sopa', 3]])
})

test('os lotes cabem sempre nas prateleiras', () => {
  for (const n of [0, 1, 44, 74, 201]) {
    const placed = shelve(Array.from({ length: n }, (_, i) => i))
    assert.equal(placed.length, n)
    assert.ok(placed.every((p) => p.shelf < 5 && p.x > 0 && p.x < 1))
  }
})

test('a cor segue os limites do frigorífico', () => {
  const at = (t) => temperatureColor({ temperature_c: t, target_c: 3, warn_c: 5, critical_c: 8 })
  assert.deepEqual([at(1), at(5), at(20)], ['#5ba8ff', '#fbb315', '#dc3c3d'])
})

test('as leituras repetidas não entram duas vezes', () => {
  const r = (n) => ({ recorded_at: `2027-01-01T00:00:0${n}Z` })
  assert.deepEqual(mergeReadings([r(1), r(2)], [r(2), r(3)]), [r(1), r(2), r(3)])
  assert.equal(mergeReadings([r(1), r(2)], [r(3)], 2).length, 2)
})
