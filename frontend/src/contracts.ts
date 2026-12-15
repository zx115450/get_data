export interface Identity {
  id: string
  username: string
  role: 'user' | 'admin'
  csrf_token: string
}

export interface PersonalModel {
  id: number
  base_url: string
  model: string
}

export interface Usage {
  calls: number
  total_tokens: number
  input_tokens: number
  output_tokens: number
  unknown_calls: number
}

export interface PersonalUsage {
  totals: Usage
  models: (Usage & { model: string; kind: 'ask' | 'plan' })[]
}

export interface AdminUsage {
  users: (Usage & { user_id: string; username: string; role: Identity['role']; enabled: boolean })[]
  total_users: number
}

export interface Problem {
  id: string
  title: string
  current_revision: number
}

export interface Materials {
  statement: string
  input_description: string
  output_description: string
  standard_source: string
  generator_source: string
  validator_source: string
  language: 'cpp' | 'python'
  time_limit_ms: number | null
  memory_limit_mb: number | null
}

export interface Revision {
  number: number
  digest: string
  materials: Materials
}

export interface Conversation {
  id: string
  title: string
  problem_id: string
  created_at: string
}

export type MaterialField = 'statement' | 'input_description' | 'output_description'
export type AskChoices = {
  type: 'choices'
  purpose: 'clarify' | 'plan' | 'start' | 'statement' | 'input_description' | 'output_description' | 'materials' | 'resume'
  options: Choice[]
}
export type Message = {
  seq: number
  role: 'user' | 'assistant'
  blocks: ({ type: 'text'; markdown: string } | { type: 'thinking'; markdown: string } | AskChoices)[]
  created_at: string
}

export interface AskTurn {
  id: string
  status: 'queued' | 'running' | 'completed' | 'failed'
  user_seq: number
  assistant_seq: number | null
  input_revision?: number | null
}

export type Status = 'QUEUED' | 'RUNNING' | 'WAITING_USER' | 'PAUSING' | 'PAUSED' |
  'CANCELLING' | 'CANCELLED' | 'INTERRUPTED' | 'FAILED' | 'PREVIEW_DONE' | 'PLAN_READY'
export interface PlanningConfig {
  id: number
  model: string
  destination: string
  data_scope: string[]
  scope_version: string
  max_calls: 1
  max_output_tokens: number
}
export type Run = {
  id: string
  input_revision: number
  goal: string
  execution_mode: 'preview' | 'record_only' | 'planning'
  status: Status
  stage: string
  version: number
  last_event_seq: number
  plan_revision: number | null
  error_code: string | null
}

export type Coverage = 'small' | 'boundary' | 'random' | 'stress'
export type Allocation = { total_files: number; allocations: { category: Coverage; count: number }[] }
export type Plan = Allocation & { comparison: 'tokens' | 'strict'; judge?: 'standard' | 'spj'; note: string;
  machine_range?: { edge_cases: string[]; special_constraints: string[] } | null;
  range_evidence?: Record<string, { field: string; quote: string }> | null }
export type PlanInfo = { number: number; plan: Plan; digest: string; reason: string | null; range_json_text: string | null }
export type Output = { title: string; details: string[]; plan: Plan | null }
export type Choice = { value: string; label: string; field?: MaterialField }
type QuestionBase = { id: string; label: string; context: string }
export type Question = QuestionBase & (
  { kind: 'number'; min_value: number; max_value: number } |
  { kind: 'text'; max_length: number } |
  { kind: 'single'; options: Choice[] } |
  { kind: 'multi'; options: Choice[]; min_choices: number; max_choices: number }
)
export type Answer = number | string | string[]
export type Decision = {
  id: string
  stage: string
  status: string
  fingerprint: string
  input_revision: number
  plan_revision: number | null
  card: { kind: 'questions'; title: string; questions: Question[] } |
    { kind: 'approval'; title: string; summary: Output; next_stage: string | null; next_action: string }
}
export type DecisionAction = { action: 'approve' } | { action: 'reject'; reason: string } |
  { action: 'answer'; answers: Record<string, Answer> } |
  { action: 'revise_plan'; allocation: Allocation; reason: string }
export interface Workflow {
  run: Run
  planning_draft?: { total_files?: number | null; allocations: { category: Coverage; count: number }[] } | null
  steps: { stage: string; title: string; status: string; output: Output | null }[]
  decisions: Decision[]
  plans: PlanInfo[]
  planning_usage: { status: string; input_tokens: number | null; output_tokens: number | null; feedback: string[] | null } | null
  attempts: { number: number; stage: string; status: string; created_at: string;
    ended_at: string | null; error_code: string | null }[]
}

export const coverageLabels: Record<Coverage, string> = {
  small: '小规模', boundary: '边界', random: '随机', stress: '压力',
}
export const stateLabels: Record<string, string> = {
  NOT_STARTED: '未开始', QUEUED: '排队中', RUNNING: '进行中', WAITING_USER: '待处理',
  PAUSING: '正在暂停', PAUSED: '已暂停', CANCELLING: '正在取消', CANCELLED: '已取消',
  FAILED: '失败', INTERRUPTED: '执行中断', PREVIEW_DONE: '演练完成', RECORD_ONLY: '历史记录',
  APPROVED: '已批准', PENDING: '待处理', ANSWERED: '已回答', SUPERSEDED: '已换版',
  INVALIDATED: '已失效', REJECTED: '已拒绝', COMPLETED: '阶段完成',
  PLAN_READY: '方案已审阅', NOT_IN_SCOPE: '不在本次规划范围',
}
export const isActive = (status: Status) => !['CANCELLED', 'FAILED', 'PREVIEW_DONE', 'PLAN_READY'].includes(status)

const runErrors: Record<string, string> = {
  PLANNING_NEEDS_DETAILS: '资料还不完整。请补充以下信息后重新创建任务。',
  MODEL_CALL_UNCERTAIN: '请求结果或费用未知，不会自动重发。',
  MODEL_CALL_NOT_SENT: '请求未发送，请重新创建任务。',
  MODEL_PLAN_INVALID: '方案未通过校验，请检查题目条件后重试。',
  MODEL_PLAN_STRUCTURE_INVALID: '方案格式、范围或用例分配不符合本次规划要求，请审阅要求后重试。',
  MODEL_PLAN_EVIDENCE_INVALID: '方案引用校验未通过，请重试。',
  PLANNING_INPUT_LIMIT: '资料超出发送上限，未发起请求。请缩短后重试。',
  CHECKPOINT_INVALID: '无法恢复当前任务，请重新创建。',
  PLANNING_SCOPE_CHANGED: '规划配置已变更，请重新创建任务。',
  STAGE_ATTEMPT_LIMIT: '已达尝试次数上限，请重新创建任务。',
}
export const runErrorMessage = (code: string) => runErrors[code] ?? `任务未完成（${code}）`
