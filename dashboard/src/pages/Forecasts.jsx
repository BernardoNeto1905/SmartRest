import { useState } from 'react'
import { Choice, Loaded, PageHead, Panel, Stat, Table, Tag } from '../components/ui.jsx'
import { amount, dateWeekday, num, pct, time } from '../lib/format.js'
import { forecastByDish } from '../lib/forecast.js'
import { useApi } from '../lib/hooks.js'
import { reasonText } from '../lib/labels.js'

const TYPE = { special: 'Especial', popular: 'Popular', normal: 'Normal' }

export default function Forecasts() {
  const [tab, setTab] = useState('dishes')
  const forecasts = useApi('/ai/forecasts', ['menu', 'order', 'inventory'])
  const ranking = useApi('/ai/recommendations', ['menu', 'order', 'inventory'])
  const models = useApi('/ai/model-versions', ['menu'])
  const dishNames = Object.fromEntries((ranking.data?.items ?? []).map((d) => [d.dish_id, d.name]))
  return (
    <>
      <PageHead title="Previsões" />
      <Loaded source={forecasts}>{(data) => {
        const { days, rows } = forecastByDish(data.items, dishNames)
        const short = data.ingredient_needs.filter((i) => i.shortfall > 0)
          .sort((a, b) => b.shortfall / b.needed - a.shortfall / a.needed)
        const ingredientNames = Object.fromEntries(data.ingredient_needs.map((i) => [i.ingredient_id, i.name]))
        const first = data.items[0]
        return (
          <>
            {first && !first.forecast_run_id && (
              <p className="notice">O módulo de IA ainda não publicou previsões. Até lá, a API usa a média dos últimos 7 dias.</p>
            )}
            <div className="stats">
              {days.map((d) => (
                <Stat key={d} label={dateWeekday(d)} detail="doses previstas"
                  value={num(rows.reduce((t, r) => t + (r.byDay[d] ?? 0), 0))} />
              ))}
              <Stat label="Ingredientes em falta" value={num(short.length)} detail="Para servir a procura prevista" />
              <Stat label="Modelo" value={first?.forecast_run_id ? first.model_version : 'Média de 7 dias'}
                detail={<Accuracy models={models.data} version={first?.model_version} />} />
            </div>
            <Panel title={{ dishes: 'Procura por prato', needs: 'Compras necessárias', menu: 'Ordem do menu' }[tab]}
              note={{
                dishes: 'Doses previstas em cada dia', needs: 'O que falta para servir toda a procura prevista',
                menu: 'A posição em que cada prato aparece aos clientes, e porquê',
              }[tab]}
              actions={<Choice label="Vista" value={tab} onChange={setTab}
                options={[['dishes', 'Pratos'], ['needs', 'Compras'], ['menu', 'Menu']]} />}>
              {tab === 'dishes' && (rows.length ? (
                <Table tall caption="Doses previstas por prato" rows={rows} rowKey={(r) => r.dish_id} columns={[
                  ['Prato', (r) => r.name], ...days.map((d) => [dateWeekday(d), (r) => num(r.byDay[d] ?? 0, 1), 'num']),
                  ['Total', (r) => <b>{num(r.total, 1)}</b>, 'num'],
                ]} />) : <p className="empty">Não há previsões.</p>)}
              {tab === 'needs' && (short.length ? (
                <Table tall caption="Ingredientes em falta" rows={short} rowKey={(i) => i.ingredient_id} columns={[
                  ['Ingrediente', (i) => i.name],
                  ['Procura coberta', (i) => (
                    <span className="meter"><span><i style={{ width: `${i.usable_stock / i.needed * 100}%` }} /></span>
                      {pct(i.usable_stock / i.needed * 100)}</span>)],
                  ['Necessário', (i) => amount(i.needed, i.unit), 'num'],
                  ['Utilizável', (i) => amount(i.usable_stock, i.unit), 'num'],
                  ['Em falta', (i) => <b>{amount(i.shortfall, i.unit)}</b>, 'num'],
                ]} />) : <p className="empty">O stock chega para a procura prevista.</p>)}
              {tab === 'menu' && <Ranking source={ranking} names={ingredientNames} />}
            </Panel>
          </>
        )
      }}</Loaded>
    </>
  )
}

function Accuracy({ models, version }) {
  const model = models?.items.find((m) => m.model_version === version)
  const wape = model?.metrics?.wape ?? model?.wape
  return wape === undefined ? 'Sem avaliação registada' : `Erro médio (WAPE) de ${pct(wape * 100)}`
}

function Ranking({ source, names }) {
  return (
    <Loaded source={source}>{({ items, decision }) => (
      <>
        <p className="note">
          {decision
            ? `Ordem decidida pela IA às ${time(decision.generated_at)}${decision.is_stale ? '. O stock já mudou desde então.' : '.'}`
            : 'Ordem calculada pela API com o índice Si: validade próxima, excesso de stock e margem.'}
        </p>
        <Table tall caption="Ordem do menu" rows={items} rowKey={(d) => d.dish_id} columns={[
          ['Posição', (d) => d.priority, 'num'], ['Prato', (d) => d.name],
          ['Estado', (d) => (d.available
            ? <Tag tone="good">Disponível</Tag> : <Tag tone="critical">Indisponível</Tag>)],
          ['Destaque', (d) => TYPE[d.recommendation_type] ?? 'Normal'],
          ['Doses possíveis', (d) => num(d.available_servings), 'num'],
          ['Pontuação', (d) => (d.score === null ? '—' : num(d.score, 2)), 'num'],
          ['Motivos', (d) => d.reasons.map((r) => reasonText(r, names)).join(', ') || '—'],
        ]} />
      </>
    )}</Loaded>
  )
}
