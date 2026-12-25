export const API_URL = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, '') ?? 'http://localhost:8000'

export type Diet = 'veg' | 'jain' | 'eggetarian' | 'nonveg'
export const DIETS: Diet[] = ['veg', 'jain', 'eggetarian', 'nonveg']
export const DIET_LABELS: Record<Diet, string> = { veg: 'Vegetarian', jain: 'Jain', eggetarian: 'Eggetarian', nonveg: 'Non-veg' }
export const ALLERGENS = ['dairy', 'egg', 'gluten', 'peanut', 'shellfish', 'soy', 'tree_nut']
export const CITIES = ['Bengaluru', 'Mumbai', 'Delhi', 'Hyderabad', 'Chennai', 'Pune']

export interface Profile {
  address_text: string
  city: string
  lat: number
  lng: number
  diet: Diet
  allergens: string[]
  default_budget: number
}
export interface User {
  id: string
  email: string
  name: string
  profile: Profile
}
export interface CartLine {
  dish_id: string
  name: string
  qty: number
  unit_price: number
  line_total: number
  veg_type: string
  spice_level: number
  allergens: string[]
  member_name?: string | null
}
export interface Cart {
  restaurant_id: string | null
  restaurant_name: string | null
  items: CartLine[]
  item_count: number
  subtotal: number
  delivery_fee: number
  total: number
  eta_minutes: number | null
  warnings: string[]
}
export interface Preview {
  group_code?: string
  confirmation_id: string
  expires_at: string
  expires_in_seconds: number
  restaurant_id: string
  restaurant_name: string
  items: CartLine[]
  total: number
  eta_minutes: number
  delivery_address: string
  diet_checked: Diet
  allergens_checked: string[]
  requires_explicit_ack: boolean
  ack_reasons: string[]
}
export interface TimelineEntry {
  status: string
  at: string | null
  reached: boolean
}
export interface Order {
  order_id: string
  status: string
  restaurant_name: string
  items: CartLine[]
  total: number
  delivery_address: string
  eta_minutes: number
  minutes_remaining: number
  placed_at: string
  timeline: TimelineEntry[]
  cancellable: boolean
}
export interface Dish {
  dish_id: string
  restaurant_id: string
  name: string
  veg_type: 'veg' | 'egg' | 'nonveg'
  jain_friendly: boolean
  spice_level: number
  allergens: string[]
  price: number
  prep_minutes: number
  rating: number
  eta_minutes: number | null
}
export interface Restaurant {
  restaurant_id: string
  name: string
  city: string
  cuisine: string
  rating: number
  is_open: boolean
  distance_km: number
  eta_minutes: number
  description: string
}
export interface Group {
  group_id: string
  share_code: string
  share_url: string
  is_host: boolean
  restaurant_id: string
  restaurant_name: string
  status: string
  order_id: string | null
  order_status: string | null
  items: (CartLine & { item_id: number; is_mine: boolean })[]
  total: number
}

const TOKEN_KEY = 'twiggy.token'
export const getToken = () => localStorage.getItem(TOKEN_KEY)
export const setToken = (t: string | null) => (t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY))

export class ApiError extends Error {
  code: string
  status: number
  retryAfter: number
  constructor(status: number, code: string, message: string, retryAfter = 0) {
    super(message)
    this.status = status
    this.code = code
    this.retryAfter = retryAfter
  }
}

const retryAfterOf = (res: Response) => {
  const seconds = Number(res.headers.get('Retry-After'))
  return Number.isFinite(seconds) && seconds > 0 ? Math.ceil(seconds) : 0
}

export async function api<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const headers = new Headers(init.headers)
  const token = getToken()
  if (token && !headers.has('Authorization')) headers.set('Authorization', `Bearer ${token}`)
  if (init.json !== undefined) headers.set('Content-Type', 'application/json')
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    headers,
    body: init.json !== undefined ? JSON.stringify(init.json) : init.body,
  })
  const body = res.status === 204 ? null : await res.json().catch(() => null)
  if (!res.ok) {
    const err = body?.error ?? {}
    if (res.status === 401) setToken(null)
    throw new ApiError(
      res.status,
      err.code ?? `HTTP_${res.status}`,
      err.message ?? body?.detail ?? res.statusText,
      retryAfterOf(res),
    )
  }
  return body as T
}

export interface ChatEvent {
  event: string
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  data: any
}

export interface ChatThread {
  thread_id: string
  title: string
  snippet: string
  updated_at: string
  message_count: number
}

export interface TurnMeta {
  tool_calls: number
  latency_ms: number
  cost_usd: number
}

export interface StoredMessage {
  seq: number
  role: 'user' | 'assistant'
  text: string
  events: ChatEvent[]
  meta: Partial<TurnMeta> & {
    interrupted?: boolean
    error?: { message: string; retryable: boolean; retry_after: number | null }
  }
}

export interface ChatDetail extends ChatThread {
  messages: StoredMessage[]
  confirmation_id: string | null
  awaiting_amount: boolean
  awaiting_cancel: boolean
}

export const chatPath = (threadId: string) => `/api/chats/${encodeURIComponent(threadId)}`

/** Use fetch for both SSE endpoints so bearer credentials stay out of URLs. */
async function* streamEvents(path: string, init: RequestInit): AsyncGenerator<ChatEvent> {
  const headers = new Headers(init.headers)
  headers.set('Authorization', `Bearer ${getToken()}`)
  headers.set('Accept', 'text/event-stream')
  const res = await fetch(`${API_URL}${path}`, { ...init, headers })
  if (!res.ok || !res.body) {
    const body = await res.json().catch(() => ({}))
    throw new ApiError(
      res.status,
      body?.error?.code ?? 'STREAM_FAILED',
      body?.error?.message ?? body?.detail ?? res.statusText,
      retryAfterOf(res),
    )
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer = (buffer + value).replace(/\r\n/g, '\n')
    let idx
    while ((idx = buffer.indexOf('\n\n')) >= 0) {
      const raw = buffer.slice(0, idx)
      buffer = buffer.slice(idx + 2)
      let event = 'message'
      const data: string[] = []
      for (const line of raw.split('\n')) {
        if (line.startsWith('event:')) event = line.slice(6).trim()
        else if (line.startsWith('data:')) data.push(line.slice(5).trimStart())
      }
      if (data.length) yield { event, data: JSON.parse(data.join('\n')) }
    }
  }
}

/** `retry` asks the server to resume a turn that failed part-way instead of starting a new one. */
export function streamChat(message: string, threadId: string | null, signal?: AbortSignal, retry = false) {
  return streamEvents('/api/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ message, thread_id: threadId, ...(retry && { retry }) }),
    signal,
  })
}

export async function* streamOrder(orderId: string, signal: AbortSignal): AsyncGenerator<Order> {
  const events = streamEvents(`/api/orders/${encodeURIComponent(orderId)}/events`, { signal })
  for await (const { event, data } of events) {
    if (event !== 'status') continue
    if (data?.order_id !== orderId || !Array.isArray(data.timeline)) throw new Error('Invalid order update')
    yield data
  }
}

export const rupees = (n: number) => `₹${n.toLocaleString('en-IN')}`
