import { useState } from 'react'
import { Choice, Loaded, PageHead, Panel, Table, Tag } from '../components/ui.jsx'
import { eur, num, plural, time } from '../lib/format.js'
import { useApi } from '../lib/hooks.js'
import { ORDER_STATUS, TABLE_STATUS } from '../lib/labels.js'

const TONE = { ready: 'warning', paid: 'good', cancelled: 'neutral' }
const OPEN = new Set(['pending', 'confirmed', 'preparing', 'ready', 'delivered'])

export default function Service() {
  const [table, setTable] = useState(null)
  const [view, setView] = useState('open')
  const tables = useApi('/tables', ['table', 'order'])
  const orders = useApi('/orders?limit=200', ['order'])
  return (
    <>
      <PageHead title="Mesas e pedidos" />
      <Panel title="Mesas" note="Escolhe uma mesa para ver só os pedidos dela">
        <Loaded source={tables}>{({ items }) => (
          <div className="tables">
            {items.map((t) => (
              <button key={t.table_id} className={`table-card is-${t.status}`} aria-pressed={table === t.table_id}
                onClick={() => setTable(table === t.table_id ? null : t.table_id)}>
                <b>{t.name}</b>
                <span className="table-status">{TABLE_STATUS[t.status]}</span>
                <span className="muted">
                  {t.customer_count ? `${num(t.customer_count)} de ${num(t.capacity)} lugares` : plural(t.capacity, 'lugar', 'lugares')}
                </span>
                <span className="muted">
                  {t.open_orders ? `${plural(t.open_orders, 'pedido', 'pedidos')} · ${eur(t.total_eur)}` : 'Sem pedidos'}
                </span>
                {t.opened_at && <span className="muted">Aberta às {time(t.opened_at)}</span>}
              </button>
            ))}
          </div>
        )}</Loaded>
      </Panel>
      <Panel title={table ? `Pedidos da mesa ${table}` : 'Pedidos'} actions={
        <Choice label="Pedidos a mostrar" value={view} onChange={setView}
          options={[['open', 'Em curso'], ['all', 'Últimos 200']]} />}>
        <Loaded source={orders}>{({ items }) => {
          const rows = items.filter((o) => (view === 'all' || OPEN.has(o.status)) && (!table || o.table_id === table))
          if (!rows.length) return <p className="empty">Não há pedidos para mostrar.</p>
          return (
            <Table caption="Pedidos" rows={rows} rowKey={(o) => o.order_id} columns={[
              ['N.º', (o) => o.order_id, 'num'], ['Mesa', (o) => o.table_id, 'num'],
              ['Estado', (o) => <Tag tone={TONE[o.status]}>{ORDER_STATUS[o.status]}</Tag>],
              ['Artigos', (o) => (
                <ul className="lines">{o.items.map((i) => (
                  <li key={i.item_id}>{i.quantity} × {i.name}{i.notes && <span className="muted"> ({i.notes})</span>}</li>
                ))}</ul>)],
              ['Funcionário', (o) => o.employee_name ?? '—'], ['Hora', (o) => time(o.created_at), 'num'],
              ['Total', (o) => eur(o.total_eur), 'num'],
            ]} />
          )
        }}</Loaded>
      </Panel>
    </>
  )
}
