import { Component, useEffect, useState } from 'react'
import { Line } from '../components/charts.jsx'
import Discard from '../components/Discard.jsx'
import { Choice, Dialog, Failure, Loaded, PageHead, Panel, Table, Tag } from '../components/ui.jsx'
import { api } from '../lib/api.js'
import { amount, date, daysLeft, eur, num, pct, plural, temp, timeSeconds } from '../lib/format.js'
import { useAction, useApi, useLiveEvent } from '../lib/hooks.js'
import { ANOMALY, batchState, FRIDGE_STATUS } from '../lib/labels.js'
import { mergeReadings } from './layout.js'
import Scene from './Scene.jsx'

const LEGEND = [
  ['Em boas condições', '#9aa88f'], ['Validade próxima', '#fbb315'],
  ['Fora de validade', '#f18a59'], ['Em quarentena', '#dc3c3d'],
]
// Minutos simulados. A porta aquece depressa; sem compressor demora mais a chegar ao limite crítico.
const MINUTES = { door_open: 30, compressor_failure: 120 }

export default function Twin() {
  const fridges = useApi('/twin/fridges')
  const [readings, setReadings] = useState({})
  useLiveEvent(({ type, data }) => {
    if (type === 'fridge.telemetry') setReadings((old) => ({ ...old, [data.storage_id]: data }))
    // Depois de uma falha na ligação valem os valores lidos de novo por HTTP.
    else if (type === 'connected') setReadings({})
  })
  const update = (view) => setReadings((old) => ({ ...old, [view.storage_id]: view }))
  return (
    <>
      <PageHead title="Digital twin dos frigoríficos" />
      <Loaded source={fridges}>{({ items }) => (
        <Room fridges={items.map((f) => readings[f.storage_id] ?? f)} update={update} />
      )}</Loaded>
    </>
  )
}

function Room({ fridges, update }) {
  const [selected, setSelected] = useState(fridges[0].storage_id)
  const [highlight, setHighlight] = useState(null)
  const batches = useApi('/inventory/batches', ['inventory'])
  const ingredients = useApi('/ingredients')
  const config = useApi('/ai/config')
  const targets = Object.fromEntries((ingredients.data?.items ?? []).map((i) => [i.ingredient_id, i.target_stock]))
  const stateOf = (batch) => batchState(batch, config.data?.expiring_days ?? 3)
  const contents = Object.groupBy(batches.data?.items ?? [], (b) => b.storage_id ?? 'pantry')
  const fridge = fridges.find((f) => f.storage_id === selected)
  return (
    <>
      <div className="twin">
        <section className="panel twin-stage">
          <NoWebGL>
            <Scene fridges={fridges} contents={contents} targets={targets} stateOf={stateOf}
              selected={selected} onSelect={setSelected} highlight={highlight} />
          </NoWebGL>
          <ul className="legend">{LEGEND.map(([name, color]) => <li key={name}><i style={{ background: color }} />{name}</li>)}</ul>
          <p className="note">
            Cada bloco é um lote, com os que expiram primeiro em cima. A altura mostra quanto há face ao stock objetivo.
          </p>
        </section>
        <div className="twin-side">
          <Choice label="Frigorífico" value={selected} onChange={setSelected}
            options={fridges.map((f) => [f.storage_id, f.storage_type === 'fresco' ? 'Frescos' : 'Lacticínios e charcutaria'])} />
          <State fridge={fridge} />
          <Controls key={selected} fridge={fridge} update={update} reload={batches.reload} />
        </div>
      </div>
      <Telemetry key={selected} fridge={fridge} />
      <Panel title="Conteúdo" note={fridge.name}>
        <Loaded source={batches}>{() => (
          <Contents rows={contents[selected] ?? []} stateOf={stateOf} onHighlight={setHighlight} reload={batches.reload} />
        )}</Loaded>
      </Panel>
    </>
  )
}

class NoWebGL extends Component {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() {
    return this.state.failed
      ? <p className="empty">Este browser não consegue mostrar o modelo 3D. Os dados ao lado continuam atualizados.</p>
      : <div className="twin-canvas">{this.props.children}</div>
  }
}

function State({ fridge: f }) {
  const status = FRIDGE_STATUS[f.status]
  return (
    <Panel title={f.name}>
      <p className="twin-temp">{temp(f.temperature_c)} <Tag tone={status.tone}>{status.label}</Tag></p>
      <dl className="facts">
        <dt>Limites</dt><dd>alvo {num(f.target_c)}, aviso {num(f.warn_c)}, crítico {num(f.critical_c)} °C</dd>
        <dt>Humidade</dt><dd>{pct(f.humidity_pct)}</dd>
        <dt>Porta</dt><dd>{f.door_open ? 'Aberta' : 'Fechada'}</dd>
        <dt>Compressor</dt>
        <dd>{f.anomaly === 'compressor_failure' ? 'Avariado' : f.compressor_on ? 'A trabalhar' : 'Parado'}</dd>
        <dt>Conteúdo</dt><dd>{plural(f.batches, 'lote', 'lotes')}, {eur(f.stock_value_eur)}</dd>
        <dt>Em quarentena</dt><dd>{plural(f.batches_quarantined, 'lote', 'lotes')}</dd>
      </dl>
    </Panel>
  )
}

function Controls({ fridge, update, reload }) {
  const [releasing, setReleasing] = useState(false)
  const path = `/twin/fridges/${encodeURIComponent(fridge.storage_id)}`
  const inject = useAction(async (type) => update(
    await api(`${path}/anomaly`, { method: 'POST', body: { type, minutes: MINUTES[type] } })))
  const stop = useAction(async () => update(await api(`${path}/anomaly`, { method: 'DELETE' })))
  const release = useAction(async () => {
    update(await api(`${path}/release`, { method: 'POST' }))
    setReleasing(false)
    await reload()
  })
  return (
    <Panel title="Simular" note="Uma falha prolongada põe os lotes em quarentena e tira pratos do menu.">
      {fridge.anomaly ? (
        <div className="row">
          <Tag tone="warning">{ANOMALY[fridge.anomaly] ?? fridge.anomaly}</Tag>
          <button className="button" disabled={stop.busy} onClick={stop.run}>Parar a simulação</button>
        </div>
      ) : (
        <div className="row">
          {Object.keys(MINUTES).map((type) => (
            <button key={type} className="button" disabled={inject.busy} onClick={() => inject.run(type)}>
              {type === 'door_open' ? 'Abrir a porta' : 'Avariar o compressor'}
            </button>
          ))}
        </div>
      )}
      <Failure error={inject.error ?? stop.error} />
      {fridge.batches_quarantined > 0 && (
        <button className="button primary" disabled={fridge.status === 'critical'} onClick={() => setReleasing(true)}
          title={fridge.status === 'critical' ? 'Só depois de a temperatura baixar do limite crítico' : undefined}>
          Libertar {plural(fridge.batches_quarantined, 'lote', 'lotes')}
        </button>
      )}
      {fridge.batches_quarantined > 0 && fridge.status === 'critical' && (
        <p className="note">Só podes libertar os lotes quando a temperatura baixar do limite crítico.</p>
      )}
      {releasing && (
        <Dialog title="Libertar lotes em quarentena" onClose={() => setReleasing(false)}>
          <p>Confirma que os lotes foram inspecionados. Voltam a contar como stock e os pratos voltam ao menu.</p>
          <Failure error={release.error} />
          <div className="dialog-actions">
            <button className="button" onClick={() => setReleasing(false)}>Cancelar</button>
            <button className="button primary" disabled={release.busy} onClick={release.run}>Libertar lotes</button>
          </div>
        </Dialog>
      )}
    </Panel>
  )
}

function Telemetry({ fridge }) {
  const source = useApi(`/twin/fridges/${encodeURIComponent(fridge.storage_id)}/telemetry?limit=300`)
  const [recent, setRecent] = useState([])
  useEffect(() => {
    if (!fridge.updated_at) return
    setRecent((old) => mergeReadings(old, [{ ...fridge, recorded_at: fridge.updated_at }]))
  }, [fridge])
  return (
    <Loaded source={source}>{({ items }) => {
      const readings = mergeReadings(items, recent)
      if (readings.length < 2) return <Panel title="Temperatura"><p className="empty">À espera das primeiras leituras.</p></Panel>
      const labels = readings.map((r) => timeSeconds(r.recorded_at))
      const table = {
        rows: readings.toReversed(), rowKey: (r) => r.recorded_at,
        columns: [
          ['Hora', (r) => timeSeconds(r.recorded_at)], ['Temperatura', (r) => temp(r.temperature_c), 'num'],
          ['Humidade', (r) => pct(r.humidity_pct), 'num'], ['Porta', (r) => (r.door_open ? 'Aberta' : 'Fechada')],
          ['Compressor', (r) => (r.compressor_on ? 'A trabalhar' : 'Parado')],
        ],
      }
      const tip = (i) => (
        <>
          <span>Temperatura<strong>{temp(readings[i].temperature_c)}</strong></span>
          <span>Humidade<strong>{pct(readings[i].humidity_pct)}</strong></span>
          <span>Porta<strong>{readings[i].door_open ? 'aberta' : 'fechada'}</strong></span>
        </>
      )
      const note = `Últimas ${readings.length} leituras`
      return (
        <div className="grid-2-1">
          <Panel title="Temperatura" note={note}>
            <Line label="Temperatura em graus Celsius" labels={labels} values={readings.map((r) => r.temperature_c)}
              color="var(--series-2)" format={(v) => `${num(v, 1)} °C`} tip={tip} table={table} limits={[
                { value: fridge.warn_c, name: `Aviso, ${num(fridge.warn_c)} °C` },
                { value: fridge.critical_c, name: `Crítico, ${num(fridge.critical_c)} °C` },
              ]} />
          </Panel>
          <Panel title="Humidade" note={note}>
            <Line label="Humidade em percentagem" labels={labels} values={readings.map((r) => r.humidity_pct)}
              color="var(--series-2)" format={(v) => `${num(v, 2)}%`} tip={tip} table={table} />
          </Panel>
        </div>
      )
    }}</Loaded>
  )
}

function Contents({ rows, stateOf, onHighlight, reload }) {
  const [discarding, setDiscarding] = useState(null)
  if (!rows.length) return <p className="empty">Este frigorífico está vazio.</p>
  return (
    <>
      <Table tall caption="Lotes no frigorífico" rows={rows} rowKey={(b) => b.batch_id} columns={[
        ['Ingrediente', (b) => (
          <span onPointerEnter={() => onHighlight(b.batch_id)} onPointerLeave={() => onHighlight(null)}>{b.name}</span>)],
        ['Estado', (b) => { const s = stateOf(b); return <Tag tone={s.tone}>{s.label}</Tag> }],
        ['Validade', (b) => <>{date(b.expiry_date)} <span className="muted">· {daysLeft(b.days_left)}</span></>],
        ['Quantidade', (b) => amount(b.quantity_remaining, b.unit), 'num'],
        ['Valor', (b) => eur(b.quantity_remaining * b.unit_cost_eur), 'num'],
        ['Ações', (b) => <button className="button small" onClick={() => setDiscarding(b)}
          aria-label={`Registar desperdício de ${b.name}, lote ${b.batch_id}`}>Desperdício</button>],
      ]} />
      {discarding && <Discard batch={discarding} onClose={() => setDiscarding(null)} onDone={reload} />}
    </>
  )
}
