/** Client helper for POST …/tools/confirm (dialogue confirm cards). */
import type { ApiClient } from './api'

export type ConfirmToolName =
  | 'patch_materials'
  | 'enqueue_plan'
  | 'enqueue_generation_stage'

export type ToolConfirmResponse = {
  name: string
  ok: boolean
  data?: unknown
  error?: { code: string; message: string } | null
}

export type ToolConfirmBody = {
  name: ConfirmToolName
  args: Record<string, unknown>
  input_revision: number
  confirmed?: boolean
  config_revision?: number
  source_ask_seq?: number
  run_id?: string
  plan_revision?: number
}

export function confirmTool(api: ApiClient, conversationId: string, body: ToolConfirmBody) {
  return api.post<ToolConfirmResponse>(
    `/conversations/${conversationId}/tools/confirm`,
    { confirmed: true, ...body },
  )
}
