import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { api, BASE, session } from './api.js'
import { createLive } from './live.js'

export const live = createLive({ base: BASE, session })

export const useSession = () => useSyncExternalStore(session.subscribe, session.get)
export const useLiveStatus = () => useSyncExternalStore(live.watch, live.status)

export function useLiveEvent(handler) {
  const latest = useRef(handler)
  useEffect(() => { latest.current = handler })
  useEffect(() => live.on((event) => latest.current(event)), [])
}

/**
 * Lê da API e volta a ler quando chega um evento de um dos tópicos ("order", "alert"...).
 * Vários eventos seguidos dão uma só leitura.
 */
export function useApi(path, topics = []) {
  const [state, setState] = useState({ path: null, data: null, error: null })
  const timer = useRef(null)
  const request = useRef(null)

  const load = useCallback(async () => {
    clearTimeout(timer.current)
    timer.current = null
    request.current?.abort()
    const mine = (request.current = new AbortController())
    try {
      const data = await api(path, { signal: mine.signal })
      if (request.current === mine) setState({ path, data, error: null })
    } catch (error) {
      if (request.current !== mine || error.name === 'AbortError') return
      // Os últimos dados continuam no ecrã, com o aviso do erro.
      setState((old) => ({ path, data: old.path === path ? old.data : null, error }))
    }
  }, [path])

  useEffect(() => {
    load()
    window.addEventListener('online', load)
    return () => {
      window.removeEventListener('online', load)
      clearTimeout(timer.current)
      timer.current = null
      request.current?.abort()
      request.current = null
    }
  }, [load])

  useLiveEvent(({ type }) => {
    if (type !== 'connected' && !topics.includes(type.split('.')[0])) return
    timer.current ??= setTimeout(load, 800)
  })

  const current = state.path === path
  return {
    data: current ? state.data : null,
    error: current ? state.error : null,
    loading: !current,
    reload: load,
  }
}

/** Ação que altera dados: impede cliques repetidos e guarda o erro para mostrar. */
export function useAction(work) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  async function run(...args) {
    if (busy) return false
    setBusy(true)
    setError(null)
    try {
      await work(...args)
      return true
    } catch (caught) {
      setError(caught)
      return false
    } finally {
      setBusy(false)
    }
  }
  return { run, busy, error }
}
