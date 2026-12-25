import { useEffect, useState } from 'react'
import { DIET_LABELS, rupees, type Preview } from '../lib/api'

export function PreviewCard({
  preview,
  active,
  historical = false,
  awaitingAmount = false,
  onConfirm,
  onReject,
  onRefresh,
}: {
  preview: Preview
  active: boolean
  historical?: boolean
  awaitingAmount?: boolean
  onConfirm: () => void
  onReject: () => void
  onRefresh: () => void
}) {
  const deadline = Date.parse(preview.expires_at)
  const [expired, setExpired] = useState(() => !Number.isFinite(deadline) || deadline <= Date.now())
  useEffect(() => {
    const delay = deadline - Date.now()
    const timer = setTimeout(() => setExpired(true), Math.max(0, delay))
    return () => clearTimeout(timer)
  }, [deadline])
  return (
    <div className={`preview ${preview.requires_explicit_ack ? 'high' : ''}`}>
      <span className="eyebrow">{preview.group_code ? 'Group order preview' : 'Order preview'}</span>
      <strong>{preview.restaurant_name}</strong>
      <ul className="lines">
        {preview.items.map((i, index) => (
          <li key={`${i.dish_id}-${index}`}>
            <span className="grow">
              {i.member_name ? <span className="muted">{i.member_name}: </span> : null}
              {i.name} × {i.qty}
            </span>
            <span>{rupees(i.line_total)}</span>
          </li>
        ))}
      </ul>
      <div className="row between total">
        <span>Total</span>
        <strong>{rupees(preview.total)}</strong>
      </div>
      <div className="muted small">
        ETA ~{preview.eta_minutes} min · to {preview.delivery_address}
      </div>
      <div className="muted tiny">
        {preview.items.some((item) => item.member_name != null) ? (
          'Each dish was checked against the preferences of the person who added it.'
        ) : (
          <>
            Checked for <b>{DIET_LABELS[preview.diet_checked]}</b>
            {preview.allergens_checked.length ? `, avoiding ${preview.allergens_checked.join(', ')}` : ''}
          </>
        )}
      </div>
      {preview.requires_explicit_ack && (
        <div className="warn small">⚠ Needs explicit re-confirmation: {preview.ack_reasons.join('; ')}</div>
      )}
      {historical && <div className="muted small">{expired ? 'Preview expired.' : 'Preview is no longer active.'}</div>}
      {active && expired && (
        <div role="status" className="small warn">
          Preview expired.{' '}
          <button className="text" onClick={onRefresh}>
            Refresh preview
          </button>
        </div>
      )}
      {active && !expired && (
        <div className="row gap wrap">
          <button onClick={onConfirm}>
            {!preview.requires_explicit_ack
              ? 'Yes, place order'
              : awaitingAmount
                ? `Confirm ${rupees(preview.total)} and place order`
                : 'Yes, review amount'}
          </button>
          <button className="ghost" onClick={onReject}>
            Not yet
          </button>
        </div>
      )}
    </div>
  )
}
