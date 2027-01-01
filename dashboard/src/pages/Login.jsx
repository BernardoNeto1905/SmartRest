import { useState } from 'react'
import { Failure } from '../components/ui.jsx'
import { session } from '../lib/api.js'
import { useAction } from '../lib/hooks.js'

export default function Login() {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const login = useAction(() => session.login(email.trim(), password))
  return (
    <main className="login">
      <form onSubmit={(event) => { event.preventDefault(); login.run() }}>
        <div className="brand"><img src="/favicon.svg" alt="" />Smart<span>Rest</span></div>
        <h1>Gestão do restaurante</h1>
        <label>Email
          <input type="email" autoComplete="username" required autoFocus value={email}
            onChange={(e) => setEmail(e.target.value)} />
        </label>
        <label>Palavra-passe
          <input type="password" autoComplete="current-password" required value={password}
            onChange={(e) => setPassword(e.target.value)} />
        </label>
        <Failure error={login.error} />
        <button className="button primary" disabled={login.busy}>{login.busy ? 'A entrar…' : 'Entrar'}</button>
      </form>
    </main>
  )
}
