import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createSession } from '../src/lib/session.js'

const reply = (status, body) => ({ ok: status < 400, status, json: async () => body })
const tokens = (n, role = 'manager') => ({
  access_token: `a${n}`, refresh_token: `r${n}`, expires_in: 3600, employee: { name: 'Ana', role },
})
function memory() {
  const data = new Map()
  return {
    getItem: (k) => data.get(k) ?? null, setItem: (k, v) => data.set(k, v), removeItem: (k) => data.delete(k),
  }
}
function setup(handler, storage = memory()) {
  const calls = []
  const clock = { now: 0 }
  const fetch = async (url, options) => {
    const path = url.split('smartrest')[1]
    calls.push(path)
    return handler(path, JSON.parse(options.body))
  }
  return { calls, clock, storage, session: createSession({ base: '', storage, fetch, now: () => clock.now }) }
}

test('várias chamadas ao mesmo tempo renovam o token uma só vez', async () => {
  const { session, clock, calls } = setup((path) => reply(200, tokens(path.includes('refresh') ? 2 : 1)))
  await session.login('a@b.pt', 'x')
  assert.equal(await session.token(), 'a1')
  clock.now = 3_590_000
  assert.deepEqual(await Promise.all([session.token(), session.token(), session.renew('a1')]), ['a2', 'a2', 'a2'])
  assert.equal(calls.filter((c) => c === '/auth/refresh').length, 1)
})

test('usa os tokens que outro separador já renovou', async () => {
  const first = setup((path) => reply(200, tokens(path.includes('refresh') ? 2 : 1)))
  await first.session.login('a@b.pt', 'x')
  const second = setup(() => reply(401, {}), first.storage)
  await first.session.renew('a1')
  assert.equal(await second.session.renew('a1'), 'a2')
  assert.deepEqual(second.calls, [])
})

test('um refresh recusado termina a sessão, uma falha do servidor não', async () => {
  let status = 503
  const { session } = setup((path) => (path.includes('refresh') ? reply(status, {}) : reply(200, tokens(1))))
  await session.login('a@b.pt', 'x')
  await assert.rejects(session.renew('a1'))
  assert.ok(session.get())
  status = 401
  await assert.rejects(session.renew('a1'), { code: 'signed_out' })
  assert.equal(session.get(), null)
})

test('um empregado não entra e a sessão dele é terminada na API', async () => {
  const { session, calls } = setup(() => reply(200, tokens(1, 'waiter')))
  await assert.rejects(session.login('a@b.pt', 'x'), { code: 'not_manager' })
  assert.equal(session.get(), null)
  assert.deepEqual(calls, ['/auth/login', '/auth/logout'])
})
