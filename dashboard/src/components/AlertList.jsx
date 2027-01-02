import { api } from '../lib/api.js'
import { time } from '../lib/format.js'
import { useAction } from '../lib/hooks.js'
import { alertType, SEVERITY } from '../lib/labels.js'
import { Failure, Tag } from './ui.jsx'

export default function AlertList({ alerts, onChange }) {
  return <ul className="alerts">{alerts.map((a) => <Item key={a.alert_id} alert={a} onChange={onChange} />)}</ul>
}

function Item({ alert, onChange }) {
  const ack = useAction(async () => {
    await api(`/alerts/${alert.alert_id}/ack`, { method: 'POST' })
    await onChange()
  })
  const { tone, label } = SEVERITY[alert.severity]
  return (
    <li>
      <Tag tone={tone}>{label}</Tag>
      <div>
        <p><b>{alertType(alert.type)}</b>{alert.source === 'ai' && <span className="muted"> · IA</span>}</p>
        <p className="muted">{alert.reason}</p>
        <Failure error={ack.error} />
      </div>
      {alert.resolved_at ? <span className="muted small-text">Resolvido às {time(alert.resolved_at)}</span>
        : alert.acknowledged_at ? <span className="muted small-text">Confirmado às {time(alert.acknowledged_at)}</span>
          : <button className="button small" disabled={ack.busy} onClick={ack.run}
            aria-label={`Confirmar: ${alert.reason}`}>Confirmar</button>}
    </li>
  )
}
