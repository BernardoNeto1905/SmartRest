import { lazy, Suspense, useEffect } from 'react'
import { NavLink, Navigate, Route, Routes } from 'react-router-dom'
import { Loading } from './components/ui.jsx'
import { session } from './lib/api.js'
import { dateLong } from './lib/format.js'
import { live, useApi, useLiveStatus, useSession } from './lib/hooks.js'
import Alerts from './pages/Alerts.jsx'
import Forecasts from './pages/Forecasts.jsx'
import Login from './pages/Login.jsx'
import Overview from './pages/Overview.jsx'
import Sales from './pages/Sales.jsx'
import Service from './pages/Service.jsx'
import Stock from './pages/Stock.jsx'

const Twin = lazy(() => import('./twin/Twin.jsx'))

const PAGES = [
  ['/', 'Resumo', Overview],
  ['/vendas', 'Vendas', Sales],
  ['/sala', 'Mesas e pedidos', Service],
  ['/stock', 'Stock e validades', Stock],
  ['/previsoes', 'Previsões', Forecasts],
  ['/alertas', 'Alertas', Alerts],
  ['/frigorificos', 'Digital twin', Twin],
]

const LIVE = {
  live: 'Em tempo real', connecting: 'A ligar…', offline: 'Sem ligação, a tentar de novo', paused: 'Em pausa',
}

export default function App() {
  const current = useSession()
  return current ? <Shell employee={current.employee} /> : <Login />
}

function Shell({ employee }) {
  const status = useLiveStatus()
  const alerts = useApi('/alerts', ['alert'])
  useEffect(() => {
    live.start()
    return live.stop
  }, [])
  const critical = alerts.data?.items.filter((a) => a.severity === 'critical' && !a.acknowledged_at).length
  return (
    <div className="shell">
      <aside className="side">
        <div className="brand"><img src="/favicon.svg" alt="" />Smart<span>Rest</span></div>
        <nav aria-label="Páginas">
          {PAGES.map(([path, label]) => (
            <NavLink key={path} to={path} end={path === '/'}>
              {label}
              {path === '/alertas' && critical > 0 && (
                <span className="count" title="Alertas críticos por confirmar">{critical}</span>
              )}
            </NavLink>
          ))}
        </nav>
        <div className="side-foot">
          <p className={`live live-${status}`} role="status">{LIVE[status]}</p>
          {alerts.data && <p>Dia do restaurante:<br />{dateLong(alerts.data.business_date)}</p>}
          <p className="who">{employee.name}</p>
          <button className="button small" onClick={() => session.logout()}>Sair</button>
        </div>
      </aside>
      <main>
        <Suspense fallback={<Loading />}>
          <Routes>
            {PAGES.map(([path, , Page]) => <Route key={path} path={path} element={<Page />} />)}
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </Suspense>
      </main>
    </div>
  )
}
