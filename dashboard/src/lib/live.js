// Ligação em tempo real. Uma só por separador, partilhada por todas as páginas.
const HIDDEN_MS = 60_000
const STABLE_MS = 10_000

/** Espera antes de voltar a ligar: 1, 2, 4... até 30 segundos. */
export const backoff = (attempt) => Math.min(30_000, 1000 * 2 ** attempt)

export function createLive({ base, session, WebSocketImpl = WebSocket, doc = document }) {
  const handlers = new Set()
  const watchers = new Set()
  let status = 'connecting'
  let socket = null
  let attempt = 0
  let retry, hide, stable
  let running = false
  let generation = 0

  function setStatus(next) {
    if (next === status) return
    status = next
    watchers.forEach((fn) => fn())
  }

  async function open() {
    const mine = ++generation
    clearTimeout(retry)
    setStatus('connecting')
    let token
    try {
      token = await session.token()
    } catch {
      if (mine === generation && session.get()) again()
      return
    }
    if (mine !== generation || !running) return
    const ws = new WebSocketImpl(`${base.replace(/^http/, 'ws')}/ws?key=${encodeURIComponent(token)}`)
    socket = ws
    ws.onmessage = (message) => {
      if (mine !== generation) return
      const event = JSON.parse(message.data)
      if (event.type === 'connected') {
        setStatus('live')
        stable = setTimeout(() => { attempt = 0 }, STABLE_MS)
      }
      // "connected" também chega às páginas: o que mudou sem ligação não é repetido, por isso releem tudo.
      handlers.forEach((fn) => fn(event))
    }
    ws.onclose = (event) => {
      if (mine !== generation) return
      clearTimeout(stable)
      if (event.code === 4401) session.clear()
      else again()
    }
  }

  function again() {
    setStatus('offline')
    retry = setTimeout(open, backoff(attempt++))
  }

  function close(next) {
    generation++
    clearTimeout(retry)
    clearTimeout(stable)
    socket?.close()
    socket = null
    setStatus(next)
  }

  // O simulador da API trabalha enquanto houver alguém ligado e gasta o limite diário do plano grátis.
  function onVisibility() {
    clearTimeout(hide)
    if (doc.hidden) hide = setTimeout(() => close('paused'), HIDDEN_MS)
    else if (status === 'paused') open()
  }

  return {
    start() {
      running = true
      attempt = 0
      doc.addEventListener('visibilitychange', onVisibility)
      open()
    },
    stop() {
      running = false
      clearTimeout(hide)
      doc.removeEventListener('visibilitychange', onVisibility)
      close('connecting')
    },
    on(fn) {
      handlers.add(fn)
      return () => handlers.delete(fn)
    },
    watch(fn) {
      watchers.add(fn)
      return () => watchers.delete(fn)
    },
    status: () => status,
  }
}
