import { Link } from 'react-router-dom'
import { DIET_LABELS, rupees, type Cart } from '../lib/api'
import { useAuth } from '../lib/auth'
import { Icon } from './Icon'

const VEG_DOT: Record<string, string> = { veg: 'dot veg', egg: 'dot egg', nonveg: 'dot nonveg' }

interface CartProps {
  cart: Cart | null
  busy: boolean
  error: string
  onRetry: () => void
  onClear: () => void
}

export function CartPanel({ cart, busy, error, onRetry, onClear }: CartProps) {
  const profile = useAuth().user?.profile
  return (
    <aside id="cart">
      <section className="panel cart" aria-live="polite">
        <h2 className="row gap">
          <Icon name="bag" /> Your cart {cart && <span className="badge">{cart.item_count}</span>}
        </h2>
        {error ? (
          <div className="error small">
            {error}{' '}
            <button className="text" onClick={onRetry}>
              Retry
            </button>
          </div>
        ) : !cart ? (
          <p className="muted">Loading cart…</p>
        ) : cart.item_count === 0 ? (
          <div className="cart-empty">
            <svg
              aria-hidden="true"
              width="114"
              height="96"
              viewBox="0 0 114 96"
              fill="none"
              stroke="#633d27"
              strokeWidth="2.5"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <ellipse cx="58" cy="84" rx="42" ry="6" fill="#f5e7d7" stroke="none" />
              <path d="M24 29h58l7 52-57 4-13-6Z" fill="#e99b57" />
              <path d="M35 29h47l7 52-57 4Z" fill="#ffdc9e" />
              <path d="M45 37C38 2 72 1 69 37M49 53v4m21-4v4m-14 3q4 5 8 0" />
              <path
                d="M9 31V17m-6 7h12m76-8q1 10 10 11-9 1-10 11-1-10-9-11 8-1 9-11Z"
                stroke="#d45829"
                fill="#ffc052"
              />
            </svg>
            <strong>Nothing in here yet</strong>
            <p className="muted small">Ask Genie to add a dish and it’ll appear here.</p>
          </div>
        ) : (
          <>
            <div className="muted small">{cart.restaurant_name}</div>
            <ul className="lines">
              {cart.items.map((i) => (
                <li key={i.dish_id}>
                  <span className={VEG_DOT[i.veg_type] ?? 'dot'} role="img" aria-label={i.veg_type} />
                  <span className="grow">
                    {i.name} <span className="muted">× {i.qty}</span>
                    <div className="tiny muted">
                      Spice {i.spice_level}/5 ·{' '}
                      {i.allergens.length ? `contains ${i.allergens.join(', ')}` : 'no listed allergens'}
                    </div>
                  </span>
                  <span>{rupees(i.line_total)}</span>
                </li>
              ))}
            </ul>
            <div className="row between total">
              <span>Total</span>
              <strong>{rupees(cart.total)}</strong>
            </div>
            {cart.eta_minutes != null && <div className="muted small">ETA ~{cart.eta_minutes} min</div>}
            {cart.warnings.map((w) => (
              <div key={w} className="warn small">
                ⚠ {w}
              </div>
            ))}
            <button className="ghost small" disabled={busy} onClick={onClear}>
              Clear cart
            </button>
          </>
        )}
      </section>
      {profile && (
        <section className="preferences panel small">
          <div className="row between">
            <h2>Your preferences</h2>
            <Link to="/profile">Edit</Link>
          </div>
          <div className="row between">
            <span>Diet</span>
            <b>{DIET_LABELS[profile.diet]}</b>
          </div>
          <div className="row between">
            <span>Budget</span>
            <b>{rupees(profile.default_budget)}</b>
          </div>
          <div className="row between">
            <span>Allergens</span>
            <b>{profile.allergens.join(', ').replaceAll('_', ' ') || 'None set'}</b>
          </div>
        </section>
      )}
    </aside>
  )
}
