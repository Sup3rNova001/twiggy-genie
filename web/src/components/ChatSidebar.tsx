import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, chatPath, type ChatThread } from '../lib/api'
import { Icon } from './Icon'

export function ChatSidebar({ threads, current, error, onNew, onChange }: {
  threads: ChatThread[]
  current?: string
  error: string
  onNew: () => void
  onChange: () => void
}) {
  const nav = useNavigate()
  const [open, setOpen] = useState(false)
  const [actionError, setActionError] = useState('')
  const selected = threads.find((t) => t.thread_id === current)

  const rename = async (thread: ChatThread) => {
    const title = window.prompt('Rename this conversation', thread.title)?.trim()
    if (!title || title === thread.title) return
    setActionError('')
    try {
      await api(chatPath(thread.thread_id), { method: 'PATCH', json: { title } })
      onChange()
    } catch (e) {
      setActionError((e as Error).message)
    }
  }

  const remove = async (thread: ChatThread) => {
    if (!window.confirm(`Delete "${thread.title}"?`)) return
    setActionError('')
    try {
      await api(chatPath(thread.thread_id), { method: 'DELETE' })
      onChange()
      nav('/', { replace: true })
    } catch (e) {
      setActionError((e as Error).message)
    }
  }

  return (
    <aside className={`chat-history ${open ? 'history-open' : ''}`} aria-label="Chat history">
      <button type="button" className="ghost small history-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Icon name="chat" size={16} /> Chat history
      </button>
      <div className="history-content">
        <button type="button" className="ghost small" onClick={() => { onNew(); setOpen(false) }}>
          <Icon name="plus" size={16} /> New chat
        </button>
        {(error || actionError) && <p className="error small" role="alert">{actionError || error}</p>}
        {!threads.length && !error && <p className="muted small">No saved conversations yet.</p>}
        <nav aria-label="Saved conversations">
          {threads.map((thread) => (
            <Link
              key={thread.thread_id}
              to={`/c/${encodeURIComponent(thread.thread_id)}`}
              aria-current={thread.thread_id === current ? 'page' : undefined}
              onClick={() => { setOpen(false); setActionError('') }}
            >
              <strong>{thread.title || 'New conversation'}</strong>
              <span className="tiny muted">{thread.snippet}</span>
            </Link>
          ))}
        </nav>
        {selected && (
          <div className="row gap wrap small">
            <button type="button" className="text" onClick={() => void rename(selected)}>Rename</button>
            <button type="button" className="text" onClick={() => void remove(selected)}>Delete</button>
          </div>
        )}
      </div>
    </aside>
  )
}
