import { useState } from 'react'
import { Bars } from '../components/charts.jsx'
import SalesChart from '../components/SalesChart.jsx'
import { Choice, Loaded, PageHead, Panel, Stat, Table } from '../components/ui.jsx'
import { eur, num } from '../lib/format.js'
import { useApi } from '../lib/hooks.js'

const sum = (rows, field) => rows.reduce((total, r) => total + r[field], 0)

export default function Sales() {
  const [days, setDays] = useState(30)
  const [field, setField] = useState('revenue_eur')
  const [source, setSource] = useState('history')
  const sales = useApi(`/dashboard/sales?days=${days}`, ['order'])
  const top = useApi(`/dashboard/top-dishes?days=${days}&limit=10&source=${source}`, ['order'])
  const staff = useApi(`/dashboard/employees?days=${days}`, ['order'])
  return (
    <>
      <PageHead title="Vendas">
        <Choice label="Período" value={days} onChange={setDays}
          options={[[7, '7 dias'], [30, '30 dias'], [90, '90 dias']]} />
      </PageHead>
      <Loaded source={sales}>{(data) => (
        <>
          <div className="stats">
            <Stat label="Receita do histórico" value={eur(sum(data.history, 'revenue_eur'))} detail="Dados de demonstração" />
            <Stat label="Doses do histórico" value={num(sum(data.history, 'servings'))} detail="Dados de demonstração" />
            <Stat label="Receita dos pedidos" value={eur(sum(data.orders, 'revenue_eur'))} detail="Feitos no sistema" />
            <Stat label="Doses dos pedidos" value={num(sum(data.orders, 'servings'))} detail="Feitos no sistema" />
          </div>
          <Panel title="Vendas por dia" actions={
            <Choice label="Medida" value={field} onChange={setField}
              options={[['revenue_eur', 'Receita'], ['servings', 'Doses']]} />}>
            <SalesChart data={data} field={field} height={290} />
          </Panel>
        </>
      )}</Loaded>
      <div className="grid-2">
        <Panel title="Pratos mais vendidos" note="Doses no período" actions={
          <Choice label="Origem" value={source} onChange={setSource}
            options={[['history', 'Histórico'], ['orders', 'Pedidos']]} />}>
          <Loaded source={top} empty={(d) => !d.items.length && 'Ainda não há pedidos neste período.'}>{({ items }) => (
            <Bars format={num} color={source === 'history' ? 'var(--series-1)' : 'var(--series-2)'}
              rows={items.map((d) => ({
                key: d.dish_id, name: d.name, value: d.servings, title: `${d.category} · ${eur(d.revenue_eur)}`,
              }))} />
          )}</Loaded>
        </Panel>
        <Panel title="Funcionários" note="Só contam os pedidos feitos no sistema">
          <Loaded source={staff} empty={(d) => !d.items.length && 'Ainda não há pedidos neste período.'}>{({ items }) => (
            <Table caption="Desempenho por funcionário" rows={items} rowKey={(r) => r.employee_id ?? 0} columns={[
              ['Nome', (r) => r.name ?? 'Sem login'], ['Pedidos', (r) => num(r.orders), 'num'],
              ['Doses', (r) => num(r.servings), 'num'], ['Vendas', (r) => eur(r.revenue_eur), 'num'],
              ['Recebido', (r) => eur(r.payments_eur), 'num'],
            ]} />
          )}</Loaded>
        </Panel>
      </div>
    </>
  )
}
