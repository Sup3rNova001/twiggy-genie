import { useEffect, useState } from 'react'
import { api, ApiError, rupees, streamOrder, type Order } from '../lib/api'

const LABEL: Record<string, string> = {
  PLACED: 'Placed',
  ACCEPTED: 'Accepted',
  PREPARING: 'Preparing',
  OUT_FOR_DELIVERY: 'Out for delivery',
  DELIVERED: 'Delivered',
  CANCELLED: 'Cancelled',
}

/** Live order status pushed over SSE (G3). */
export function OrderTracker({ initial }: { initial: Order }) {
  const [order, setOrder] = useState<Order>(initial)
  const [error, setError] = useState<string | null>(null)
  const [connectionError, setConnectionError] = useState<string | null>(null)
  const finished = ['DELIVERED', 'CANCELLED'].includes(order.status)

  useEffect(() => {
    if (finished) return
    const controller = new AbortController()
    let retry: number | undefined
    const listen = async () => {
      try {
        for await (const update of streamOrder(initial.order_id, controller.signal)) {
          if (controller.signal.aborted) return
          setConnectionError(null)
          setOrder(update)
          if (['DELIVERED', 'CANCELLED'].includes(update.status)) return
        }
      } catch (err) {
        if (controller.signal.aborted) return
        if (err instanceof ApiError && err.status < 500) {
          setConnectionError(`Tracking unavailable: ${err.message}`)
          return
        }
      }
      if (controller.signal.aborted) return
      setConnectionError('Live updates interrupted. Reconnecting…')
      retry = window.setTimeout(listen, 3000)
    }
    void listen()
    return () => {
      controller.abort()
      window.clearTimeout(retry)
    }
  }, [initial.order_id, finished])

  const cancel = async () => {
    if (!window.confirm(`Cancel your order from ${order.restaurant_name}?`)) return
    try {
      setOrder(await api<Order>(`/api/orders/${order.order_id}/cancel`, { method: 'POST' }))
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <div className="tracker" aria-live="polite">
      <div className="row between wrap">
        <strong>
          {order.order_id} · {order.restaurant_name}
        </strong>
        <span className={`badge ${order.status.toLowerCase()}`}>{LABEL[order.status] ?? order.status}</span>
      </div>
      <ol className="steps">
        {order.timeline.map((t) => (
          <li key={t.status} className={t.reached ? 'reached' : ''}>
            {LABEL[t.status] ?? t.status}
          </li>
        ))}
      </ol>
      <div className="muted small">
        {rupees(order.total)} ·{' '}
        {order.status === 'DELIVERED' ? 'Enjoy your meal!' : order.status === 'CANCELLED' ? 'Cancelled' : `~${order.minutes_remaining} min remaining`}
      </div>
      {order.cancellable && (
        <button className="ghost small" onClick={cancel}>
          Cancel order
        </button>
      )}
      {error && <div className="error small">{error}</div>}
      {!finished && connectionError && <div className="warn small">{connectionError}</div>}
    </div>
  )
}
