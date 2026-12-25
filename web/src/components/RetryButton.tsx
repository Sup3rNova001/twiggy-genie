import { useEffect, useState } from 'react'

/** Re-enabled once the wait the server asked for has passed, so a rate-limited user is not tempted to hammer it. */
export function RetryButton({ after, disabled, onRetry }: { after: number; disabled: boolean; onRetry: () => void }) {
  const [left, setLeft] = useState(after)
  useEffect(() => {
    if (left <= 0) return
    const timer = setTimeout(() => setLeft((s) => s - 1), 1000)
    return () => clearTimeout(timer)
  }, [left])
  return (
    <button type="button" className="ghost small" disabled={disabled || left > 0} onClick={onRetry}>
      {left > 0 ? `Try again in ${left}s` : 'Try again'}
    </button>
  )
}
