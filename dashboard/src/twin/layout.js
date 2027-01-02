export const SHELVES = 5

/**
 * Reparte os lotes pelas prateleiras, de cima para baixo e da esquerda para a direita. A API já
 * os envia por validade, por isso os que expiram primeiro ficam em cima.
 * Devolve posições relativas: `x` de 0 a 1 na largura, `shelf` a contar de cima.
 */
export function shelve(batches, shelves = SHELVES) {
  const perShelf = Math.max(6, Math.ceil(batches.length / shelves))
  return batches.map((batch, i) => ({
    batch, shelf: Math.floor(i / perShelf), x: ((i % perShelf) + 0.5) / perShelf, width: 1 / perShelf,
  }))
}

/** Altura de um lote: o que resta face ao stock objetivo do ingrediente, entre 25% e 100%. */
export const fill = (batch, target) => (target ? Math.min(1, Math.max(0.25, batch.quantity_remaining / target)) : 0.6)

const COLD = [0x5b, 0xa8, 0xff]
const WARM = [0xfb, 0xb3, 0x15]
const HOT = [0xdc, 0x3c, 0x3d]
const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t))

/** Azul à temperatura alvo, amarelo no limite de aviso, vermelho no limite crítico. */
export function temperatureColor({ temperature_c: t, target_c: target, warn_c: warn, critical_c: critical }) {
  const rgb = t <= warn
    ? mix(COLD, WARM, Math.max(0, (t - target) / (warn - target)))
    : mix(WARM, HOT, Math.min(1, (t - warn) / (critical - warn)))
  return `#${rgb.map((v) => v.toString(16).padStart(2, '0')).join('')}`
}

/** Junta as leituras novas às já lidas, sem repetir e sem crescer sempre. */
export function mergeReadings(old, more, limit = 300) {
  const last = old.at(-1)?.recorded_at ?? ''
  const fresh = more.filter((r) => r.recorded_at > last)
  return fresh.length ? [...old, ...fresh].slice(-limit) : old
}
