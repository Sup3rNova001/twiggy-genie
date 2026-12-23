import { useState } from 'react'
import { Icon } from './Icon'

export interface ToolEvent {
  id: string
  name: string
  args: Record<string, unknown>
  ok?: boolean
  summary?: string
}

export function ToolTrace({ tools }: { tools: ToolEvent[] }) {
  const [open, setOpen] = useState<string | null>(null)
  if (!tools.length) return null
  return (
    <div className="trace">
      {tools.map((t) => {
        const status = t.ok === undefined ? 'running' : t.ok ? 'ok' : 'err'
        return (
          <div key={t.id} className={`tool ${status}`}>
            <button
              className="tool-head"
              aria-expanded={open === t.id}
              onClick={() => setOpen(open === t.id ? null : t.id)}
            >
              <span
                className="tool-icon"
                role="img"
                aria-label={status === 'err' ? 'Failed' : status === 'ok' ? 'Completed' : 'Running'}
              >
                <Icon name={status === 'running' ? 'clock' : status === 'ok' ? 'check' : 'close'} size={16} />
              </span>
              <code>{t.name}</code>
              <span className="muted tiny">{argSummary(t.args)}</span>
              <Icon name="down" size={16} />
            </button>
            {open === t.id && (
              <pre className="tool-body">
                {JSON.stringify(t.args, null, 2)}
                {t.summary ? `\n→ ${t.summary}` : ''}
              </pre>
            )}
          </div>
        )
      })}
    </div>
  )
}

function argSummary(args: Record<string, unknown>) {
  const s = Object.entries(args ?? {})
    .filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v]) => `${k}=${Array.isArray(v) ? v.join('|') : String(v)}`)
    .join(' ')
  return s.length > 70 ? `${s.slice(0, 70)}…` : s
}
