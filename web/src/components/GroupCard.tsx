import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, rupees, type Group } from '../lib/api'
import { Icon } from './Icon'

export function GroupCard({ initial, live = false }: { initial: Group; live?: boolean }) {
  const [current, setCurrent] = useState(initial)
  const [copied, setCopied] = useState(false)
  const [error, setError] = useState('')
  const path = `/group/${encodeURIComponent(initial.share_code)}`
  const shareUrl = `${window.location.origin}${path}`
  const group = live ? current : initial
  const refresh = live && (group.status === 'OPEN' || (
    group.status === 'ORDERED' && group.order_status !== 'DELIVERED' && group.order_status !== 'CANCELLED'
  ))
  useEffect(() => {
    if (!refresh) return
    const controller = new AbortController()
    const update = async () => {
      try {
        const next = await api<Group>(`/api/groups/${encodeURIComponent(initial.share_code)}`, { signal: controller.signal })
        if (controller.signal.aborted) return
        setCurrent(next)
        setError('')
      } catch (e) {
        if (!controller.signal.aborted) setError((e as Error).message)
      }
    }
    void update()
    const timer = setInterval(() => void update(), 4000)
    return () => { clearInterval(timer); controller.abort() }
  }, [refresh, initial])

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(shareUrl)
      setCopied(true)
    } catch {
      setError('Could not copy the link. You can open the shared cart and copy its address.')
    }
  }

  return (
    <div className="card chat-group">
      <strong>{group.restaurant_name} shared cart</strong>
      {live && (
        <>
          <p className="tiny muted">{group.order_status || group.status}{group.is_host ? ' · you are the host' : ''}</p>
          <ul className="lines">
            {group.items.map((item) => (
              <li key={item.item_id}>
                <span className="grow">{item.member_name}: {item.name} × {item.qty}</span>
                <span>{rupees(item.line_total)}</span>
              </li>
            ))}
          </ul>
          <p className="small">Items subtotal: <b>{rupees(group.total)}</b></p>
        </>
      )}
      <div className="row gap wrap small">
        <Link to={path}>Open shared cart</Link>
        {group.status === 'OPEN' && <button type="button" className="ghost small" onClick={() => void copy()}>
          <Icon name={copied ? 'check' : 'link'} size={16} /> {copied ? 'Copied' : 'Copy invite'}
        </button>}
      </div>
      {error && <p className="error tiny" role="status">{error}</p>}
    </div>
  )
}
