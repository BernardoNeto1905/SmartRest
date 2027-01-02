// Sessão do gestor: guarda os tokens e renova-os antes de expirarem.
const KEY = 'smartrest.dashboard.session'
const MARGIN_MS = 60_000

export class ApiError extends Error {
  constructor(status, code, message) {
    super(message)
    this.status = status
    this.code = code
  }
}

const MESSAGES = {
  401: 'O email ou a palavra-passe estão errados.',
  429: 'Demasiadas tentativas. Espera 5 minutos e volta a tentar.',
}

export async function readError(response) {
  const body = await response.json().catch(() => ({}))
  const message = typeof body.message === 'string' ? body.message : `A API respondeu com o erro ${response.status}.`
  return new ApiError(response.status, body.error, message)
}

/**
 * `storage` tem de ser partilhado entre separadores, porque cada refresh_token só serve uma vez.
 * `lock` garante que só um deles o usa de cada vez.
 */
export function createSession({ base, storage, fetch, now = Date.now, lock = (work) => work() }) {
  const listeners = new Set()
  const url = (path) => `${base}/api/v1/restaurants/smartrest${path}`
  let raw = storage.getItem(KEY)
  let current = parse(raw)
  let pending = null

  function parse(text) {
    try { return JSON.parse(text) } catch { return null }
  }

  // Outro separador pode ter renovado ou terminado a sessão.
  function read() {
    const text = storage.getItem(KEY)
    if (text !== raw) {
      raw = text
      current = parse(text)
    }
    return current
  }

  function save(next) {
    raw = next && JSON.stringify(next)
    current = next
    if (next) storage.setItem(KEY, raw)
    else storage.removeItem(KEY)
    listeners.forEach((fn) => fn())
  }

  const post = (path, body, headers = {}) => fetch(url(path), {
    method: 'POST', headers: { 'Content-Type': 'application/json', ...headers }, body: JSON.stringify(body ?? {}),
  })

  const fromTokens = (body) => ({
    access: body.access_token, refresh: body.refresh_token,
    expiresAt: now() + body.expires_in * 1000, employee: body.employee,
  })

  function renew(staleAccess) {
    pending ??= lock(async () => {
      const session = read()
      if (!session) throw new ApiError(401, 'signed_out', 'A sessão terminou.')
      if (session.access !== staleAccess) return session.access
      const response = await post('/auth/refresh', { refresh_token: session.refresh })
      if (response.status === 401) {
        save(null)
        throw new ApiError(401, 'signed_out', 'A sessão terminou. Volta a entrar.')
      }
      if (!response.ok) throw await readError(response)
      save(fromTokens(await response.json()))
      return current.access
    }).finally(() => { pending = null })
    return pending
  }

  return {
    get: read,
    subscribe(fn) {
      listeners.add(fn)
      return () => listeners.delete(fn)
    },
    /** Chamado quando outro separador muda a sessão. */
    sync() {
      read()
      listeners.forEach((fn) => fn())
    },
    clear: () => save(null),
    renew,

    async token() {
      const session = read()
      if (!session) throw new ApiError(401, 'signed_out', 'A sessão terminou.')
      return session.expiresAt - now() > MARGIN_MS ? session.access : renew(session.access)
    },

    async login(email, password) {
      const response = await post('/auth/login', { email, password })
      if (!response.ok) {
        const error = await readError(response)
        throw new ApiError(error.status, error.code, MESSAGES[error.status] ?? error.message)
      }
      const next = fromTokens(await response.json())
      if (next.employee.role !== 'manager') {
        await post('/auth/logout', null, { Authorization: `Bearer ${next.access}` }).catch(() => {})
        throw new ApiError(403, 'not_manager', 'Esta aplicação é só para gestores.')
      }
      save(next)
    },

    async logout() {
      const access = read()?.access
      save(null)
      if (access) await post('/auth/logout', null, { Authorization: `Bearer ${access}` }).catch(() => {})
    },
  }
}
