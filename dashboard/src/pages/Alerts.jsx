import { useState } from 'react'
import AlertList from '../components/AlertList.jsx'
import { Choice, Loaded, PageHead, Panel } from '../components/ui.jsx'
import { plural } from '../lib/format.js'
import { useApi } from '../lib/hooks.js'
import { alertType } from '../lib/labels.js'

export default function Alerts() {
  const [state, setState] = useState('open')
  const [type, setType] = useState('')
  const alerts = useApi(`/alerts?active=${state !== 'resolved'}`, ['alert'])
  return (
    <>
      <PageHead title="Alertas">
        <Choice label="Estado" value={state} onChange={(next) => { setState(next); setType('') }}
          options={[['open', 'Por confirmar'], ['active', 'Todos os ativos'], ['resolved', 'Resolvidos']]} />
      </PageHead>
      <Loaded source={alerts}>{({ items }) => {
        // Com active=false a API devolve também os que ainda estão ativos.
        const inState = items.filter((a) => (state === 'resolved' ? a.resolved_at : state === 'active' || !a.acknowledged_at))
        const types = [...new Set(inState.map((a) => a.type))].sort((a, b) => alertType(a).localeCompare(alertType(b), 'pt'))
        const shown = inState.filter((a) => !type || a.type === type)
        return (
          <Panel title={plural(shown.length, 'alerta', 'alertas')} actions={types.length > 1 && (
            <select aria-label="Tipo de alerta" value={type} onChange={(e) => setType(e.target.value)}>
              <option value="">Todos os tipos</option>
              {types.map((t) => <option key={t} value={t}>{alertType(t)}</option>)}
            </select>)}>
            {shown.length ? <AlertList alerts={shown} onChange={alerts.reload} /> : <p className="empty">Não há alertas aqui.</p>}
          </Panel>
        )
      }}</Loaded>
    </>
  )
}
