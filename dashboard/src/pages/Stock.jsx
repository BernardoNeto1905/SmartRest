import { useState } from 'react'
import Discard from '../components/Discard.jsx'
import { Choice, Loaded, PageHead, Panel, Stat, Table, Tag } from '../components/ui.jsx'
import { amount, date, daysLeft, eur, num, pct, time } from '../lib/format.js'
import { useApi } from '../lib/hooks.js'
import { batchState, DISCARD_REASON, MOVE_KIND } from '../lib/labels.js'
import { plain, stockLevels } from '../lib/stock.js'

export default function Stock() {
  const [tab, setTab] = useState('batches')
  const [search, setSearch] = useState('')
  const batches = useApi('/inventory/batches', ['inventory'])
  const ingredients = useApi('/ingredients')
  const config = useApi('/ai/config')
  const fridges = useApi('/twin/fridges')
  const expiring = config.data?.expiring_days ?? 3
  const matches = (name) => plain(name).includes(plain(search.trim()))
  return (
    <>
      <PageHead title="Stock e validades">
        <input type="search" placeholder="Procurar ingrediente" aria-label="Procurar ingrediente"
          value={search} onChange={(e) => setSearch(e.target.value)} />
      </PageHead>
      <Loaded source={batches}>{({ items }) => {
        const states = items.map((b) => batchState(b, expiring).key)
        const count = (key) => states.filter((s) => s === key).length
        return (
          <div className="stats">
            <Stat label="Lotes em stock" value={num(items.length)}
              detail={eur(items.reduce((t, b) => t + b.quantity_remaining * b.unit_cost_eur, 0))} />
            <Stat label="Validade próxima" value={num(count('expiring'))} detail={`Até ${expiring} dias`} />
            <Stat label="Fora de validade" value={num(count('expired'))} detail="Ainda em stock" />
            <Stat label="Em quarentena" value={num(count('quarantined'))} detail="Por falha de temperatura" />
          </div>
        )
      }}</Loaded>
      <Panel title={{ batches: 'Lotes por validade', levels: 'Nível por ingrediente', moves: 'Movimentos' }[tab]} actions={
        <Choice label="Vista" value={tab} onChange={setTab}
          options={[['batches', 'Lotes'], ['levels', 'Níveis'], ['moves', 'Movimentos']]} />}>
        {tab === 'batches' && (
          <Batches source={batches} matches={matches} expiring={expiring}
            storages={Object.fromEntries((fridges.data?.items ?? []).map((f) => [f.storage_id, f.name]))} />
        )}
        {tab === 'levels' && (
          <Loaded source={ingredients}>{(kinds) => (
            <Loaded source={batches}>{(lots) => (
              <Levels rows={stockLevels(kinds.items, lots.items).filter((i) => matches(i.name))} />
            )}</Loaded>
          )}</Loaded>
        )}
        {tab === 'moves' && <Moves matches={matches} />}
      </Panel>
    </>
  )
}

const Nothing = () => <p className="empty">Não há nada para mostrar.</p>

function Batches({ source, matches, expiring, storages }) {
  const [discarding, setDiscarding] = useState(null)
  return (
    <>
      <Loaded source={source}>{({ items }) => {
        const rows = items.filter((b) => matches(b.name))
        return rows.length ? (
          <Table tall caption="Lotes por validade" rows={rows} rowKey={(b) => b.batch_id} columns={[
            ['Ingrediente', (b) => b.name], ['Quantidade', (b) => amount(b.quantity_remaining, b.unit), 'num'],
            ['Validade', (b) => <>{date(b.expiry_date)} <span className="muted">· {daysLeft(b.days_left)}</span></>],
            ['Estado', (b) => { const s = batchState(b, expiring); return <Tag tone={s.tone}>{s.label}</Tag> }],
            ['Local', (b) => storages[b.storage_id] ?? (b.storage_id || 'Despensa')],
            ['Valor', (b) => eur(b.quantity_remaining * b.unit_cost_eur), 'num'],
            ['Ações', (b) => (
              <button className="button small" onClick={() => setDiscarding(b)}
                aria-label={`Registar desperdício de ${b.name}, lote ${b.batch_id}`}>Desperdício</button>)],
          ]} />
        ) : <Nothing />
      }}</Loaded>
      {discarding && <Discard batch={discarding} onClose={() => setDiscarding(null)} onDone={source.reload} />}
    </>
  )
}

function Levels({ rows }) {
  if (!rows.length) return <Nothing />
  return (
    <Table tall caption="Stock utilizável por ingrediente" rows={rows} rowKey={(i) => i.ingredient_id} columns={[
      ['Ingrediente', (i) => i.name],
      ['Estado', (i) => <Tag tone={i.state.tone}>{i.state.label}</Tag>],
      ['Face ao objetivo', (i) => (
        <span className="meter"><span><i style={{ width: `${Math.min(100, i.fill * 100)}%` }} /></span>{pct(i.fill * 100)}</span>)],
      ['Utilizável', (i) => amount(i.stock, i.unit), 'num'],
      ['Mínimo', (i) => amount(i.reorder_threshold, i.unit), 'num'],
      ['Objetivo', (i) => amount(i.target_stock, i.unit), 'num'],
    ]} />
  )
}

function Moves({ matches }) {
  const [kind, setKind] = useState('')
  const moves = useApi(`/dashboard/stock-moves?limit=300${kind && `&kind=${kind}`}`, ['inventory'])
  return (
    <>
      <Choice label="Tipo de movimento" value={kind} onChange={setKind}
        options={[['', 'Todos'], ...Object.entries(MOVE_KIND)]} />
      <Loaded source={moves}>{({ items }) => {
        const rows = items.filter((m) => matches(m.name))
        return rows.length ? (
          <Table tall caption="Movimentos de stock" rows={rows} rowKey={(m) => m.move_id} columns={[
            ['Quando', (m) => `${date(m.business_date)}, ${time(m.created_at)}`], ['Ingrediente', (m) => m.name],
            ['Tipo', (m) => MOVE_KIND[m.kind] ?? m.kind],
            ['Detalhe', (m) => (m.order_id ? `Pedido ${m.order_id}` : DISCARD_REASON[m.reason] ?? m.reason ?? '—')],
            ['Quantidade', (m) => amount(m.quantity, m.unit), 'num'], ['Custo', (m) => eur(Math.abs(m.cost_eur)), 'num'],
          ]} />
        ) : <Nothing />
      }}</Loaded>
    </>
  )
}
