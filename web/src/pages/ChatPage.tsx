import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { CartPanel } from '../components/CartPanel'
import { ChatSidebar } from '../components/ChatSidebar'
import { GroupCard } from '../components/GroupCard'
import { Icon } from '../components/Icon'
import { OrderTracker } from '../components/OrderTracker'
import { PreviewCard } from '../components/PreviewCard'
import { RetryButton } from '../components/RetryButton'
import { ToolTrace } from '../components/ToolTrace'
import { api, ApiError, chatPath, streamChat, type Cart, type ChatDetail, type ChatThread } from '../lib/api'
import { useAuth } from '../lib/auth'
import { applyEvent, replayMessage, type Msg } from '../lib/chatReducer'
import { speak, speechSupported, useSpeechInput } from '../lib/voice'

interface Usual {
  has_history: boolean
  summary: string
  usual_restaurant_name: string | null
}

function suggestions() {
  const h = new Date().getHours()
  const slot =
    h < 11
      ? 'a light breakfast'
      : h < 16
        ? 'a quick veg lunch under ₹300'
        : h < 19
          ? 'an evening snack'
          : h < 23
            ? 'dinner for two'
            : 'a late-night dessert'
  return [
    { icon: 'bowl', text: `Suggest ${slot}` },
    { icon: 'spice', text: 'Something spicy under ₹300 in 30 minutes' },
    { icon: 'leaf', text: 'Kuch halka sa khana hai, ₹200 ke andar' },
  ] as const
}

export function ChatPage() {
  const { threadId } = useParams()
  const [params] = useSearchParams()
  const groupCode = params.get('group') ?? ''
  const invite = /^(?:[a-f0-9]{8}|[a-f0-9]{16})$/i.test(groupCode) ? groupCode.toUpperCase() : ''
  const nav = useNavigate()
  const [draft, setDraft] = useState(0)
  const [voiceOut, setVoiceOut] = useState(false)
  const [threads, setThreads] = useState<ChatThread[]>([])
  const [listError, setListError] = useState('')
  const [revision, setRevision] = useState(0)
  const refresh = useCallback(() => setRevision((n) => n + 1), [])
  useEffect(() => {
    const controller = new AbortController()
    api<ChatThread[]>('/api/chats', { signal: controller.signal }).then((result) => {
      if (controller.signal.aborted) return
      setThreads(result)
      setListError('')
    }).catch((e: Error) => {
      if (!controller.signal.aborted) setListError(e.message)
    })
    return () => controller.abort()
  }, [revision])
  const newChat = () => {
    setDraft((n) => n + 1)
    nav('/')
  }
  const onSaved = useCallback((id: string) => {
    refresh()
    if (!threadId) nav(`/c/${encodeURIComponent(id)}`, { replace: true })
  }, [threadId, refresh, nav])

  return (
    <ChatSession
      key={threadId ?? `draft-${draft}-${invite}`}
      threadId={threadId}
      invite={invite}
      onSaved={onSaved}
      onNew={newChat}
      voiceOut={voiceOut}
      toggleVoice={() => setVoiceOut(!voiceOut)}
      sidebar={<ChatSidebar threads={threads} current={threadId} error={listError} onChange={refresh} onNew={newChat} />}
    />
  )
}

function ChatSession({ threadId, invite, onSaved, onNew, voiceOut, toggleVoice, sidebar }: {
  threadId?: string
  invite: string
  onSaved: (id: string) => void
  onNew: () => void
  voiceOut: boolean
  toggleVoice: () => void
  sidebar: React.ReactNode
}) {
  const { user } = useAuth()
  const [messages, setMessages] = useState<Msg[]>([])
  const [input, setInput] = useState(invite ? `Show me group order ${invite}` : '')
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(Boolean(threadId))
  const [historyError, setHistoryError] = useState('')
  const [cart, setCart] = useState<Cart | null>(null)
  const [cartOpen, setCartOpen] = useState(false)
  const [cartError, setCartError] = useState('')
  const [usualError, setUsualError] = useState('')
  const [confirmation, setConfirmation] = useState<string | null>(null)
  const [awaitingAmount, setAwaitingAmount] = useState(false)
  const [awaitingCancel, setAwaitingCancel] = useState(false)
  const [usual, setUsual] = useState<Usual | null>(null)
  const threadRef = useRef<string | null>(threadId ?? null)
  const stream = useRef<AbortController | null>(null)
  const nextId = useRef(1)
  const feed = useRef<HTMLDivElement>(null)
  const follow = useRef(true)
  const field = useRef<HTMLInputElement>(null)

  const loadCart = useCallback(async () => {
    try {
      setCart(await api<Cart>('/api/cart'))
      setCartError('')
    } catch (err) {
      setCartError((err as Error).message)
    }
  }, [])
  useEffect(() => {
    void loadCart()
    api<Usual>('/api/orders/usual')
      .then(setUsual)
      .catch(() => setUsualError('Could not load past orders.'))
  }, [loadCart])
  useEffect(() => () => stream.current?.abort(), [])
  useEffect(() => {
    if (!threadId) return
    const controller = new AbortController()
    api<ChatDetail>(chatPath(threadId), { signal: controller.signal }).then((detail) => {
      if (controller.signal.aborted) return
      setMessages(detail.messages.map(replayMessage))
      nextId.current = (detail.messages.at(-1)?.seq ?? 0) + 1
      setConfirmation(detail.confirmation_id)
      setAwaitingAmount(detail.awaiting_amount)
      setAwaitingCancel(detail.awaiting_cancel)
      setLoading(false)
    }).catch((e: Error) => {
      if (controller.signal.aborted) return
      setHistoryError(e.message)
      setLoading(false)
    })
    return () => controller.abort()
  }, [threadId])
  useEffect(() => {
    const el = feed.current
    if (follow.current && el && messages.length) el.scrollTop = el.scrollHeight
  }, [messages, cartOpen])

  const latestPreview = [...messages].reverse().find((m) => m.preview)?.preview
  const latestGroup = [...messages].reverse().find((m) => m.group)?.group
  const awaiting = confirmation !== null
  const disabled = busy || loading || Boolean(historyError)
  const patch = useCallback(
    (id: number, fn: (m: Msg) => Msg) => setMessages((ms) => ms.map((m) => (m.id === id ? fn(m) : m))),
    [],
  )

  const send = useCallback(
    async (text: string, retryId?: number) => {
      text = text.trim()
      if (!text || disabled || stream.current) return
      const resuming = retryId !== undefined
      const controller = new AbortController()
      stream.current = controller
      follow.current = true
      setCartOpen(false)
      setConfirmation(null)
      setAwaitingAmount(false)
      setAwaitingCancel(false)
      setBusy(true)
      if (!resuming) setInput('')
      const aid = retryId ?? nextId.current + 1
      if (resuming) {
        // the failed turn continues in place; the tool calls it already made stay in the trace
        patch(aid, (m) => ({ ...m, text: '', error: undefined, retry: undefined, notice: undefined, streaming: true }))
      } else {
        nextId.current += 2
        setMessages((ms) => [
          ...ms,
          { id: aid - 1, role: 'user', text, tools: [] },
          { id: aid, role: 'assistant', text: '', tools: [], streaming: true },
        ])
      }
      let finalText = ''
      let terminal = false
      let previewId = latestPreview?.confirmation_id ?? null
      try {
        for await (const { event, data } of streamChat(text, threadRef.current, controller.signal, resuming)) {
          if (controller.signal.aborted) break
          switch (event) {
            case 'thread':
              threadRef.current = data.thread_id
              break
            case 'cart':
              setCart(data)
              break
            case 'preview':
              previewId = data.confirmation_id
              break
            case 'error':
              terminal = true
              break
            case 'done':
              terminal = true
              finalText = data.text
              setConfirmation(data.awaiting_confirmation ? previewId : null)
              setAwaitingAmount(Boolean(data.awaiting_amount))
              setAwaitingCancel(Boolean(data.awaiting_cancel))
              break
          }
          patch(aid, (m) => applyEvent(m, { event, data }))
        }
        if (!terminal && !controller.signal.aborted) {
          throw new Error('This reply was interrupted. Check the cart before trying again.')
        }
      } catch (e) {
        if (!controller.signal.aborted) {
          patch(aid, (m) => ({ ...m, error: e instanceof ApiError ? e.message : String(e).replace(/^Error: /, '') }))
        }
      } finally {
        stream.current = null
        if (!controller.signal.aborted) {
          patch(aid, (m) => ({ ...m, streaming: false }))
          setBusy(false)
          void loadCart()
          if (voiceOut && finalText) speak(finalText)
          if (terminal && threadRef.current) onSaved(threadRef.current)
        }
      }
    },
    [disabled, latestPreview, loadCart, onSaved, patch, voiceOut],
  )

  const speech = useSpeechInput(useCallback((t: string) => void send(t), [send]))

  const submit = (e: FormEvent) => {
    e.preventDefault()
    void send(input)
  }
  const clearCart = async () => {
    if (!window.confirm('Remove all items from your cart?')) return
    try {
      await api('/api/cart', { method: 'DELETE' })
      if (!latestPreview?.group_code) {
        setConfirmation(null)
        setAwaitingAmount(false)
      }
      await loadCart()
    } catch (err) {
      setCartError((err as Error).message)
    }
  }
  return (
    <div className={`chat-layout ${cartOpen ? 'show-cart' : ''}`}>
      {sidebar}
      <button
        className="mobile-cart ghost"
        aria-expanded={cartOpen}
        aria-controls="chat-side"
        onClick={() => setCartOpen(!cartOpen)}
      >
        <Icon name={cartOpen ? 'chat' : 'bag'} />
        {cartOpen ? 'Back to chat' : `Your cart${cart ? ` (${cart.item_count})` : ''}`}
        <Icon name="down" size={16} />
      </button>
      <section className="chat">
        <div
          className="messages"
          ref={feed}
          onScroll={({ currentTarget: el }) => {
            follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 70
          }}
        >
          {loading && <p className="muted" role="status">Loading conversation…</p>}
          {historyError && <p className="error" role="alert">{historyError}</p>}
          {messages.length === 0 && !loading && !historyError && (
            <div className="empty">
              <div className="hero checkered">
                <div>
                  <p className="eyebrow">Hi {user?.name.trim().split(/\s+/)[0] || 'there'}!</p>
                  <h1>
                    What are you
                    <br />
                    <em>craving today?</em>
                  </h1>
                </div>
                <img src="/noodles.svg" width="500" height="390" alt="" />
              </div>
              {usual?.has_history && usual.usual_restaurant_name && (
                <button
                  className="usual ghost"
                  onClick={() => void send(`My usual from ${usual.usual_restaurant_name}`)}
                >
                  <Icon name="clock" /> Your usual from {usual.usual_restaurant_name}? <Icon name="arrow" />
                </button>
              )}
              {usualError && (
                <p className="small error" role="status">
                  {usualError}
                </p>
              )}
              <h2>Try asking Genie</h2>
              <div className="suggestions">
                {suggestions().map(({ icon, text }) => (
                  <button key={icon} className={`suggest ${icon}`} onClick={() => void send(text)}>
                    <span>
                      <Icon name={icon} />
                    </span>
                    {text}
                    <Icon name="arrow" size={17} />
                  </button>
                ))}
              </div>
            </div>
          )}
          {messages.length > 0 && <h1 className="sr-only">Chat with Genie</h1>}
          {messages.map((m, i) => (
            <div key={m.id} className={`msg ${m.role}`}>
              {m.role === 'assistant' && (
                <strong className="speaker">
                  <img src="/favicon.svg" alt="" width="26" height="26" /> Genie
                </strong>
              )}
              {m.role === 'assistant' && <ToolTrace tools={m.tools} />}
              {(m.text || m.streaming) && (
                <div className="bubble" aria-live="polite" aria-busy={m.streaming}>
                  {m.text || <span className="typing">Genie is thinking…</span>}
                </div>
              )}
              {m.notice && (
                <p className="tiny muted" role="status">
                  {m.notice}
                </p>
              )}
              {m.preview && (
                <PreviewCard
                  key={m.preview.confirmation_id}
                  preview={m.preview}
                  active={!disabled && confirmation === m.preview.confirmation_id}
                  historical={confirmation !== m.preview.confirmation_id && !busy}
                  awaitingAmount={awaitingAmount}
                  onConfirm={() => void send(awaitingAmount ? `confirm ₹${m.preview!.total}` : 'yes')}
                  onReject={() => void send('not yet, I want to change something')}
                  onRefresh={() => void send(m.preview?.group_code
                    ? `Show a fresh preview for group order ${m.preview.group_code}`
                    : 'Show me a fresh preview of my cart')}
                />
              )}
              {m.group && <GroupCard key={m.group.share_code} initial={m.group} />}
              {m.order && <OrderTracker initial={m.order} />}
              {m.error && (
                <div className="error small row gap wrap" role="alert">
                  <span>{m.error}</span>
                  {m.retry && i === messages.length - 1 && (
                    <RetryButton
                      after={m.retry.after}
                      disabled={disabled}
                      onRetry={() => void send(messages[i - 1]?.text ?? '', m.id)}
                    />
                  )}
                </div>
              )}
              {m.meta && (
                <details className="tiny muted">
                  <summary>
                    {m.meta.tool_calls} tool {m.meta.tool_calls === 1 ? 'call' : 'calls'} ·{' '}
                    {(m.meta.latency_ms / 1000).toFixed(1)}s
                  </summary>
                  Estimated model cost: ${m.meta.cost_usd.toFixed(5)}
                </details>
              )}
            </div>
          ))}
        </div>
        {awaitingCancel && !busy && (
          <div className="row gap wrap quick" role="group" aria-label="Cancel this order?">
            <button type="button" className="ghost small" onClick={() => void send('yes, cancel it')}>
              Yes, cancel it
            </button>
            <button type="button" className="ghost small" onClick={() => void send('no, keep my order')}>
              No, keep it
            </button>
          </div>
        )}
        <form className="composer" onSubmit={submit}>
          <button
            type="button"
            className="icon"
            onClick={onNew}
            title="New conversation"
            aria-label="New conversation"
            disabled={busy || speech.listening}
          >
            <Icon name="plus" />
          </button>
          <input
            ref={field}
            aria-label="Message Genie"
            name="message"
            autoComplete="off"
            value={speech.listening ? speech.interim || 'Listening…' : input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={
              awaitingCancel
                ? 'Say “yes” to cancel the order or “no” to keep it…'
                : awaitingAmount
                  ? 'Confirm the exact amount or tell me what to change…'
                  : awaiting
                    ? 'Say “yes” or tell me what to change…'
                    : 'Ask Genie for a dish, a budget or a craving…'
            }
            readOnly={speech.listening}
            disabled={loading || Boolean(historyError)}
          />
          {speechSupported() && (
            <button
              type="button"
              className="icon"
              aria-label={speech.listening ? 'Stop listening' : 'Speak to Genie'}
              aria-pressed={speech.listening}
              onClick={speech.listening ? speech.stop : speech.start}
              title="Speak (English / Hinglish)"
              disabled={disabled}
            >
              <Icon name="mic" />
            </button>
          )}
          <button
            type="button"
            className="icon"
            aria-label="Read replies aloud"
            aria-pressed={voiceOut}
            onClick={toggleVoice}
            title="Read replies aloud"
          >
            <Icon name={voiceOut ? 'sound' : 'mute'} />
          </button>
          <button
            className="send"
            disabled={disabled || speech.listening || !input.trim()}
            aria-label="Send message"
            title="Send message"
          >
            <Icon name="send" />
          </button>
        </form>
        <p className="hint tiny muted">Review your order before confirming. Genie will ask first.</p>
      </section>
      <div className="chat-side" id="chat-side">
        {latestGroup && <GroupCard key={`${latestGroup.share_code}:${latestGroup.status}`} initial={latestGroup} live />}
        <CartPanel cart={cart} busy={busy} error={cartError} onRetry={loadCart} onClear={clearCart} />
      </div>
    </div>
  )
}
