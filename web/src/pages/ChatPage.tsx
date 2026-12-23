import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { CartPanel } from '../components/CartPanel'
import { Icon } from '../components/Icon'
import { OrderTracker } from '../components/OrderTracker'
import { PreviewCard } from '../components/PreviewCard'
import { ToolTrace, type ToolEvent } from '../components/ToolTrace'
import { api, streamChat, type Cart, type Order, type Preview } from '../lib/api'
import { useAuth } from '../lib/auth'
import { speak, speechSupported, useSpeechInput } from '../lib/voice'

interface Msg {
  id: number
  role: 'user' | 'assistant'
  text: string
  tools: ToolEvent[]
  preview?: Preview
  order?: Order
  error?: string
  meta?: { tool_calls: number; latency_ms: number; cost_usd: number }
  streaming?: boolean
}

interface Usual {
  has_history: boolean
  summary: string
  usual_restaurant_name: string | null
}

let nextId = 1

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
  const { user } = useAuth()
  const [messages, setMessages] = useState<Msg[]>([])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [cart, setCart] = useState<Cart | null>(null)
  const [cartOpen, setCartOpen] = useState(false)
  const [cartError, setCartError] = useState('')
  const [usualError, setUsualError] = useState('')
  const [awaiting, setAwaiting] = useState(false)
  const [awaitingAmount, setAwaitingAmount] = useState(false)
  const [voiceOut, setVoiceOut] = useState(false)
  const [usual, setUsual] = useState<Usual | null>(null)
  const threadKey = `twiggy.thread.${user?.id}`
  const threadRef = useRef<string | null>(sessionStorage.getItem(threadKey))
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
  useEffect(() => {
    const el = feed.current
    if (follow.current && el && messages.length) el.scrollTop = el.scrollHeight
  }, [messages, cartOpen])

  const patch = (id: number, fn: (m: Msg) => Msg) => setMessages((ms) => ms.map((m) => (m.id === id ? fn(m) : m)))

  const send = useCallback(
    async (text: string) => {
      text = text.trim()
      if (!text || busy) return
      follow.current = true
      setCartOpen(false)
      setAwaiting(false)
      setAwaitingAmount(false)
      setBusy(true)
      setInput('')
      const aid = nextId + 1
      nextId += 2
      setMessages((ms) => [
        ...ms,
        { id: aid - 1, role: 'user', text, tools: [] },
        { id: aid, role: 'assistant', text: '', tools: [], streaming: true },
      ])
      let finalText = ''
      try {
        for await (const { event, data } of streamChat(text, threadRef.current)) {
          switch (event) {
            case 'thread':
              threadRef.current = data.thread_id
              sessionStorage.setItem(threadKey, data.thread_id)
              break
            case 'token':
              patch(aid, (m) => ({ ...m, text: m.text + data.text }))
              break
            case 'tool_call':
              patch(aid, (m) => ({ ...m, tools: [...m.tools, { id: data.id, name: data.name, args: data.args }] }))
              break
            case 'tool_result':
              patch(aid, (m) => ({
                ...m,
                tools: m.tools.map((t) => (t.id === data.id ? { ...t, ok: data.ok, summary: data.summary } : t)),
              }))
              break
            case 'cart':
              setCart(data)
              break
            case 'preview':
              patch(aid, (m) => ({ ...m, preview: data }))
              break
            case 'order':
              patch(aid, (m) => ({ ...m, order: data }))
              break
            case 'error':
              patch(aid, (m) => ({ ...m, error: data.message }))
              break
            case 'done':
              finalText = data.text
              setAwaiting(Boolean(data.awaiting_confirmation))
              setAwaitingAmount(Boolean(data.awaiting_amount))
              patch(aid, (m) => ({
                ...m,
                text: data.text || m.text,
                streaming: false,
                meta: { tool_calls: data.tool_calls, latency_ms: data.latency_ms, cost_usd: data.cost_usd },
              }))
              break
          }
        }
      } catch (e) {
        patch(aid, (m) => ({ ...m, error: (e as Error).message }))
      } finally {
        patch(aid, (m) => ({ ...m, streaming: false }))
        setBusy(false)
        void loadCart()
        if (voiceOut && finalText) speak(finalText)
      }
    },
    [busy, loadCart, threadKey, voiceOut],
  )

  const speech = useSpeechInput(useCallback((t: string) => void send(t), [send]))

  const submit = (e: FormEvent) => {
    e.preventDefault()
    void send(input)
  }
  const newChat = () => {
    sessionStorage.removeItem(threadKey)
    threadRef.current = null
    setMessages([])
    setInput('')
    setAwaiting(false)
    setAwaitingAmount(false)
    setCartOpen(false)
    field.current?.focus()
  }
  const clearCart = async () => {
    if (!window.confirm('Remove all items from your cart?')) return
    try {
      await api('/api/cart', { method: 'DELETE' })
      setAwaiting(false)
      setAwaitingAmount(false)
      await loadCart()
    } catch (err) {
      setCartError((err as Error).message)
    }
  }
  const lastPreviewId = [...messages].reverse().find((m) => m.preview)?.id

  return (
    <div className={`chat-layout ${cartOpen ? 'show-cart' : ''}`}>
      <button
        className="mobile-cart ghost"
        aria-expanded={cartOpen}
        aria-controls="cart"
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
          {messages.length === 0 && (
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
          {messages.map((m) => (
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
              {m.preview && (
                <PreviewCard
                  key={m.preview.confirmation_id}
                  preview={m.preview}
                  active={awaiting && !busy && m.id === lastPreviewId}
                  awaitingAmount={awaitingAmount}
                  onConfirm={() => void send(awaitingAmount ? `confirm ₹${m.preview!.total}` : 'yes')}
                  onReject={() => void send('not yet, I want to change something')}
                  onRefresh={() => void send('Show me a fresh preview of my cart')}
                />
              )}
              {m.order && <OrderTracker initial={m.order} />}
              {m.error && (
                <div className="error small" role="alert">
                  {m.error}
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
        <form className="composer" onSubmit={submit}>
          <button
            type="button"
            className="icon"
            onClick={newChat}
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
              awaitingAmount
                ? 'Confirm the exact amount or tell me what to change…'
                : awaiting
                  ? 'Say “yes” or tell me what to change…'
                  : 'Ask Genie for a dish, a budget or a craving…'
            }
            readOnly={speech.listening}
          />
          {speechSupported() && (
            <button
              type="button"
              className="icon"
              aria-label={speech.listening ? 'Stop listening' : 'Speak to Genie'}
              aria-pressed={speech.listening}
              onClick={speech.listening ? speech.stop : speech.start}
              title="Speak (English / Hinglish)"
              disabled={busy}
            >
              <Icon name="mic" />
            </button>
          )}
          <button
            type="button"
            className="icon"
            aria-label="Read replies aloud"
            aria-pressed={voiceOut}
            onClick={() => setVoiceOut(!voiceOut)}
            title="Read replies aloud"
          >
            <Icon name={voiceOut ? 'sound' : 'mute'} />
          </button>
          <button
            className="send"
            disabled={busy || speech.listening || !input.trim()}
            aria-label="Send message"
            title="Send message"
          >
            <Icon name="send" />
          </button>
        </form>
        <p className="hint tiny muted">Review your order before confirming. Genie will ask first.</p>
      </section>
      <CartPanel cart={cart} busy={busy} error={cartError} onRetry={loadCart} onClear={clearCart} />
    </div>
  )
}
