import { useState, type FormEvent } from 'react'
import { Navigate } from 'react-router-dom'
import { api, ApiError, CITIES, type User } from '../lib/api'
import { useAuth } from '../lib/auth'
import { Brand, Icon } from '../components/Icon'

export function AuthPage({ from }: { from: string }) {
  const [mode, setMode] = useState<'login' | 'signup'>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [city, setCity] = useState('Bengaluru')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const { login, user, loading } = useAuth()
  if (loading) return <div className="center muted">Loading…</div>
  if (user) return <Navigate to={mode === 'signup' ? '/profile' : from} state={{ from }} replace />

  const tryDemo = async () => {
    setBusy(true)
    setError(null)
    try {
      const { token } = await api<{ token: string }>('/api/eval/token', {
        method: 'POST',
        json: { city: 'Bengaluru', diet: 'veg', allergens: ['peanut'], budget: 500 },
      })
      const demo = await api<User>('/api/me', { headers: { Authorization: `Bearer ${token}` } })
      login(token, demo)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not start a demo. Please try again.')
    } finally {
      setBusy(false)
    }
  }

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const out =
        mode === 'login'
          ? await api<{ token: string; user: User }>('/api/auth/login', { method: 'POST', json: { email, password } })
          : await api<{ token: string; user: User }>('/api/auth/signup', {
              method: 'POST',
              json: { email, password, name, profile: { city } },
            })
      login(out.token, out.user)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not reach Twiggy. Check your connection and try again.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="auth-layout">
      <div className="poster checkered">
        <Brand />
        <p>
          Your craving,
          <br />
          <em>served.</em>
        </p>
        <img className="meal" src="/noodles.svg" alt="" width="500" height="390" />
      </div>
      <form className="auth" onSubmit={submit}>
        <h1>{mode === 'login' ? 'Welcome back' : 'Join Twiggy'}</h1>
        <p className="muted">
          {mode === 'login' ? 'Log in to order food with Genie.' : 'Set your food preferences after signing up.'}
        </p>
        {mode === 'signup' && (
          <>
            <label>
              Name
              <input
                name="name"
                autoComplete="name"
                maxLength={120}
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </label>
            <label>
              City
              <select name="city" autoComplete="address-level2" value={city} onChange={(e) => setCity(e.target.value)}>
                {CITIES.map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </select>
            </label>
          </>
        )}
        <label>
          Email
          <input
            type="email"
            name="email"
            spellCheck={false}
            placeholder="you@example.com"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            autoComplete="email"
          />
        </label>
        <label>
          Password
          <input
            type="password"
            name="password"
            placeholder={mode === 'signup' ? 'At least 8 characters' : 'Enter your password'}
            required
            minLength={8}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
          />
        </label>
        {error && (
          <div className="error" role="alert">
            {error}
          </div>
        )}
        <button disabled={busy}>
          {busy ? 'Please wait…' : mode === 'login' ? 'Log in' : 'Create account'} <Icon name="arrow" />
        </button>
        {mode === 'login' && (
          <button className="ghost" type="button" disabled={busy} onClick={() => void tryDemo()}>
            Try a demo account
          </button>
        )}
        <div className="switch small">
          {mode === 'login' ? 'New to Twiggy?' : 'Already have an account?'}{' '}
          <button
            type="button"
            className="text"
            disabled={busy}
            onClick={() => {
              setError(null)
              setMode(mode === 'login' ? 'signup' : 'login')
            }}
          >
            {mode === 'login' ? 'Sign up' : 'Log in'}
          </button>
        </div>
      </form>
    </div>
  )
}
