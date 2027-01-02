import { ApiError, createSession, readError } from './session.js'

export const BASE = (import.meta.env.VITE_API_URL || 'http://localhost:8787').replace(/\/+$/, '')

export const session = createSession({
  base: BASE,
  storage: localStorage,
  fetch: (...args) => fetch(...args).catch(offline),
  // Os locks só existem em HTTPS e em localhost.
  lock: (work) => (navigator.locks ? navigator.locks.request('smartrest-session', work) : work()),
})
window.addEventListener('storage', () => session.sync())

function offline(error) {
  if (error.name === 'AbortError') throw error
  throw new ApiError(0, 'offline', 'Não foi possível ligar à API. Confirma a ligação e tenta de novo.')
}

/** Pedido autenticado. Com um 401 renova os tokens e tenta mais uma vez. */
export async function api(path, { method = 'GET', body, signal } = {}) {
  const send = (token) => fetch(`${BASE}/api/v1/restaurants/smartrest${path}`, {
    method, signal,
    headers: { Authorization: `Bearer ${token}`, ...(body && { 'Content-Type': 'application/json' }) },
    body: body && JSON.stringify(body),
  }).catch(offline)
  const token = await session.token()
  let response = await send(token)
  if (response.status === 401) response = await send(await session.renew(token))
  if (!response.ok) throw await readError(response)
  return response.status === 204 ? null : response.json()
}
