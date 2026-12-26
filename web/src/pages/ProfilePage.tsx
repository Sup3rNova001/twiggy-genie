import { useState, type FormEvent } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { ALLERGENS, api, API_URL, CITIES, DIETS, DIET_LABELS, getToken, type Profile } from '../lib/api'
import { Icon } from '../components/Icon'
import { useAuth } from '../lib/auth'

export function ProfilePage() {
  const { user, refresh } = useAuth()
  const [p, setP] = useState<Profile | null>(user?.profile ?? null)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [showToken, setShowToken] = useState(false)
  const [saving, setSaving] = useState(false)
  const [located, setLocated] = useState(false)
  const { state } = useLocation()
  const from = typeof state?.from === 'string' && state.from.startsWith('/group/') ? state.from : '/'

  if (!p || !user) return null

  const set = <K extends keyof Profile>(k: K, v: Profile[K]) => {
    setSaved(false)
    setP({ ...p, [k]: v })
  }
  const toggleAllergen = (a: string) =>
    set('allergens', p.allergens.includes(a) ? p.allergens.filter((x) => x !== a) : [...p.allergens, a])

  const resetLocation = p.city !== user?.profile.city && !located
  const locate = () => {
    if (!navigator.geolocation) return setError('Location is unavailable. Use your city centre instead.')
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setLocated(true)
        setSaved(false)
        setError(null)
        setP((current) => current && { ...current, lat: pos.coords.latitude, lng: pos.coords.longitude })
      },
      () => setError('Could not get your location. Check browser permissions and try again.'),
    )
  }

  const save = async (e: FormEvent) => {
    e.preventDefault()
    setSaving(true)
    setError(null)
    try {
      const profile = resetLocation ? { ...p, lat: undefined, lng: undefined } : p
      const updated = await api<Profile>('/api/profile', { method: 'PUT', json: profile })
      await refresh()
      setP(updated)
      setLocated(false)
      setSaved(true)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <form className="page profile" onSubmit={save}>
      <h1>Your profile</h1>
      <p className="muted">Tell Genie where to deliver and what to leave off your plate.</p>
      <fieldset className="profile-grid" disabled={saving}>
        <section className="card">
          <h2 className="row gap">
            <Icon name="pin" />
            Delivery
          </h2>
          <label>
            City
            <select
              name="city"
              autoComplete="address-level2"
              value={p.city}
              onChange={(e) => {
                const city = e.target.value
                setLocated(false)
                setSaved(false)
                setP({
                  ...p,
                  city,
                  lat: user.profile.lat,
                  lng: user.profile.lng,
                  address_text: city === user.profile.city ? user.profile.address_text : `${city} city centre`,
                })
              }}
            >
              {CITIES.map((c) => (
                <option key={c}>{c}</option>
              ))}
            </select>
          </label>
          <label>
            Delivery address
            <textarea
              required
              maxLength={500}
              name="address"
              autoComplete="street-address"
              rows={2}
              value={p.address_text}
              onChange={(e) => set('address_text', e.target.value)}
            />
          </label>
          <div className="row gap wrap small muted">
            {resetLocation ? `${p.city} city centre` : `${p.lat.toFixed(4)}, ${p.lng.toFixed(4)}`}
            <button type="button" className="ghost small" onClick={locate}>
              Use my location
            </button>
          </div>
        </section>
        <section className="card">
          <h2 className="row gap">
            <Icon name="bowl" />
            Food preferences
          </h2>
          <fieldset>
            <legend>Diet</legend>
            <div className="chips">
              {DIETS.map((d) => (
                <button
                  type="button"
                  key={d}
                  aria-pressed={p.diet === d}
                  className="chip"
                  onClick={() => set('diet', d)}
                >
                  {DIET_LABELS[d]}
                </button>
              ))}
            </div>
          </fieldset>
          <fieldset>
            <legend>Allergens to avoid</legend>
            <div className="chips">
              {ALLERGENS.map((a) => (
                <button
                  type="button"
                  key={a}
                  aria-pressed={p.allergens.includes(a)}
                  className="chip danger"
                  onClick={() => toggleAllergen(a)}
                >
                  {a.replace('_', ' ')}
                </button>
              ))}
            </div>
          </fieldset>
          <label>
            Default budget (₹)
            <input
              type="number"
              name="budget"
              inputMode="numeric"
              required
              min={50}
              max={100000}
              value={p.default_budget}
              onChange={(e) => set('default_budget', Number(e.target.value))}
            />
          </label>
        </section>
      </fieldset>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      <div className="row gap wrap" aria-live="polite">
        <button disabled={saving}>{saving ? 'Saving…' : 'Save preferences'}</button>
        {saved && <Link to={from}>Saved ✓ · {from === '/' ? 'Back to Genie' : 'Continue to group order'}</Link>}
      </div>
      <hr />
      <details open={showToken} onToggle={(e) => setShowToken((e.target as HTMLDetailsElement).open)}>
        <summary className="small">Use Twiggy from Claude / Cursor (MCP bearer token)</summary>
        <p className="tiny muted">
          MCP endpoint: <code>{API_URL || window.location.origin}/mcp</code>. Send this token as <code>Authorization: Bearer …</code>. Keep it
          secret.
        </p>
        {showToken && (
          <textarea readOnly aria-label="MCP bearer token" rows={4} value={getToken() ?? ''} className="mono tiny" />
        )}
      </details>
    </form>
  )
}
