import { useState } from 'react'
import { api } from '../lib/api.js'
import { amount, eur } from '../lib/format.js'
import { useAction } from '../lib/hooks.js'
import { DISCARD_REASON } from '../lib/labels.js'
import { Dialog, Failure } from './ui.jsx'

const suggested = (batch) => (batch.thermal_status !== 'ok' ? 'thermal' : batch.days_left < 0 ? 'expired' : '')

/** Deita fora o que resta de um lote. Não se pode desfazer, por isso pede confirmação. */
export default function Discard({ batch, onClose, onDone }) {
  const [reason, setReason] = useState(suggested(batch))
  const discard = useAction(async () => {
    await api(`/inventory/batches/${encodeURIComponent(batch.batch_id)}/discard`, { method: 'POST', body: { reason } })
    onDone()
    onClose()
  })
  return (
    <Dialog title="Registar desperdício" onClose={onClose}>
      <form onSubmit={(event) => { event.preventDefault(); discard.run() }}>
        <p>
          Vais retirar do stock <b>{amount(batch.quantity_remaining, batch.unit)} de {batch.name}</b>, no valor
          de {eur(batch.quantity_remaining * batch.unit_cost_eur)}. Não é possível desfazer.
        </p>
        <label>Motivo
          <select required value={reason} onChange={(e) => setReason(e.target.value)}>
            <option value="" disabled>Escolhe um motivo</option>
            {Object.entries(DISCARD_REASON).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
          </select>
        </label>
        <Failure error={discard.error} />
        <div className="dialog-actions">
          <button type="button" className="button" onClick={onClose}>Cancelar</button>
          <button className="button danger" disabled={discard.busy}>Registar desperdício</button>
        </div>
      </form>
    </Dialog>
  )
}
