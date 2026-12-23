import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { Icon } from '../components/Icon'
import { OrderTracker } from '../components/OrderTracker'
import { PreviewCard } from '../components/PreviewCard'
import { api, rupees, type Dish, type Group, type Order, type Preview, type Restaurant } from '../lib/api'
import { useAuth } from '../lib/auth'

/** Bonus: group orders. The host opens a shared cart; friends add items from the shared link, each checked
 *  against their OWN diet/allergens; only the host can preview and place, via the same confirmation flow. */
export function GroupStartPage() {
  const [q, setQ] = useState('')
  const [results, setResults] = useState<Restaurant[]>([])
  const [searching, setSearching] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const nav = useNavigate()

  const search = useCallback(async (query: string) => {
    setError(null)
    try {
      const r = await api<{ restaurants: Restaurant[] }>(`/api/restaurants?q=${encodeURIComponent(query)}&limit=12`)
      setResults(r.restaurants)
    } catch (e) {
      setResults([])
      setError((e as Error).message)
    } finally {
      setSearching(false)
    }
  }, [])
  useEffect(() => {
    void search('')
  }, [search])

  const start = async (id: string) => {
    try {
      const g = await api<Group>('/api/groups', { method: 'POST', json: { restaurant_id: id } })
      nav(`/group/${g.share_code}`)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <div className="page">
      <h1>
        Start a <em>group order</em>
      </h1>
      <p className="muted">Pick a restaurant, then share the link. Everyone adds their own food.</p>
      <form
        className="row gap search"
        onSubmit={(e) => {
          e.preventDefault()
          setSearching(true)
          void search(q)
        }}
      >
        <input
          type="search"
          name="search"
          aria-label="Restaurant or cuisine"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search restaurants or cuisine…"
        />
        <button disabled={searching}>{searching ? 'Searching…' : 'Search'}</button>
      </form>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {!searching && !error && !results.length && <p role="status">No matches. Try another restaurant or cuisine.</p>}
      <div className="grid">
        {results.map((r) => (
          <div key={r.restaurant_id} className="card restaurant">
            <div className="row between small">
              <span>{r.cuisine}</span>
              <span className="badge">★ {r.rating}</span>
            </div>
            <h2>{r.name}</h2>
            <div className="row gap muted small">
              <Icon name="clock" size={16} />
              {r.eta_minutes} min · {r.distance_km} km
            </div>
            <button
              className="small ghost"
              onClick={() => void start(r.restaurant_id)}
              disabled={!r.is_open || searching}
            >
              {r.is_open ? 'Start group cart' : 'Closed'} <Icon name="arrow" size={16} />
            </button>
          </div>
        ))}
      </div>
    </div>
  )
}

export function GroupPage() {
  const { code = '' } = useParams()
  const { user } = useAuth()
  const [group, setGroup] = useState<Group | null>(null)
  const [menu, setMenu] = useState<Dish[]>([])
  const [hidden, setHidden] = useState(0)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [order, setOrder] = useState<Order | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)

  const load = useCallback(async () => {
    try {
      const g = await api<Group>(`/api/groups/${code}`)
      setGroup(g)
      setPreview((current) => {
        if (!current || g.status !== 'OPEN' || g.items.length !== current.items.length) return null
        const changed = g.items.some((item, index) => {
          const line = current.items[index]
          return (
            item.dish_id !== line.dish_id ||
            item.qty !== line.qty ||
            item.member_name !== line.member_name ||
            item.line_total !== line.line_total
          )
        })
        return changed ? null : current
      })
      return g
    } catch (e) {
      setError((e as Error).message)
    }
  }, [code])

  useEffect(() => {
    void load()
      .then(async (g) => {
        if (!g) return
        const m = await api<{ dishes: Dish[]; hidden_unsafe_count: number }>(`/api/restaurants/${g.restaurant_id}/menu`)
        setMenu(m.dishes)
        setHidden(m.hidden_unsafe_count)
      })
      .catch((e: Error) => setError(e.message))
    const t = setInterval(() => void load(), 4000) // friends' additions show up live
    return () => clearInterval(t)
  }, [load])

  const act = async (fn: () => Promise<unknown>) => {
    setError(null)
    try {
      await fn()
    } catch (e) {
      setError((e as Error).message)
    }
  }
  const add = (dish: Dish) =>
    act(async () => {
      setGroup(
        await api<Group>(`/api/groups/${code}/items`, { method: 'POST', json: { dish_id: dish.dish_id, qty: 1 } }),
      )
      setPreview(null)
    })
  const remove = (itemId: number) =>
    act(async () => {
      setGroup(await api<Group>(`/api/groups/${code}/items/${itemId}`, { method: 'DELETE' }))
      setPreview(null)
    })
  const doPreview = () =>
    act(async () => setPreview(await api<Preview>(`/api/groups/${code}/preview`, { method: 'POST' })))
  const place = () =>
    act(async () => {
      if (!preview) return
      if (
        preview.requires_explicit_ack &&
        !window.confirm(`Confirm ${rupees(preview.total)} and place this group order?`)
      )
        return
      const o = await api<Order>('/api/orders', {
        method: 'POST',
        json: {
          confirmation_id: preview.confirmation_id,
          acknowledge_total: preview.requires_explicit_ack ? preview.total : undefined,
        },
      })
      setOrder(o)
      setPreview(null)
      void load()
    })

  if (!group) return <div className="page">{error ? <div className="error">{error}</div> : 'Loading…'}</div>
  const isHost = user?.id === group.host_user_id
  const link = `${window.location.origin}/group/${group.share_code}`

  return (
    <div className="page">
      <div className="row between wrap">
        <div>
          <h1>{group.restaurant_name}</h1>
          <div className="muted small">
            Status: {group.status} {isHost ? '· you are the host' : ''}
          </div>
        </div>
        <button
          className="ghost"
          onClick={() =>
            void act(async () => {
              await navigator.clipboard.writeText(link)
              setCopied(true)
            })
          }
        >
          <Icon name={copied ? 'check' : 'link'} />
          {copied ? 'Link copied' : 'Copy invite link'}
        </button>
      </div>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      <div className="group-layout">
        <section>
          <h2>Menu for you</h2>
          {hidden > 0 && <p className="muted small">{hidden} dishes hidden because they don't fit your profile.</p>}
          <div className="grid">
            {menu.map((d) => (
              <div key={d.dish_id} className="card dish">
                <div className="row gap">
                  <span className={`dot ${d.veg_type}`} role="img" aria-label={d.veg_type} />
                  <strong className="grow">{d.name}</strong>
                  <span>{rupees(d.price)}</span>
                </div>
                <div className="tiny muted">
                  Spice {d.spice_level}/5 · ★ {d.rating} {d.allergens.length ? `· ${d.allergens.join(', ')}` : ''}
                </div>
                <button className="small" disabled={group.status !== 'OPEN'} onClick={() => void add(d)}>
                  <Icon name="plus" size={16} /> Add
                </button>
              </div>
            ))}
          </div>
        </section>
        <aside className="panel" aria-live="polite">
          <h2 className="row gap">
            <Icon name="bag" /> Shared cart
          </h2>
          {!group.items.length && <p className="muted small">Add a dish or invite friends to get started.</p>}
          <ul className="lines">
            {group.items.map((i) => (
              <li key={i.item_id}>
                <span className="grow">
                  <span className="muted">{i.member_name}: </span>
                  {i.name} × {i.qty}
                </span>
                <span>{rupees(i.line_total)}</span>
                {(isHost || i.user_id === user?.id) && group.status === 'OPEN' && (
                  <button
                    className="icon"
                    aria-label={`Remove ${i.name} for ${i.member_name}`}
                    onClick={() => {
                      if (window.confirm(`Remove ${i.name} for ${i.member_name}?`)) void remove(i.item_id)
                    }}
                  >
                    <Icon name="close" size={16} />
                  </button>
                )}
              </li>
            ))}
          </ul>
          <div className="row between total">
            <span>Total</span>
            <strong>{rupees(group.total)}</strong>
          </div>
          {isHost && group.status === 'OPEN' && group.items.length > 0 && !preview && (
            <button onClick={() => void doPreview()}>Preview order</button>
          )}
          {preview && (
            <PreviewCard
              key={preview.confirmation_id}
              preview={preview}
              active
              onConfirm={() => void place()}
              onReject={() => setPreview(null)}
              onRefresh={doPreview}
            />
          )}
          {order && <OrderTracker initial={order} />}
          {!isHost && <p className="tiny muted">The host reviews and places the order.</p>}
        </aside>
      </div>
      <Link to="/">← Back to Genie</Link>
    </div>
  )
}
