import { useState } from 'react'
import { Link } from 'react-router-dom'
import AlertList from '../components/AlertList.jsx'
import { Bars } from '../components/charts.jsx'
import SalesChart from '../components/SalesChart.jsx'
import { Loaded, PageHead, Panel, Stat, Tag } from '../components/ui.jsx'
import { eur, num, plural, temp } from '../lib/format.js'
import { useApi, useLiveEvent } from '../lib/hooks.js'
import { FRIDGE_STATUS, ORDER_STATUS } from '../lib/labels.js'

export default function Overview() {
  const summary = useApi('/dashboard/summary', ['order', 'table', 'inventory', 'alert'])
  const sales = useApi('/dashboard/sales?days=30', ['order'])
  const alerts = useApi('/alerts', ['alert'])
  return (
    <>
      <PageHead title="Resumo" />
      <Loaded source={summary}>{(s) => {
        const tables = s.tables
        const seats = Object.values(tables).reduce((a, b) => a + b, 0)
        const active = ['pending', 'confirmed', 'preparing', 'ready', 'delivered']
          .map((key) => ({ key, name: ORDER_STATUS[key], value: s.orders.by_status[key] ?? 0 }))
        return (
          <>
            <div className="stats">
              <Stat hero label="Receita de hoje" value={eur(s.orders.revenue_today_eur)}
                detail={plural(s.orders.confirmed_today, 'pedido confirmado', 'pedidos confirmados')} />
              <Stat label="Mesas ocupadas" value={`${tables.occupied ?? 0} de ${seats}`}
                detail={plural(tables.reserved ?? 0, 'reservada', 'reservadas')} />
              <Stat label="Pratos disponíveis" value={num(s.menu.available)}
                detail={plural(s.menu.unavailable, 'indisponível', 'indisponíveis')} />
              <Stat label="Valor em stock" value={eur(s.stock.value_eur)}
                detail={`${eur(s.stock.expiring_value_eur)} com validade próxima`} />
              <Stat label="Desperdício de hoje" value={eur(s.stock.waste_today_eur)}
                detail={`${eur(s.stock.expired_value_eur)} já expirados`} />
            </div>
            <div className="grid-2-1">
              <Panel title="Receita dos últimos 30 dias" actions={<Link to="/vendas">Ver vendas</Link>}>
                <Loaded source={sales}>{(data) => <SalesChart data={data} />}</Loaded>
              </Panel>
              <Panel title="Pedidos em curso" actions={<Link to="/sala">Ver sala</Link>}>
                {active.some((r) => r.value)
                  ? <Bars rows={active} format={num} />
                  : <p className="empty">Não há pedidos em curso.</p>}
              </Panel>
            </div>
            <div className="grid-2-1">
              <Panel title="Alertas por confirmar" actions={<Link to="/alertas">Ver todos</Link>}>
                <Loaded source={alerts}>{({ items }) => {
                  const open = items.filter((a) => !a.acknowledged_at)
                  return open.length
                    ? <AlertList alerts={open.slice(0, 4)} onChange={alerts.reload} />
                    : <p className="empty">Está tudo confirmado.</p>
                }}</Loaded>
              </Panel>
              <Panel title="Frigoríficos" actions={<Link to="/frigorificos">Abrir digital twin</Link>}>
                <Fridges initial={s.fridges} />
              </Panel>
            </div>
          </>
        )
      }}</Loaded>
    </>
  )
}

function Fridges({ initial }) {
  const [readings, setReadings] = useState({})
  useLiveEvent(({ type, data }) => {
    if (type === 'fridge.telemetry') setReadings((old) => ({ ...old, [data.storage_id]: data }))
  })
  return (
    <ul className="mini-fridges">
      {initial.map((f) => readings[f.storage_id] ?? f).map((f) => (
        <li key={f.storage_id}>
          <div><b>{f.name}</b><span className="muted">{plural(f.batches, 'lote', 'lotes')} · alvo {temp(f.target_c)}</span></div>
          <strong>{temp(f.temperature_c)}</strong>
          <Tag tone={FRIDGE_STATUS[f.status].tone}>{FRIDGE_STATUS[f.status].label}</Tag>
        </li>
      ))}
    </ul>
  )
}
