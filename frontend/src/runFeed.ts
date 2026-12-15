import { coverageLabels, isActive, type Coverage, type Workflow } from './contracts'
import { streamUrl } from './streamUrl'

type Draft = NonNullable<Workflow['planning_draft']>
type RecordValue = Record<string, unknown>
const record = (value: unknown): value is RecordValue => typeof value === 'object' && value !== null && !Array.isArray(value)
const count = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 200

function readDraft(value: unknown): Draft | undefined {
  if (!record(value) || !Array.isArray(value.allocations) || value.allocations.length > 4) return
  const total = value.total_files
  if (total != null && !count(total)) return
  const allocations: Draft['allocations'] = []
  for (const row of value.allocations) {
    if (!record(row) || typeof row.category !== 'string' || !Object.hasOwn(coverageLabels, row.category) ||
        !count(row.count) || allocations.some(item => item.category === row.category)) return
    allocations.push({ category: row.category as Coverage, count: row.count })
  }
  if ((!allocations.length && total == null) || allocations.reduce((sum, row) => sum + row.count, 0) > (total ?? 200)) return
  return total == null ? { allocations } : { total_files: total, allocations }
}

function draftFor(flow: Workflow, event: RecordValue): Draft | undefined {
  const { run } = flow
  const attempt = flow.attempts.at(-1)
  const payload = event.payload
  if (event.kind !== 'planning.draft' || event.seq !== run.last_event_seq + 1 || event.run_version !== run.version ||
      run.execution_mode !== 'planning' || run.stage !== 'S2' || run.status !== 'RUNNING' ||
      !record(payload) || payload.stage !== run.stage || payload.status !== run.status ||
      attempt?.stage !== 'S2' || attempt.status !== 'RUNNING' || payload.attempt_no !== attempt.number) return
  return readDraft(payload.planning_draft)
}

interface RunFeedOptions {
  id: string
  read: (signal: AbortSignal) => Promise<Workflow>
  show: (workflow: Workflow) => void
  connection: (label: string) => void
  error: (cause: unknown) => void
}

export function createRunFeed({ id, read, show, connection, error }: RunFeedOptions) {
  const controller = new AbortController()
  let flow: Workflow | undefined
  let source: EventSource | undefined
  let poll: ReturnType<typeof setInterval> | undefined
  let scheduled: ReturnType<typeof setTimeout> | undefined
  let pending: Promise<void> | undefined
  let reread = false
  let newest = 0
  let cursorReset = 0

  function stopPolling() {
    clearInterval(poll)
    poll = undefined
  }

  function startPolling() {
    connection('定时刷新')
    poll ??= setInterval(() => { void refresh() }, 5000)
  }

  function closeSource() {
    source?.close()
    source = undefined
  }

  function scheduleRefresh(force = false) {
    if (pending) {
      reread ||= force
    } else {
      // A single DB transition can emit several adjacent events, including an approval card.
      scheduled ??= setTimeout(() => { void refresh() }, 16)
    }
  }

  function subscribe(after: number) {
    const stream = new EventSource(streamUrl('/api/v1/runs/' + id + '/events/stream?after=' + after), {
      withCredentials: true,
    })
    source = stream
    connection('连接中')
    stream.addEventListener('run_event', (event: MessageEvent<string>) => {
      if (source !== stream || !flow) return
      let item: unknown
      try { item = JSON.parse(event.data) } catch { scheduleRefresh(true); return }
      if (!record(item) || typeof item.seq !== 'number' || !Number.isSafeInteger(item.seq) || item.seq < 1) {
        scheduleRefresh(true)
        return
      }
      if (item.run_id !== id || item.seq <= newest) return
      newest = item.seq
      const draft = draftFor(flow, item)
      if (draft) {
        flow = { ...flow, run: { ...flow.run, last_event_seq: item.seq }, planning_draft: draft }
        show(flow)
      } else {
        scheduleRefresh()
      }
    })
    stream.addEventListener('snapshot_required', () => {
      if (source !== stream) return
      // The server may have reset the cursor. Reopen from the newly read snapshot.
      closeSource()
      cursorReset++
      newest = 0
      void refresh(true)
    })
    stream.onopen = () => {
      if (source !== stream) return
      stopPolling()
      connection('实时更新')
    }
    stream.onerror = () => {
      if (source !== stream) return
      if (stream.readyState === EventSource.CLOSED) closeSource()
      startPolling()
    }
  }

  async function readUntilCurrent() {
    do {
      reread = false
      const seenAtStart = newest
      const generation = cursorReset
      try {
        const value = await read(controller.signal)
        if (controller.signal.aborted) return
        if (generation !== cursorReset) continue
        if (value.run.id !== id) throw Error('读取的运行记录与当前任务不符。')
        // A draft can arrive after the DB read but before its response. Keep the newer view.
        if (!flow || newest === 0 || value.run.last_event_seq >= flow.run.last_event_seq) {
          flow = value
          show(flow)
        }
        newest = Math.max(newest, value.run.last_event_seq)
        if (!isActive(flow.run.status) || flow.run.execution_mode === 'record_only') {
          closeSource()
          stopPolling()
          connection('')
          return
        }
        if (!source) subscribe(flow.run.last_event_seq)
        if (newest > seenAtStart && newest > flow.run.last_event_seq) reread = true
      } catch (cause) {
        if (!controller.signal.aborted) {
          closeSource()
          startPolling()
          error(cause)
        }
        return
      }
    } while (reread && !controller.signal.aborted)
  }

  function refresh(forceIfPending = false): Promise<void> {
    clearTimeout(scheduled)
    scheduled = undefined
    if (controller.signal.aborted) return Promise.resolve()
    if (pending) {
      reread ||= forceIfPending
    } else {
      pending = readUntilCurrent().finally(() => { pending = undefined })
    }
    return pending
  }

  function close() {
    controller.abort()
    clearTimeout(scheduled)
    stopPolling()
    closeSource()
    connection('')
  }

  function afterWrite(through?: number) {
    if (through === undefined || !Number.isSafeInteger(through) || through < 1) return refresh(true)
    if (flow && flow.run.last_event_seq >= through) return Promise.resolve()
    newest = Math.max(newest, through)
    return refresh()
  }

  return { refresh, afterWrite, close }
}
