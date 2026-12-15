import { ApiClient, ApiError } from './api'
import type { Message } from './contracts'

type MessageWindow = { messages: Message[]; has_older: boolean }

export async function readMessageWindow(api: ApiClient, base: string, signal: AbortSignal, before?: number): Promise<MessageWindow> {
  const query = new URLSearchParams({ limit: '40' })
  if (before !== undefined) query.set('before', String(before))
  try {
    return await api.get<MessageWindow>(`${base}/message-window?${query}`, signal)
  } catch (error) {
    // During a rolling update an older API can still serve its original forward cursor.
    if (!(error instanceof ApiError) || error.status !== 404 || error.code === 'NOT_FOUND') throw error
  }
  const messages: Message[] = []
  let after = 0
  for (;;) {
    const page = await api.get<Message[]>(`${base}/messages?after=${after}&limit=100`, signal)
    messages.push(...page.filter(message => before === undefined || message.seq < before))
    if (page.length < 100) break
    const last = page[page.length - 1].seq
    if (last <= after) throw new Error('会话记录游标无效。')
    if (before !== undefined && last >= before) break
    after = last
  }
  return { messages, has_older: false }
}
