import { stateLabels } from './contracts'

export type Span = {
  span_id: string; parent_span_id: string | null; name: string; source: string; status: string
  started_at: string | null; ended_at: string | null; attributes: Record<string, string | number | boolean | null>
}
export type TraceReport = { trace_id: string; request_id: string | null; status: string; spans: Span[] }
export type TraceNode = { span: Span; children: TraceNode[] }
export type SourceAsk = { seq: number; traceId: string }

export function sourceAsk(report: TraceReport): SourceAsk | undefined {
  const root = report.spans.find(span => span.name === 'run' && span.parent_span_id === null)
  const seq = root?.attributes.source_ask_seq
  const traceId = root?.attributes.source_ask_trace_id
  if (typeof seq === 'number' && Number.isSafeInteger(seq) && seq > 0 &&
      typeof traceId === 'string' && /^[a-f0-9]{32}$/.test(traceId)) return { seq, traceId }
}

export function rootsOf(spans: Span[]): TraceNode[] {
  const nodes = new Map(spans.map(span => [span.span_id, { span, children: [] as TraceNode[] }]))
  const roots: TraceNode[] = []
  for (const node of nodes.values()) {
    const parent = node.span.parent_span_id && nodes.get(node.span.parent_span_id)
    if (parent) parent.children.push(node)
    else roots.push(node)
  }
  return roots
}

const names: Record<string, string> = {
  ask: 'Ask 提问', run: '任务运行', 'api.submit': '提交请求', 'ask.worker': '处理提问',
  'model.call': '模型调用', 'model.reservation': '预留模型调用', 'stage.attempt': '执行阶段',
  'user.questions': '澄清问题', 'user.approval': '用户审批', 'run.transition': '状态变更',
  'artifact.archive': '归档制品',
}
const statuses: Record<string, string> = {
  OK: '成功', ERROR: '失败', UNKNOWN: '结果未知', UNSET: '未记录', COMPLETED: '已完成',
  SENDING: '发送中', RETURNED: '已返回', RESERVED: '已预留',
  ACCEPTED: '已受理', DISPATCHED: '已派发', NOT_SENT: '未发送', STORED: '已归档',
}
export const spanName = (name: string) => names[name] ?? name
export const statusName = (status: string) => statuses[status.toUpperCase()] ?? stateLabels[status.toUpperCase()] ?? status

export function duration(span: Span) {
  if (!span.started_at || !span.ended_at) return '耗时未记录'
  // PostgreSQL timestamps can have six fractional digits. Date.parse retains only three.
  const remainder = (iso: string) => Number('0.' + (iso.match(/\.\d{3}(\d+)/)?.[1] ?? '0'))
  const ms = Date.parse(span.ended_at) - Date.parse(span.started_at) + remainder(span.ended_at) - remainder(span.started_at)
  if (!Number.isFinite(ms) || ms < 0) return '耗时未记录'
  if (ms > 0 && ms < 1) return '少于 1 毫秒'
  if (ms < 1000) return `${Math.round(ms)} 毫秒`
  if (ms < 60_000) return `${(ms / 1000).toLocaleString('zh-CN', { maximumFractionDigits: 2 })} 秒`
  return `${Math.floor(ms / 60_000)} 分 ${Math.floor(ms / 1000) % 60} 秒`
}
