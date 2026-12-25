import type { ToolEvent } from '../components/ToolTrace'
import type { ChatEvent, Group, Order, Preview, StoredMessage, TurnMeta } from './api'

export interface Msg {
  id: number
  role: 'user' | 'assistant'
  text: string
  tools: ToolEvent[]
  preview?: Preview
  order?: Order
  group?: Group
  error?: string
  retry?: { after: number }
  notice?: string
  meta?: TurnMeta
  streaming?: boolean
}

export function applyEvent(m: Msg, { event, data }: ChatEvent): Msg {
  switch (event) {
    case 'token':
      return { ...m, text: m.text + data.text, notice: undefined }
    case 'replace':
      return { ...m, text: data.text }
    case 'retrying':
      return { ...m, notice: data.message }
    case 'tool_call':
      return { ...m, tools: [...m.tools, { id: data.id, name: data.name, args: data.args }] }
    case 'tool_result':
      return {
        ...m,
        tools: m.tools.map((t) => (t.id === data.id ? { ...t, ok: data.ok, summary: data.summary } : t)),
      }
    case 'preview':
      return { ...m, preview: data }
    case 'order':
      return { ...m, order: data }
    case 'group':
      return { ...m, group: data }
    case 'error':
      return {
        ...m,
        error: data.message,
        notice: undefined,
        retry: data.retryable ? { after: data.retry_after ?? 0 } : undefined,
      }
    case 'done':
      return {
        ...m,
        text: data.text,
        notice: undefined,
        streaming: false,
        meta: { tool_calls: data.tool_calls, latency_ms: data.latency_ms, cost_usd: data.cost_usd },
      }
    default:
      return m
  }
}

export function replayMessage(record: StoredMessage): Msg {
  let message = record.events.reduce(applyEvent, {
    id: record.seq, role: record.role, text: record.text, tools: [],
  } satisfies Msg)
  const { error, interrupted, tool_calls, latency_ms, cost_usd } = record.meta
  if (error) message = applyEvent(message, { event: 'error', data: error })
  if (interrupted) message = { ...message, error: 'This reply was interrupted. Check the cart before trying again.' }
  if (tool_calls !== undefined && latency_ms !== undefined && cost_usd !== undefined) {
    message = { ...message, meta: { tool_calls, latency_ms, cost_usd } }
  }
  return message
}
