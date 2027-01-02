export const ORDER_STATUS = {
  pending: 'Por confirmar', confirmed: 'Confirmado', preparing: 'Em preparação', ready: 'Pronto',
  delivered: 'Entregue', paid: 'Pago', cancelled: 'Cancelado',
}
export const TABLE_STATUS = { free: 'Livre', occupied: 'Ocupada', reserved: 'Reservada' }
export const SEVERITY = {
  critical: { label: 'Crítico', tone: 'critical' },
  warning: { label: 'Aviso', tone: 'warning' },
  info: { label: 'Informação', tone: 'neutral' },
}
export const FRIDGE_STATUS = {
  normal: { label: 'Normal', tone: 'good' },
  warning: { label: 'Acima do ideal', tone: 'warning' },
  critical: { label: 'Crítico', tone: 'critical' },
}
export const ANOMALY = { door_open: 'Porta aberta', compressor_failure: 'Avaria do compressor' }
export const MOVE_KIND = { order: 'Pedido', cancel: 'Cancelamento', waste: 'Desperdício', receive: 'Entrega' }
export const DISCARD_REASON = {
  expired: 'Fora de validade', thermal: 'Falha de temperatura', damaged: 'Danificado', other: 'Outro motivo',
}
const ALERT_TYPE = {
  expired: 'Fora de validade', expiring: 'Validade próxima', stockout: 'Sem stock', low_stock: 'Stock baixo',
  forecast_shortage: 'Stock abaixo da procura', excess_stock: 'Stock em excesso', temperature_high: 'Temperatura alta',
  temperature_critical: 'Temperatura crítica', door_open: 'Porta aberta', thermal_quarantine: 'Quarentena térmica',
  purchase_needed: 'Compra necessária',
}
/** A IA pode criar tipos novos: nesse caso mostra-se o nome que ela deu. */
export const alertType = (type) => ALERT_TYPE[type] ?? type.replaceAll('_', ' ').replace(/^./, (c) => c.toUpperCase())

const REASON = {
  out_of_stock: 'sem stock', expiring: 'validade próxima', thermal_quarantine: 'quarentena térmica',
  disabled: 'prato desativado',
}
/** "expiring:ING092" passa a "validade próxima: Tomate". */
export function reasonText(reason, names) {
  const [kind, target] = reason.split(':')
  const text = REASON[kind] ?? kind.replaceAll('_', ' ')
  return target ? `${text}: ${names[target] ?? target}` : text
}

/** Estado de um lote, do mais grave para o menos grave. */
export function batchState(batch, expiringDays) {
  if (batch.thermal_status !== 'ok') return { key: 'quarantined', label: 'Em quarentena', tone: 'critical' }
  if (batch.days_left < 0) return { key: 'expired', label: 'Fora de validade', tone: 'serious' }
  if (batch.days_left <= expiringDays) return { key: 'expiring', label: 'Validade próxima', tone: 'warning' }
  return { key: 'ok', label: 'Em boas condições', tone: 'neutral' }
}
