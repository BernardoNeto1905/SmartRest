import { date, dateWeekday, eur, eur0, num } from '../lib/format.js'
import { salesByDay } from '../lib/sales.js'
import { Columns } from './charts.jsx'

export default function SalesChart({ data, field = 'revenue_eur', height }) {
  const { days, history, orders } = salesByDay(data, field)
  if (!days.length) return <p className="empty">Não há vendas neste período.</p>
  const money = field === 'revenue_eur'
  const format = money ? eur : (v) => num(v)
  const rows = days.map((day, i) => ({ day, history: history[i], orders: orders[i] })).reverse()
  return (
    <Columns label={money ? 'Receita por dia' : 'Doses vendidas por dia'} height={height}
      labels={days.map(date)} tipLabels={days.map(dateWeekday)} format={format} axisFormat={money ? eur0 : format}
      series={[
        { name: 'Histórico de demonstração', color: 'var(--series-1)', values: history },
        { name: 'Pedidos no sistema', color: 'var(--series-2)', values: orders },
      ]}
      table={{
        rows, rowKey: (r) => r.day,
        columns: [
          ['Dia', (r) => dateWeekday(r.day)], ['Histórico', (r) => format(r.history), 'num'],
          ['Pedidos no sistema', (r) => format(r.orders), 'num'],
        ],
      }} />
  )
}
