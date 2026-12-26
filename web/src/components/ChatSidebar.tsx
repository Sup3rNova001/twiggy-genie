import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, chatPath, type ChatThread } from '../lib/api'
import { Icon } from './Icon'

const DAY = 86_400_000

function bucket(updatedAt: string, now: number): string {
  const startOfToday = new Date(now).setHours(0, 0, 0, 0)
  const t = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(updatedAt) ? updatedAt : `${updatedAt}Z`).getTime()
  if (Number.isNaN(t) || t >= startOfToday) return 'Today'
  if (t >= startOfToday - DAY) return 'Yesterday'
  if (t >= startOfToday - 7 * DAY) return 'Previous 7 days'
  if (t >= startOfToday - 30 * DAY) return 'Previous 30 days'
  return 'Older'
}

function groupThreads(threads: ChatThread[]): [string, ChatThread[]][] {
  const now = Date.now()
  const groups = new Map<string, ChatThread[]>()
  for (const thread of threads) {
    const key = bucket(thread.updated_at, now)
    groups.set(key, [...(groups.get(key) ?? []), thread])
  }
  return [...groups]
}

export function ChatSidebar({ threads, current, error, onNew, onChange }: {
  threads: ChatThread[]
  current?: string
  error: string
  onNew: () => void
  onChange: () => void
}) {
  const nav = useNavigate()
  const [open, setOpen] = useState(false)
  const [menuFor, setMenuFor] = useState<string | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const [pendingDelete, setPendingDelete] = useState<ChatThread | null>(null)
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState('')
  const menuRef = useRef<HTMLDivElement>(null)
  const dialogRef = useRef<HTMLDialogElement>(null)
  const renaming = useRef<string | null>(null)

  useEffect(() => {
    if (!menuFor) return
    const onDown = (e: MouseEvent) => {
      if (!menuRef.current?.contains(e.target as Node)) setMenuFor(null)
    }
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === 'Escape') setMenuFor(null)
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [menuFor])

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    if (pendingDelete && !dialog.open) dialog.showModal()
    if (!pendingDelete && dialog.open) dialog.close()
  }, [pendingDelete])

  const startRename = (thread: ChatThread) => {
    setMenuFor(null)
    setActionError('')
    setDraft(thread.title || '')
    renaming.current = thread.thread_id
    setEditing(thread.thread_id)
  }

  const commitRename = async (thread: ChatThread) => {
    if (renaming.current !== thread.thread_id) return
    renaming.current = null
    const title = draft.trim()
    setEditing(null)
    if (!title || title === thread.title) return
    try {
      await api(chatPath(thread.thread_id), { method: 'PATCH', json: { title } })
      onChange()
    } catch (e) {
      setActionError((e as Error).message)
    }
  }

  const onRenameKey = (e: KeyboardEvent<HTMLInputElement>, thread: ChatThread) => {
    if (e.key === 'Enter') {
      e.preventDefault()
      void commitRename(thread)
    } else if (e.key === 'Escape') {
      renaming.current = null
      setEditing(null)
    }
  }

  const confirmDelete = async () => {
    if (!pendingDelete) return
    setBusy(true)
    setActionError('')
    try {
      await api(chatPath(pendingDelete.thread_id), { method: 'DELETE' })
      const wasCurrent = pendingDelete.thread_id === current
      setPendingDelete(null)
      onChange()
      if (wasCurrent) nav('/', { replace: true })
    } catch (e) {
      setActionError((e as Error).message)
      setPendingDelete(null)
    } finally {
      setBusy(false)
    }
  }

  return (
    <aside className={`chat-history ${open ? 'history-open' : ''}`} aria-label="Chat history">
      <button type="button" className="ghost small history-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Icon name="chat" size={16} /> Chat history
      </button>
      <div className="history-content">
        <button type="button" className="ghost small new-chat" onClick={() => { onNew(); setOpen(false) }}>
          <Icon name="plus" size={16} /> New chat
        </button>
        {(error || actionError) && <p className="error small" role="alert">{actionError || error}</p>}
        {!threads.length && !error && <p className="muted small history-empty">No saved conversations yet.</p>}
        <nav aria-label="Saved conversations" className="history-list">
          {groupThreads(threads).map(([label, items]) => (
            <section key={label} className="history-group">
              <h3 className="history-label">{label}</h3>
              <ul>
                {items.map((thread) => {
                  const active = thread.thread_id === current
                  const title = thread.title || 'New conversation'
                  if (editing === thread.thread_id) {
                    return (
                      <li key={thread.thread_id} className="history-item editing">
                        <input
                          autoFocus
                          aria-label="Conversation title"
                          maxLength={120}
                          value={draft}
                          onChange={(e) => setDraft(e.target.value)}
                          onKeyDown={(e) => onRenameKey(e, thread)}
                          onBlur={() => void commitRename(thread)}
                          onFocus={(e) => e.currentTarget.select()}
                        />
                      </li>
                    )
                  }
                  return (
                    <li
                      key={thread.thread_id}
                      className={`history-item ${active ? 'active' : ''} ${menuFor === thread.thread_id ? 'menu-open' : ''}`}
                    >
                      <Link
                        to={`/c/${encodeURIComponent(thread.thread_id)}`}
                        aria-current={active ? 'page' : undefined}
                        title={thread.snippet || title}
                        onClick={() => { setOpen(false); setActionError('') }}
                      >
                        {title}
                      </Link>
                      <div className="history-actions" ref={menuFor === thread.thread_id ? menuRef : undefined}>
                        <button
                          type="button"
                          className="history-more"
                          aria-label={`More options for ${title}`}
                          aria-haspopup="menu"
                          aria-expanded={menuFor === thread.thread_id}
                          onClick={() => setMenuFor(menuFor === thread.thread_id ? null : thread.thread_id)}
                        >
                          <Icon name="more" size={18} />
                        </button>
                        {menuFor === thread.thread_id && (
                          <div className="history-menu" role="menu">
                            <button type="button" role="menuitem" onClick={() => startRename(thread)}>
                              <Icon name="edit" size={16} /> Rename
                            </button>
                            <button
                              type="button"
                              role="menuitem"
                              className="danger"
                              onClick={() => { setMenuFor(null); setPendingDelete(thread) }}
                            >
                              <Icon name="trash" size={16} /> Delete
                            </button>
                          </div>
                        )}
                      </div>
                    </li>
                  )
                })}
              </ul>
            </section>
          ))}
        </nav>
      </div>
      <dialog
        ref={dialogRef}
        className="confirm-dialog"
        aria-labelledby="delete-chat-title"
        onClose={() => setPendingDelete(null)}
      >
        <h2 id="delete-chat-title">Delete chat?</h2>
        <p className="muted small">
          This will delete <strong>{pendingDelete?.title || 'this conversation'}</strong> and its messages. Orders
          you placed are not affected.
        </p>
        <div className="row gap confirm-actions">
          <button type="button" className="ghost small" disabled={busy} onClick={() => setPendingDelete(null)}>
            Cancel
          </button>
          <button type="button" className="small danger-solid" disabled={busy} onClick={() => void confirmDelete()}>
            {busy ? 'Deleting…' : 'Delete'}
          </button>
        </div>
      </dialog>
    </aside>
  )
}
