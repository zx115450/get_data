<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, provide, ref, watch, watchEffect } from 'vue'
import { ApiClient, ApiError } from './api'
import type { AskTurn, Choice, MaterialField, Message, PlanningConfig } from './contracts'
import { choiceRailKey, type ChoiceRailModel } from './choiceRail'
import { insertSuggestion, type Insertion } from './suggestion'
import { readMessageWindow } from './messageHistory'
import { streamUrl } from './streamUrl'
import { confirmTool } from './toolConfirm'
import { usePaneHeight } from './paneResize'
import AskContextPreview from './AskContextPreview.vue'
import ChoiceRail from './ChoiceRail.vue'
import MarkdownView from './MarkdownView.vue'
import ModelReceipt from './ModelReceipt.vue'
import TracePanel from './TracePanel.vue'
import type { TraceReport } from './traceReport'
import type { WorkspaceNote } from './workspaceNote'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  api: ApiClient; conversation: string; revision: number; activeRun: boolean;
  configEpoch: number; note: WorkspaceNote; flowLabel?: string; seedDraft?: string
  newChatDisabled?: boolean
  railLocked?: boolean
  /** PLAN_READY run for resume confirm → enqueue_generation_stage */
  readyGeneration?: { runId: string; planRevision: number } | null
}>()
export type AskLive = {
  phase: 'idle' | 'thinking' | 'streaming' | 'failed'
  status: string
}
export type ToolDoneEvent = {
  name: 'patch_materials' | 'enqueue_plan' | 'enqueue_generation_stage'
  data?: unknown
}
const emit = defineEmits<{
  expired: []
  adopt: [text: string, sourceSeq?: number]
  start: [text: string, sourceSeq?: number]
  resume: [stage: 'generator' | 'validator' | 'pack', sourceSeq?: number]
  replaceStatement: [text: string]
  replaceMaterial: [field: MaterialField, text: string]
  replaceMaterials: [updates: Partial<Record<MaterialField, string>>]
  toolDone: [event: ToolDoneEvent]
  stop: []
  preview: []
  settings: []
  live: [AskLive]
  seeded: []
  newChat: []
}>()
const base = `/conversations/${props.conversation}`
const decisionPane = usePaneHeight({
  key: 'chat.decisionHeight', min: 160, max: 560, defaultHeight: 280, invert: true,
})
const railPane = usePaneHeight({
  key: 'chat.railHeight', min: 140, max: 420, defaultHeight: 220, invert: true,
})
const composerPane = usePaneHeight({
  key: 'chat.composerHeight', min: 150, max: 460, defaultHeight: 210, invert: true,
})
const lifetime = new AbortController()
const messages = ref<Message[]>([])
const config = ref<PlanningConfig | null>(null)
const configError = ref('')
const historyError = ref('')
const error = ref('')
const draft = ref('')
const includeHistory = ref(true)
const attachedVersion = ref<number | null>(null)
const previewDigest = ref<string | null>(null)
// A request whose HTTP response was lost may already have been queued with this preview.
let uncertainPreview: { scope: string; digest: string } | undefined
watch(() => [props.note.saved?.version, props.note.stale] as const, ([version, stale]) => {
  if (attachedVersion.value !== null && (stale || version !== attachedVersion.value)) attachedVersion.value = null
}, { flush: 'sync' })
const loading = ref(true)
const posting = ref<'ask' | 'note' | null>(null)
const stopping = ref(false)
const pendingText = ref('')
const awaitingReply = ref(false)
const recoverable = ref<string[]>([])
const streaming = ref(false)
const status = ref('')
/** Full text received from SSE, including any thinking markers. */
const received = ref('')
/** Answer portion, without the model's thinking. */
const answerText = ref('')
const thinkLive = ref('')
/** Smoothly revealed prefix shown in the live reply bubble. */
const partial = ref('')
const turnFailure = ref('')
const turn = ref<AskTurn | null>(null)
let optimisticSeq = -1
const log = ref<HTMLElement>()
const thinkLiveEl = ref<HTMLElement>()
const streamBubbleEl = ref<HTMLElement>()
const composer = ref<{ focus: () => void; textarea?: HTMLTextAreaElement }>()
watch(() => props.seedDraft, text => {
  if (!text?.trim()) return
  draft.value = text
  emit('seeded')
  void nextTick(() => composer.value?.focus())
})
const direction = ref<Choice>()
const filled = ref<(Insertion & { value: string })>()
const externalRail = ref<ChoiceRailModel | null>(null)
const railCursor = ref(0)
provide(choiceRailKey, {
  set(model) { externalRail.value = model },
})
let stream: EventSource | undefined
let configRead = 0
const pinned = ref(true)
const hasOlder = ref(false)
const readingOlder = ref(false)
const olderError = ref('')
let cursor = 0
let scrollFrame = 0
let revealTimer = 0
let logSize: ResizeObserver | undefined
const askBusy = computed(() => !!posting.value || awaitingReply.value || streaming.value ||
  turn.value?.status === 'running' || turn.value?.status === 'queued')
const confirming = ref(false)
const busy = computed(() => loading.value || askBusy.value || confirming.value || !!historyError.value)
const canStop = computed(() => askBusy.value || props.activeRun)
const livePhase = computed<AskLive['phase']>(() => {
  if (turnFailure.value && !answerText.value.trim() && !partial.value.trim() && !thinkLive.value.trim()) return 'failed'
  if (answerText.value.trim() || partial.value.trim()) return 'streaming'
  if (thinkLive.value.trim() || awaitingReply.value || posting.value === 'ask' || streaming.value ||
      turn.value?.status === 'queued' || turn.value?.status === 'running') return 'thinking'
  if (turnFailure.value) return 'failed'
  return 'idle'
})
watchEffect(() => {
  emit('live', {
    phase: livePhase.value,
    status: turnFailure.value || status.value ||
      (livePhase.value === 'thinking' ? 'Thinking...' : livePhase.value === 'streaming' ? '正在回复…' : ''),
  })
})
watch(livePhase, () => { void nextTick(follow) })

function stopReveal() {
  if (revealTimer) {
    clearTimeout(revealTimer)
    revealTimer = 0
  }
}

function clearLiveText() {
  stopReveal()
  received.value = ''
  answerText.value = ''
  thinkLive.value = ''
  partial.value = ''
}

function flushReveal() {
  stopReveal()
  partial.value = answerText.value
}

/** Reveal tokens slowly so the answer reads as a live stream. */
function queueReveal() {
  if (revealTimer) return
  const tick = () => {
    const target = [...answerText.value]
    const shown = [...partial.value]
    if (shown.length >= target.length) {
      partial.value = answerText.value
      revealTimer = 0
      follow()
      return
    }
    const lag = target.length - shown.length
    const step = lag > 180 ? Math.ceil(lag / 24) : lag > 36 ? 3 : 1
    partial.value = target.slice(0, shown.length + step).join('')
    follow()
    revealTimer = window.setTimeout(tick, lag > 36 ? 16 : 22)
  }
  revealTimer = window.setTimeout(tick, 32)
}

function splitStream(raw: string) {
  if (!raw.includes('\u001e')) return { think: '', answer: raw }
  let think = ''
  let answer = ''
  const parts = raw.split('\u001e')
  answer += parts[0]
  for (const part of parts.slice(1)) {
    if (part.startsWith('T')) think += part.slice(1)
    else if (part.startsWith('A')) answer += part.slice(1)
  }
  return { think, answer }
}

function setReceived(text: string) {
  received.value = text
  const parts = splitStream(text)
  answerText.value = parts.answer
  thinkLive.value = parts.think
  if (!partial.value && (parts.answer || parts.think)) status.value = parts.answer ? '正在回复…' : '思考中…'
  queueReveal()
}

function paintNow() {
  return new Promise<void>(resolve => {
    requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
  })
}

function failed(cause: unknown): string {
  if (cause instanceof ApiError && cause.status === 401) emit('expired')
  return cause instanceof Error ? cause.message : '请求失败，请重试。'
}

function textOf(item: Message) {
  return item.blocks.flatMap(block => block.type === 'text' ? [block.markdown] : []).join('\n')
}

/** Ask turn revision may be missing on older/idempotent replies; treat as current materials. */
function askRevisionMatches() {
  const rev = turn.value?.input_revision
  return rev == null || rev === props.revision
}

function currentReply(item: Message) {
  return item.role === 'assistant' && turn.value?.status === 'completed' &&
    turn.value.assistant_seq === item.seq && askRevisionMatches()
}

/**
 * Show the materials confirm card whenever this reply still offers a write.
 * Collapsing to「历史写入题面」with no button made「美化题面」look like it never asked for confirmation.
 */
function canConfirmMaterials(item: Message) {
  if (item.role !== 'assistant' || props.activeRun || appliedMaterialSeq.value.has(item.seq)) return false
  if (!askRevisionMatches()) return false
  if (currentReply(item)) return true
  // Same completed turn after a soft mismatch, or newest assistant write-offer if turn was cleared.
  if (turn.value?.status === 'completed' && turn.value.assistant_seq === item.seq) return true
  if (turn.value && turn.value.assistant_seq != null && turn.value.assistant_seq !== item.seq) return false
  return !messages.value.some(entry => entry.seq > item.seq && entry.role === 'assistant')
}

let adoptionRead = 0
/** `false` means the lookup aborted (auth / hard error); `undefined` means no linkable source. */
async function resolveAskSourceSeq(item: Message): Promise<number | undefined | false> {
  if (turn.value?.status === 'completed' && turn.value.assistant_seq === item.seq && askRevisionMatches()) {
    return item.seq
  }
  try {
    const trace = await props.api.get<TraceReport>(`${base}/messages/${item.seq}/trace`, lifetime.signal)
    const ask = trace.spans.find(span => span.name === 'ask' && span.parent_span_id === null)
    if (ask?.status === 'completed' && ask.attributes.input_revision === props.revision) return item.seq
  } catch (cause) {
    if (cause instanceof ApiError && cause.status === 401) { emit('expired'); return false }
    if (!(cause instanceof ApiError && cause.status === 404)) {
      if (!lifetime.signal.aborted) error.value = failed(cause)
      return false
    }
  }
  return undefined
}

/** Fill the planning draft only (manual edit before submit). */
async function adoptReply(item: Message, text: string) {
  const read = ++adoptionRead
  const sourceSeq = await resolveAskSourceSeq(item)
  if (sourceSeq === false || read !== adoptionRead || lifetime.signal.aborted || busy.value || props.activeRun) return
  emit('adopt', text.trim(), sourceSeq)
  status.value = '已填入测试目标，可在上方修改后创建任务'
  void nextTick(() => flowAnchor.value?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }))
}

/** Immediately create a formal planning run from this Ask reply via tools/confirm. */
async function startFromReply(item: Message, text: string) {
  const body = text.trim()
  if (!body || props.activeRun || busy.value) return
  const read = ++adoptionRead
  const sourceSeq = await resolveAskSourceSeq(item)
  if (sourceSeq === false || read !== adoptionRead || lifetime.signal.aborted || busy.value || props.activeRun) return
  await enqueuePlan(body, typeof sourceSeq === 'number' ? sourceSeq : undefined)
}
const flowAnchor = ref<HTMLElement>()

function replaceStatement(text: string) {
  replaceMaterial('statement', text)
}

function replaceMaterial(field: MaterialField, text: string) {
  const body = text.trim()
  const limit = field === 'statement' ? 80000 : 24000
  if (!body || busy.value || body.length > limit) return
  emit('replaceMaterials', { [field]: body })
}

const replacePurposes = new Set(['statement', 'input_description', 'output_description', 'materials'])
const appliedMaterialSeq = ref(new Set<number>())

function materialFieldOf(purpose: string, option: Choice): MaterialField | null {
  if (option.field === 'statement' || option.field === 'input_description' || option.field === 'output_description') {
    return option.field
  }
  if (purpose === 'statement' || purpose === 'input_description' || purpose === 'output_description') {
    return purpose
  }
  return null
}

function materialLabel(field: MaterialField) {
  return field === 'statement' ? '题面' : field === 'input_description' ? '输入说明' : '输出说明'
}

function collectMaterialUpdates(purpose: string, options: Choice[]): Partial<Record<MaterialField, string>> {
  const updates: Partial<Record<MaterialField, string>> = {}
  for (const option of options) {
    const field = materialFieldOf(purpose, option)
    if (!field) continue
    const body = option.value.trim()
    const limit = field === 'statement' ? 80000 : 24000
    if (!body || body.length > limit) continue
    updates[field] = body
  }
  return updates
}

async function runConfirm(
  label: string,
  work: () => Promise<ToolDoneEvent>,
) {
  if (confirming.value) return
  confirming.value = true
  status.value = label
  error.value = ''
  try {
    const done = await work()
    emit('toolDone', done)
    status.value = '已确认'
    void nextTick(() => flowAnchor.value?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }))
  } catch (cause) {
    if (cause instanceof ApiError && cause.status === 401) emit('expired')
    else error.value = cause instanceof Error ? cause.message : '确认执行失败。'
    status.value = ''
  } finally {
    confirming.value = false
  }
}

async function enqueuePlan(goal: string, sourceSeq?: number) {
  const body = goal.trim()
  if (!body || body.length > 8000) return
  await runConfirm('已确认，正在创建规划任务…', async () => {
    const planning = await props.api.get<PlanningConfig>('/planning-config')
    const result = await confirmTool(props.api, props.conversation, {
      name: 'enqueue_plan',
      args: { goal: body },
      input_revision: props.revision,
      config_revision: planning.id,
      ...(sourceSeq != null ? { source_ask_seq: sourceSeq } : {}),
    })
    return { name: 'enqueue_plan', data: result.data }
  })
}

function confirmMaterials(seq: number, purpose: string, options: Choice[]) {
  if (props.activeRun || busy.value || appliedMaterialSeq.value.has(seq)) return
  const updates = collectMaterialUpdates(purpose, options)
  const fields = Object.keys(updates) as MaterialField[]
  if (!fields.length) return
  const names = fields.map(materialLabel).join('、')
  void runConfirm(`已确认，正在写入${names}…`, async () => {
    const result = await confirmTool(props.api, props.conversation, {
      name: 'patch_materials',
      args: { fields: updates },
      input_revision: props.revision,
    })
    appliedMaterialSeq.value = new Set(appliedMaterialSeq.value).add(seq)
    return { name: 'patch_materials', data: result.data }
  })
}

function confirmStart(seq: number, goal: string) {
  if (props.activeRun || busy.value || !goal.trim()) return
  void enqueuePlan(goal.trim(), seq)
}

function confirmResume(stage: 'generator' | 'validator' | 'pack') {
  if (props.activeRun || busy.value) return
  const ready = props.readyGeneration
  if (!ready) {
    error.value = '还没有可沿用的已批准方案。'
    return
  }
  void runConfirm('已确认，正在接上已有资料…', async () => {
    const result = await confirmTool(props.api, props.conversation, {
      name: 'enqueue_generation_stage',
      args: { entry: stage },
      input_revision: props.revision,
      run_id: ready.runId,
      plan_revision: ready.planRevision,
    })
    return { name: 'enqueue_generation_stage', data: result.data }
  })
}

/** Confirm the current start / resume / materials card with Enter (when no choice rail). */
function confirmPendingToolCard(): boolean {
  if (props.activeRun || busy.value || draft.value.trim()) return false
  for (let index = messages.value.length - 1; index >= 0; index -= 1) {
    const item = messages.value[index]
    if (item.role !== 'assistant') continue
    const block = item.blocks.find(entry => entry.type === 'choices')
    if (!block || block.type !== 'choices') continue
    if (block.purpose === 'start' && currentReply(item) && block.options[0]?.value) {
      confirmStart(item.seq, block.options[0].value)
      return true
    }
    if (block.purpose === 'resume' && currentReply(item)) {
      const stage = block.options[0]?.value
      if (stage === 'generator' || stage === 'validator' || stage === 'pack') {
        confirmResume(stage)
        return true
      }
    }
    if (replacePurposes.has(block.purpose) && canConfirmMaterials(item)) {
      confirmMaterials(item.seq, block.purpose, block.options)
      return true
    }
    break
  }
  return false
}

/** purpose → Tool registry name (Phase 2 confirm cards). */
function toolNameOf(purpose: string) {
  if (purpose === 'start') return 'enqueue_plan'
  if (purpose === 'resume') return 'enqueue_generation_stage'
  if (replacePurposes.has(purpose)) return 'patch_materials'
  return null
}

function clarify(option: Choice) {
  if (busy.value) return
  const insertion = insertSuggestion(draft.value, option.value, filled.value)
  if (insertion.after.length > 8000) {
    error.value = '加入该选项后超过 8000 字，请先缩短提问。'
  } else {
    error.value = ''
    draft.value = insertion.after
    filled.value = { ...insertion, value: option.value }
  }
  void nextTick(() => composer.value?.focus())
}

function put(item: Message) {
  const index = messages.value.findIndex(value => value.seq === item.seq)
  if (index < 0) {
    messages.value.push(item)
    messages.value.sort((a, b) => a.seq - b.seq)
  } else messages.value[index] = item
}

function trackScroll() {
  const el = log.value
  if (el?.clientHeight) pinned.value = el.scrollHeight - el.scrollTop - el.clientHeight < 32
}

function stickEnd(el: HTMLElement | null | undefined) {
  if (el?.clientHeight) el.scrollTop = el.scrollHeight
}

function stickStreamEnds() {
  stickEnd(thinkLiveEl.value)
  stickEnd(streamBubbleEl.value)
}

function follow() {
  if (!pinned.value || scrollFrame) return
  scrollFrame = requestAnimationFrame(() => {
    scrollFrame = 0
    const el = log.value
    if (pinned.value && el?.clientHeight) el.scrollTop = el.scrollHeight
    stickStreamEnds()
  })
}

watch([thinkLive, partial], () => {
  if (!pinned.value) return
  void nextTick(() => {
    stickStreamEnds()
    follow()
  })
})
async function readConfig() {
  const read = ++configRead
  configError.value = ''
  config.value = null
  try {
    const result = await props.api.get<PlanningConfig>('/planning-config', lifetime.signal)
    if (read === configRead && !lifetime.signal.aborted) config.value = result
  } catch (cause) { if (read === configRead && !lifetime.signal.aborted) configError.value = failed(cause) }
}

const askRail = computed((): ChoiceRailModel | null => {
  if (props.railLocked) return null
  for (let index = messages.value.length - 1; index >= 0; index -= 1) {
    const item = messages.value[index]
    if (!currentReply(item)) continue
    const block = item.blocks.find(entry => entry.type === 'choices')
    if (!block || block.type !== 'choices') continue
    if (block.purpose === 'start' || block.purpose === 'resume' || replacePurposes.has(block.purpose)) return null
    const locked = busy.value || (block.purpose === 'plan' && props.activeRun)
    if (block.purpose === 'clarify') {
      return {
        id: `ask-${item.seq}-clarify`,
        question: '选择答复',
        hint: '回车填入提问框，还可继续改再发送',
        actionLabel: '填入',
        disabled: locked,
        options: block.options.map(option => ({
          id: option.value,
          label: option.label,
          recommend: filled.value?.value === option.value && filled.value.after === draft.value,
        })),
        confirm(id) {
          const option = block.options.find(entry => entry.value === id)
          if (option) clarify(option)
        },
      }
    }
    if (block.purpose === 'plan') {
      return {
        id: `ask-${item.seq}-plan`,
        question: '选择规划方向',
        hint: props.activeRun ? '当前任务结束后再创建' : '回车后直接创建规划任务',
        actionLabel: '创建规划',
        disabled: locked || props.activeRun,
        options: block.options.map(option => ({
          id: option.value,
          label: option.label,
          hint: option.value.length > 48 ? `${option.value.slice(0, 48)}…` : option.value,
          recommend: direction.value?.value === option.value,
        })),
        confirm(id) {
          const option = block.options.find(entry => entry.value === id)
          if (!option || props.activeRun || busy.value) return
          direction.value = option
          void startFromReply(item, option.value)
        },
      }
    }
  }
  return null
})

const activeRail = computed(() => {
  if (props.railLocked) return null
  return externalRail.value ?? askRail.value
})

function confirmRail(id: string) {
  const rail = activeRail.value
  if (!rail || rail.disabled) return
  const option = rail.options.find(item => item.id === id)
  if (!option || option.disabled) return
  rail.confirm(id)
}

function moveRail(delta: number) {
  const rail = activeRail.value
  if (!rail) return
  const enabled = rail.options.map((option, index) => ({ option, index })).filter(item => !item.option.disabled)
  if (!enabled.length) return
  const at = Math.max(0, enabled.findIndex(item => item.index === railCursor.value))
  railCursor.value = enabled[(at + delta + enabled.length) % enabled.length].index
}

function confirmRailAtCursor() {
  const rail = activeRail.value
  if (!rail || rail.disabled) return false
  const index = Math.min(Math.max(0, railCursor.value), rail.options.length - 1)
  const option = rail.options[index]
  if (!option || option.disabled) return false
  confirmRail(option.id)
  return true
}

/** True when Enter/arrows should drive the choice rail instead of the focused field. */
function railHotkeysArmed(target: EventTarget | null) {
  const rail = activeRail.value
  if (!rail || rail.disabled || draft.value.trim()) return false
  if (!(target instanceof HTMLElement)) return true
  if (target.closest('.choice-rail')) return true
  if (target.closest('.chat-composer')) return true
  // Focus is in another field (e.g. 测试目标) — don't steal Enter/typing.
  if (target.closest('textarea, input, [contenteditable="true"]')) return false
  return true
}

function handleRailHotkey(event: KeyboardEvent): boolean {
  if (!railHotkeysArmed(event.target) || event.isComposing) return false
  if (event.key === 'ArrowDown' || event.key === 'ArrowRight') {
    event.preventDefault()
    moveRail(1)
    return true
  }
  if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') {
    event.preventDefault()
    moveRail(-1)
    return true
  }
  if (/^[1-9]$/.test(event.key)) {
    const index = Number(event.key) - 1
    const option = activeRail.value?.options[index]
    if (option && !option.disabled) {
      event.preventDefault()
      railCursor.value = index
      confirmRail(option.id)
      return true
    }
  }
  if ((event.key === 'Enter' || event.key === 'NumpadEnter') && !event.shiftKey) {
    event.preventDefault()
    confirmRailAtCursor()
    return true
  }
  return false
}

function onComposerKeydown(event: KeyboardEvent) {
  if (handleRailHotkey(event)) return
  if (event.key !== 'Enter' && event.key !== 'NumpadEnter') return
  if (event.shiftKey || event.isComposing) return
  // Decision dock owns Enter when the ask box is empty (confirm current step).
  if (props.railLocked && !draft.value.trim()) {
    event.preventDefault()
    return
  }
  if (!draft.value.trim() && confirmPendingToolCard()) {
    event.preventDefault()
    return
  }
  event.preventDefault()
  if (!askBusy.value) void send('ask')
}

/** Choice rail + tool-confirm Enter when focus is not inside another text field. */
function onWindowRailKeydown(event: KeyboardEvent) {
  if (!(event.target instanceof HTMLElement)) return
  if (event.target.closest('.chat-composer, .choice-rail')) return
  if (handleRailHotkey(event)) return
  if ((event.key === 'Enter' || event.key === 'NumpadEnter') && !event.shiftKey && !event.isComposing) {
    if (event.target.closest('textarea, input, [contenteditable="true"]')) return
    if (confirmPendingToolCard()) event.preventDefault()
  }
}

async function stopWork() {
  if (stopping.value || !canStop.value) return
  stopping.value = true
  error.value = ''
  try {
    const active = turn.value
    if (active && (active.status === 'queued' || active.status === 'running' || streaming.value)) {
      closeStream()
      try {
        const stopped = await props.api.post<AskTurn>(`${base}/ask/${active.id}/cancel`, {})
        if (!lifetime.signal.aborted) {
          turn.value = stopped
          turnFailure.value = '已停止本轮回答。'
          status.value = ''
          streaming.value = false
          finishAwaiting()
        }
      } catch (cause) {
        if (!lifetime.signal.aborted) {
          turn.value = { ...active, status: 'failed' }
          turnFailure.value = failed(cause)
          status.value = ''
          finishAwaiting()
        }
      }
    }
    if (props.activeRun) emit('stop')
  } finally {
    stopping.value = false
  }
}
watch(() => props.configEpoch, readConfig)
watch(() => props.activeRun, running => {
  if (running && status.value.includes('创建规划')) status.value = ''
})

function closeStream() {
  stream?.close()
  stream = undefined
  streaming.value = false
}

function finishAwaiting() {
  awaitingReply.value = false
}

function watchTurn(value: AskTurn) {
  closeStream()
  if (turn.value?.id !== value.id) {
    clearLiveText()
    cursor = 0
  }
  turn.value = value
  direction.value = undefined
  filled.value = undefined
  turnFailure.value = ''
  awaitingReply.value = true
  const assistantSeq = value.assistant_seq
  if (value.status === 'completed' && assistantSeq !== null &&
      (assistantSeq < (messages.value[0]?.seq ?? 0) || messages.value.some(item => item.seq === assistantSeq))) {
    finishAwaiting()
    return
  }
  const source = new EventSource(streamUrl(`/api/v1${base}/ask/${value.id}/stream?after=${cursor}`), {
    withCredentials: true,
  })
  stream = source
  streaming.value = true
  status.value = received.value ? '正在接收后续回复…' : 'Thinking...'
  follow()
  let legacyOffset = 0
  let legacyPoints = 0
  function badEvent() {
    flushReveal()
    closeStream()
    finishAwaiting()
    status.value = '回复连接已断开，请重新连接此轮。'
  }
  source.onopen = () => {
    if (stream !== source) return
    legacyOffset = legacyPoints = 0
    status.value = received.value ? '正在接收后续回复…' : 'Thinking...'
  }
  source.addEventListener('reset', () => {
    if (stream !== source) return
    cursor = legacyOffset = legacyPoints = 0
    clearLiveText()
    status.value = 'Thinking...'
    follow()
  })
  source.addEventListener('delta', (event: MessageEvent<string>) => {
    if (stream !== source) return
    try {
      const data = JSON.parse(event.data)
      if (typeof data.text !== 'string') return badEvent()
      if (data.start === undefined && data.end === undefined) {
        // Legacy servers replay the whole answer. Keep the visible prefix while catching up.
        const previous = received.value.slice(legacyOffset, legacyOffset + data.text.length)
        legacyPoints += [...data.text].length
        if (previous !== data.text) {
          setReceived(received.value.slice(0, legacyOffset) + data.text)
          cursor = legacyPoints
        }
        legacyOffset += data.text.length
      } else {
        if (!Number.isSafeInteger(data.start) || !Number.isSafeInteger(data.end) || data.start < 0 ||
            data.start > cursor || data.end - data.start !== [...data.text].length) return badEvent()
        if (data.end <= cursor) return
        const next = received.value + (data.start === cursor ? data.text
          : [...data.text].slice(cursor - data.start).join(''))
        cursor = data.end
        setReceived(next)
      }
    } catch { badEvent() }
  })
  source.addEventListener('done', (event: MessageEvent<string>) => {
    if (stream !== source) return
    try {
      const data = JSON.parse(event.data)
      if (!data.message && (data.end !== cursor || typeof data.created_at !== 'string')) return badEvent()
      flushReveal()
      const parts = splitStream(received.value)
      const item: Message = data.message ?? { seq: data.seq, role: 'assistant', created_at: data.created_at,
        blocks: [
          ...(parts.think.trim() ? [{ type: 'thinking' as const, markdown: parts.think }] : []),
          { type: 'text' as const, markdown: parts.answer || partial.value },
          ...(data.choices ? [data.choices] : []),
        ] }
      if (item?.role !== 'assistant' || !Number.isInteger(item.seq) || !Array.isArray(item.blocks)) return badEvent()
      put(item)
      clearLiveText()
      status.value = ''
      turn.value = { ...value, status: 'completed', assistant_seq: item.seq,
        input_revision: value.input_revision ?? props.revision }
      finishAwaiting()
      closeStream()
      follow()
      // Phase 2: start / resume / materials require an explicit confirm click (no auto-emit).
    } catch { badEvent() }
  })
  source.addEventListener('failed', (event: MessageEvent<string>) => {
    if (stream !== source) return
    try {
      const data = JSON.parse(event.data)
      if (data.code === 'AUTH_REQUIRED') emit('expired')
      flushReveal()
      turnFailure.value = typeof data.message === 'string' ? data.message : '本轮回复失败。'
      status.value = ''
      turn.value = { ...value, status: 'failed' }
      finishAwaiting()
      closeStream()
      follow()
    } catch { badEvent() }
  })
  source.onerror = () => {
    if (stream !== source) return
    if (source.readyState === EventSource.CLOSED) badEvent()
    else status.value = '连接中断，正在重新连接…'
  }
}

async function loadThread() {
  loading.value = true
  historyError.value = ''
  try {
    const [snapshot, latest] = await Promise.all([
      readMessageWindow(props.api, base, lifetime.signal),
      props.api.get<AskTurn | null>(`${base}/ask/latest`, lifetime.signal),
    ])
    // The new turn may have committed after the parallel history query read its snapshot.
    const page = latest && latest.user_seq > (snapshot.messages.at(-1)?.seq ?? 0)
      ? await readMessageWindow(props.api, base, lifetime.signal) : snapshot
    if (lifetime.signal.aborted) return
    if (!messages.value.length || (page.messages[0]?.seq ?? Infinity) <= messages.value[0].seq) hasOlder.value = page.has_older
    mergeHistory(page.messages)
    status.value = ''
    if (latest) watchTurn(latest)
    follow()
  } catch (cause) { if (!lifetime.signal.aborted) historyError.value = failed(cause) }
  finally { loading.value = false }
}

function mergeHistory(page: Message[]) {
  const bySeq = new Map(page.map(item => [item.seq, item]))
  for (const item of messages.value) bySeq.set(item.seq, item)
  messages.value = [...bySeq.values()].sort((a, b) => a.seq - b.seq)
}

async function loadOlder() {
  const first = messages.value[0]?.seq
  if (!first || !hasOlder.value || readingOlder.value) return
  readingOlder.value = true
  try {
    const page = await readMessageWindow(props.api, base, lifetime.signal, first)
    if (lifetime.signal.aborted) return
    const el = log.value
    const anchor = el?.querySelector('[data-seq]')
    const top = anchor?.getBoundingClientRect().top
    // Remove any prior error in the same render as the new page to preserve the reading position.
    olderError.value = ''
    hasOlder.value = page.has_older
    mergeHistory(page.messages)
    await nextTick()
    if (el && anchor && top !== undefined) {
      el.scrollTop += anchor.getBoundingClientRect().top - top
      trackScroll()
    }
  } catch (cause) { if (!lifetime.signal.aborted) olderError.value = failed(cause) }
  finally { readingOlder.value = false }
}

function removeOptimistic(seq: number) {
  const index = messages.value.findIndex(item => item.seq === seq)
  if (index >= 0) messages.value.splice(index, 1)
}

async function send(kind: 'ask' | 'note') {
  const original = draft.value
  const text = original.trim()
  if (!text || askBusy.value || loading.value || !!historyError.value) return
  const cfg = config.value
  if (kind === 'ask' && !cfg) return
  const scope = JSON.stringify([text, props.revision, cfg?.id, attachedVersion.value, includeHistory.value])
  const confirmedPreview = previewDigest.value ?? (uncertainPreview?.scope === scope ? uncertainPreview.digest : null)
  const localSeq = optimisticSeq--
  error.value = ''
  turnFailure.value = ''
  // Paint the user bubble + Thinking card before any network wait.
  posting.value = kind
  draft.value = ''
  put({
    seq: localSeq,
    role: 'user',
    blocks: [{ type: 'text', markdown: text }],
    created_at: new Date().toISOString(),
  })
  if (kind === 'ask') {
    clearLiveText()
    awaitingReply.value = true
    status.value = 'Thinking...'
    pendingText.value = ''
  } else {
    pendingText.value = text
  }
  pinned.value = true
  await nextTick()
  follow()
  await paintNow()
  try {
    if (kind === 'ask' && cfg) {
      const created = await props.api.post<AskTurn>(`${base}/ask`, {
        text, input_revision: props.revision, config_revision: cfg.id, acknowledge_external_model: true,
        ...(attachedVersion.value !== null ? { workspace_context_version: attachedVersion.value } : {}),
        ...(!includeHistory.value ? { include_history: false } : {}),
        ...(confirmedPreview ? { preview_digest: confirmedPreview } : {}),
      })
      if (lifetime.signal.aborted) return
      if (uncertainPreview?.scope === scope) uncertainPreview = undefined
      includeHistory.value = true
      attachedVersion.value = null
      // Swap seq in place so the bubble never blinks away.
      const index = messages.value.findIndex(item => item.seq === localSeq)
      const confirmed: Message = {
        seq: created.user_seq, role: 'user',
        blocks: [{ type: 'text', markdown: text }],
        created_at: new Date().toISOString(),
      }
      if (index >= 0) messages.value[index] = confirmed
      else put(confirmed)
      if (created.input_revision == null) {
        // Older idempotent POST replies lack a revision. Only enable choices after a confirmed match.
        try {
          const latest = await props.api.get<AskTurn | null>(`${base}/ask/latest`, lifetime.signal)
          if (latest?.id === created.id) created.input_revision = latest.input_revision
        } catch (cause) { if (!lifetime.signal.aborted) error.value = failed(cause) }
        if (lifetime.signal.aborted) return
      }
      watchTurn(created)
    } else {
      const saved = await props.api.post<Message>(`${base}/messages`, { text })
      if (lifetime.signal.aborted) return
      removeOptimistic(localSeq)
      put(saved)
      pendingText.value = ''
    }
    await nextTick()
    follow()
  } catch (cause) {
    if (!lifetime.signal.aborted) {
      removeOptimistic(localSeq)
      clearLiveText()
      finishAwaiting()
      pendingText.value = ''
      status.value = ''
      if (kind === 'ask' && confirmedPreview && cause instanceof ApiError &&
          (!cause.status || cause.status >= 500 || cause.code === 'BAD_RESPONSE')) {
        uncertainPreview = { scope, digest: confirmedPreview }
      } else if (kind === 'ask' && uncertainPreview?.scope === scope) uncertainPreview = undefined
      if (!draft.value) draft.value = original
      else if (draft.value !== original && !recoverable.value.includes(original)) recoverable.value.push(original)
      error.value = failed(cause)
      if (cause instanceof ApiError && cause.code === 'WORKSPACE_CONTEXT_CHANGED') {
        await refreshStaleNote()
      }
      if (cause instanceof ApiError && cause.code === 'ASK_ACTIVE') await loadThread()
    }
  }
  finally { posting.value = null; if (kind === 'note') pendingText.value = '' }
}

async function refreshStaleNote() {
  attachedVersion.value = null
  error.value = '便笺已变更，请核对最新内容后重新选择。'
  props.note.stale = true
  await props.note.read(true)
}

onMounted(() => {
  // The mobile workbench initially hides the chat, so its first scroll can only run once visible.
  if (log.value) {
    logSize = new ResizeObserver(follow)
    logSize.observe(log.value)
  }
  window.addEventListener('keydown', onWindowRailKeydown)
  void readConfig()
  void loadThread()
})
onUnmounted(() => {
  lifetime.abort()
  closeStream()
  stopReveal()
  logSize?.disconnect()
  cancelAnimationFrame(scrollFrame)
  window.removeEventListener('keydown', onWindowRailKeydown)
})

function messageOrder(createdAt: string) {
  // CSS order is a signed 32-bit int; millisecond timestamps overflow and all clamp together.
  const time = Date.parse(createdAt)
  return Number.isFinite(time) ? Math.min(2_147_483_640, Math.max(1, Math.floor(time / 1000))) : 1
}

function messageKey(item: Message) {
  // Keep the optimistic bubble stable until the server seq replaces it.
  return item.seq < 0 ? `local:${item.role}` : item.seq
}
</script>

<template>
  <aside class="surface chat-panel" aria-labelledby="chat-heading">
    <header class="panel-heading section-heading">
      <div class="heading-with-icon"><UiIcon name="chat" /><h2 id="chat-heading">题目对话</h2></div>
      <div class="chat-heading-meta">
        <span v-if="flowLabel" class="status-chip info" role="status">{{ flowLabel }}</span>
        <span class="version-label">资料 V{{ revision }}</span>
        <button type="button" class="text-action" :disabled="newChatDisabled"
          @click="emit('newChat')"><UiIcon name="plus" :size="14" />新建对话</button>
      </div>
    </header>
    <div class="ask-body">
      <div ref="log" class="chat-log" aria-label="会话记录" tabindex="0" @scroll.passive="trackScroll">
        <div v-if="hasOlder" class="chat-history-controls">
          <button type="button" class="text-action" :disabled="readingOlder" @click="loadOlder">{{ readingOlder ? '正在加载…' : '加载更早消息' }}</button>
          <p v-if="olderError" class="error" role="alert">{{ olderError }}</p>
        </div>
        <p v-if="loading" class="chat-hint muted" role="status">正在读取会话…</p>
        <div v-else-if="historyError" class="chat-hint" role="alert"><p>{{ historyError }}</p><button class="text-action" @click="loadThread">重新读取</button></div>
        <div v-else-if="!messages.length && !pendingText" class="chat-intro">
          <div class="empty-icon"><UiIcon name="chat" :size="24" /></div>
          <h3>用对话完成讨论与规划</h3>
          <p class="muted">提问会流式回复；采用方向后，方案进度也在本对话框显示。</p>
        </div>
        <article v-for="item in messages" :key="messageKey(item)" :data-seq="item.seq" class="chat-message" :class="item.role"
          :style="{ order: messageOrder(item.created_at) }">
          <div class="message-meta">
            <span class="message-avatar" aria-hidden="true">{{ item.role === 'assistant' ? '助' : '你' }}</span>
            <strong>{{ item.role === 'assistant' ? '造数助手' : '你' }}</strong>
          </div>
          <div class="chat-bubble">
            <template v-for="(block, index) in item.blocks" :key="index">
              <MarkdownView v-if="block.type === 'text'" :source="block.markdown" />
              <details v-else-if="block.type === 'thinking'" class="thinking-block">
                <summary>思考</summary>
                <pre class="thinking-copy">{{ block.markdown }}</pre>
              </details>
              <template v-else-if="block.type === 'choices' && item.role === 'assistant'">
                <div v-if="currentReply(item) && (block.purpose === 'start' || block.purpose === 'resume')"
                  class="selected-direction soft-offer tool-confirm-card">
                  <p class="tool-confirm-badge">待确认 · {{ toolNameOf(block.purpose) }}</p>
                  <p>{{ block.purpose === 'start' ? block.options[0]?.value : block.options[0]?.label }}</p>
                  <p class="muted">{{ block.purpose === 'start'
                    ? (activeRun ? '当前已有进行中的任务。' : '确认或按 Enter 后直接创建正式规划任务。')
                    : '确认或按 Enter 后从这一阶段接着做，已有资料会继续用。' }}</p>
                  <button v-if="!activeRun && block.purpose === 'start' && block.options[0]?.value"
                    type="button" class="tool-confirm-btn" :disabled="busy"
                    @click="confirmStart(item.seq, block.options[0].value)">确认开始规划 · Enter</button>
                  <button v-else-if="!activeRun && block.purpose === 'resume'
                    && (block.options[0]?.value === 'generator' || block.options[0]?.value === 'validator'
                      || block.options[0]?.value === 'pack')"
                    type="button" class="tool-confirm-btn" :disabled="busy"
                    @click="confirmResume(block.options[0].value)">确认继续该阶段 · Enter</button>
                </div>
                <div v-else-if="replacePurposes.has(block.purpose) && canConfirmMaterials(item)"
                  class="statement-offer soft-offer tool-confirm-card">
                  <p class="tool-confirm-badge">待确认 · patch_materials</p>
                  <template v-for="(option, optionIndex) in block.options" :key="`${option.label}-${optionIndex}`">
                    <p class="material-offer-label">{{ option.label || `写入${materialLabel(materialFieldOf(block.purpose, option) || 'statement')}` }}</p>
                    <MarkdownView :source="option.value" />
                  </template>
                  <p class="muted choice-footnote">确认或按 Enter 后写入资料；进行中的任务仍使用写入前的版本。</p>
                  <button type="button" class="tool-confirm-btn" :disabled="busy"
                    @click="confirmMaterials(item.seq, block.purpose, block.options)">确认写入资料 · Enter</button>
                </div>
                <p v-else-if="currentReply(item)" class="muted choice-footnote">选项在下方输入栏 · ↑↓ 选择 · Enter 确认</p>
                <details v-else class="past-choices" :open="replacePurposes.has(block.purpose)">
                  <summary>{{ block.purpose === 'clarify' ? '历史澄清选项'
                    : block.purpose === 'start' ? '历史开跑目标'
                      : block.purpose === 'statement' ? '历史写入题面'
                        : block.purpose === 'input_description' ? '历史写入输入说明'
                          : block.purpose === 'output_description' ? '历史写入输出说明'
                            : block.purpose === 'materials' ? '历史写入资料'
                              : block.purpose === 'resume' ? '历史续做阶段' : '历史规划方向' }}</summary>
                  <dl><div v-for="option in block.options" :key="option.value"><dt>{{ option.label }}</dt><dd><MarkdownView :source="option.value" /></dd></div></dl>
                  <button v-if="replacePurposes.has(block.purpose) && !activeRun && !appliedMaterialSeq.has(item.seq)"
                    type="button" class="tool-confirm-btn" :disabled="busy"
                    @click="confirmMaterials(item.seq, block.purpose, block.options)">确认写入资料</button>
                  <p v-else-if="replacePurposes.has(block.purpose)" class="muted choice-footnote">
                    {{ appliedMaterialSeq.has(item.seq) ? '已确认写入。' : '当前有进行中的任务，结束后再写入。' }}
                  </p>
                </details>
              </template>
            </template>
          </div>
          <div v-if="item.role === 'assistant' && !activeRun && item.blocks.every(b => b.type === 'text') && textOf(item)"
            class="plain-plan-actions">
            <button type="button" class="text-action" :disabled="busy" @click="adoptReply(item, textOf(item))">填入测试目标</button>
            <button type="button" class="tool-confirm-btn" :disabled="busy" @click="startFromReply(item, textOf(item))">
              按此创建规划 <UiIcon name="arrow" :size="12" />
            </button>
          </div>
          <ModelReceipt v-if="item.role === 'assistant'" :api="api" :path="`${base}/messages/${item.seq}/provenance`"
            @expired="emit('expired')" />
          <TracePanel v-if="item.role === 'assistant'" :api="api" :path="`${base}/messages/${item.seq}/trace`"
            @expired="emit('expired')" />
        </article>
        <article v-if="pendingText" class="chat-message user pending-message">
          <div class="message-meta">
            <span class="message-avatar" aria-hidden="true">你</span>
            <strong>你</strong>
          </div>
          <div class="chat-bubble"><MarkdownView :source="pendingText" /></div>
          <p class="muted" role="status">{{ posting === 'note' ? '正在保存备注…' : '已发送' }}</p>
        </article>
        <article v-if="livePhase !== 'idle'" class="chat-message assistant live-reply"
          :class="{ 'ask-thinking': livePhase === 'thinking' || (livePhase === 'failed' && !partial.trim()), 'streaming-reply': !!partial.trim() }"
          :data-phase="livePhase" aria-live="polite">
          <div class="message-meta">
            <span class="message-avatar" aria-hidden="true">助</span>
            <strong>造数助手</strong>
          </div>
          <header v-if="livePhase === 'thinking' || livePhase === 'streaming'" class="ask-thinking-heading">
            <span class="ask-thinking-pulse" aria-hidden="true" />
            <strong class="thinking-label">{{ thinkLive && !partial.trim() ? '思考中' : (partial.trim() ? '回复中' : 'Thinking') }}</strong>
            <span class="muted live-phase-hint">{{ thinkLive && !partial.trim() ? '正在展开思路…' : (livePhase === 'streaming' ? '正在流式回复…' : (status || '正在组织回答…')) }}</span>
          </header>
          <header v-else-if="livePhase === 'failed'" class="ask-thinking-heading">
            <span class="ask-thinking-pulse" aria-hidden="true" />
            <strong>本轮未完成</strong>
          </header>
          <details v-if="thinkLive" class="thinking-block" open>
            <summary>思考</summary>
            <pre ref="thinkLiveEl" class="thinking-copy">{{ thinkLive }}</pre>
          </details>
          <div v-if="partial.trim()" ref="streamBubbleEl" class="chat-bubble streaming-bubble">
            <MarkdownView :source="partial" />
            <span v-if="livePhase === 'streaming'" class="stream-caret" aria-hidden="true" />
          </div>
          <p v-else-if="livePhase === 'thinking' && !thinkLive" class="muted">{{ status || '正在组织回答…' }}</p>
          <p v-if="turnFailure" class="error" role="alert">{{ turnFailure }}{{ partial.trim() ? '（以上为未完成的回复）' : '' }}</p>
          <TracePanel v-if="turn" :key="turn.id" live :api="api"
            :path="`${base}/ask/${turn.id}/trace`" :revision="turn.status" @expired="emit('expired')" />
          <button v-if="livePhase === 'failed' && !streaming && turn" class="text-action"
            @click="watchTurn(turn); awaitingReply = true">重新连接</button>
        </article>
        <div class="dialogue-cards"><slot name="progress" /></div>
        <section ref="flowAnchor" class="dialogue-flow" aria-label="方案与任务进度">
          <slot />
        </section>
      </div>
      <button v-if="!pinned" type="button" class="text-action jump-latest" @click="pinned = true; follow()">回到最新消息</button>
      <div
        v-if="railLocked"
        class="pane-resizer pane-resizer-row"
        role="separator"
        aria-orientation="horizontal"
        aria-label="调整审阅区高度"
        :aria-valuenow="decisionPane.height.value"
        aria-valuemin="160"
        aria-valuemax="560"
        tabindex="0"
        @pointerdown="decisionPane.onPointerDown"
        @keydown="decisionPane.onKeyDown"
      ></div>
      <div v-if="railLocked" class="decision-dock" :style="{ height: decisionPane.height.value + 'px' }">
        <slot name="decision" />
      </div>
      <template v-else-if="activeRail">
        <div
          class="pane-resizer pane-resizer-row"
          role="separator"
          aria-orientation="horizontal"
          aria-label="调整选型区高度"
          :aria-valuenow="railPane.height.value"
          aria-valuemin="140"
          aria-valuemax="420"
          tabindex="0"
          @pointerdown="railPane.onPointerDown"
          @keydown="railPane.onKeyDown"
        ></div>
        <div class="choice-rail-dock" :style="{ height: railPane.height.value + 'px' }">
          <ChoiceRail :model="activeRail" :cursor="railCursor"
            @update:cursor="railCursor = $event" @confirm="confirmRail" />
        </div>
      </template>
      <div class="composer-dock">
        <slot name="composer-dock" />
      </div>
      <div
        class="pane-resizer pane-resizer-row"
        role="separator"
        aria-orientation="horizontal"
        aria-label="调整提问区高度"
        :aria-valuenow="composerPane.height.value"
        aria-valuemin="150"
        aria-valuemax="460"
        tabindex="0"
        @pointerdown="composerPane.onPointerDown"
        @keydown="composerPane.onKeyDown"
      ></div>
      <form class="chat-composer" :style="{ height: composerPane.height.value + 'px' }" @submit.prevent="send('ask')">
        <label class="field">提问
          <el-input ref="composer" v-model="draft" type="textarea" :rows="3" maxlength="8000" aria-label="提问"
            :placeholder="activeRail && !activeRail.disabled
              ? '输入框为空时：↑↓ 切换、数字键直达、Enter 确认；有文字时回车发送'
              : (askBusy ? '可先起草下一条；回车发送，Shift+回车换行' : '回车发送；Shift+回车换行。直接说清需求即可')"
            @keydown="onComposerKeydown" />
        </label>
        <details class="ask-scope" @toggle="($event.target as HTMLDetailsElement).open && note.read()">
          <summary>本次上下文 · {{ includeHistory ? '携带最近问答' : '仅本轮' }}<template v-if="attachedVersion !== null"> · 便笺 V{{ attachedVersion }}</template>
            <template v-if="config"> · {{ config.model }}</template></summary>
          <label class="scope-choice"><input v-model="includeHistory" type="checkbox" :disabled="askBusy" />携带同版本最近问答</label>
          <label class="scope-choice"><input type="checkbox" :checked="attachedVersion !== null"
            :disabled="askBusy || note.busy || note.stale || !note.saved?.text"
            @change="attachedVersion = ($event.target as HTMLInputElement).checked ? note.saved!.version : null" />附上工作区上下文</label>
          <p v-if="note.busy" class="muted">正在处理便笺…</p>
          <div v-else-if="note.saved?.text && !note.stale" class="context-snapshot">
            <strong>已保存便笺 V{{ note.saved.version }} · 资料 V{{ revision }}</strong><p>{{ note.saved.text }}</p>
          </div>
          <p v-else class="muted">{{ note.error || '当前资料版本尚无已保存的便笺。' }}</p>
          <p v-if="config" class="muted">发送至 {{ config.destination }} · {{ config.model }}（题面与输入输出说明；不含参考程序）。</p>
          <AskContextPreview :api="api" :conversation="conversation" :revision="revision" :question="draft"
            :context-version="attachedVersion" :include-history="includeHistory" @expired="emit('expired')"
            @snapshot="previewDigest = $event" @stale-note="refreshStaleNote" />
        </details>
        <div v-if="configError" class="chat-hint"><p>{{ configError }}</p>
          <button type="button" class="text-action" @click="emit('settings')">设置个人模型</button> ·
          <button type="button" class="text-action" @click="readConfig">重新读取模型配置</button> ·
          <button type="button" class="text-action" @click="emit('preview')">使用流程演练</button>
        </div>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <details v-for="text in recoverable" :key="text" class="recovered-draft">
          <summary>查看上次提交的原文</summary><p>{{ text }}</p>
          <button type="button" class="text-action" :disabled="!!draft || askBusy"
            @click="draft = text; recoverable = recoverable.filter(item => item !== text); composer?.focus()">取回原文</button>
          <span v-if="draft" class="muted">处理当前草稿后可取回。</span>
        </details>
        <div class="actions chat-actions">
          <button type="button" class="text-action" :disabled="askBusy || !draft.trim()" @click="send('note')">仅保存备注</button>
          <el-button v-if="canStop" :loading="stopping" :disabled="stopping" @click="stopWork">停止</el-button>
          <el-button type="primary" native-type="submit" :loading="posting === 'ask'"
            :disabled="askBusy || loading || !!historyError || !draft.trim() || !config">
            <span class="button-content"><UiIcon name="send" :size="15" />发送</span>
          </el-button>
        </div>
      </form>
    </div>
  </aside>
</template>

<style scoped>
.chat-history-controls { align-self: center; text-align: center; }
.recovered-draft p { white-space: pre-wrap; }
.choice-footnote { margin: 6px 0 0; font-size: .8rem; }
.plain-plan-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
}
.soft-offer {
  margin-top: 6px;
  padding: 0;
  border: 0;
  background: transparent;
  display: grid;
  gap: 8px;
}
.soft-offer > p { margin: 0; }
.material-offer-label {
  color: #5b6b7c;
  font-size: .8rem;
  font-weight: 650;
}
.tool-confirm-badge {
  color: #5b6b7c;
  font-size: .75rem;
  font-weight: 650;
  letter-spacing: .02em;
}
.tool-confirm-btn {
  justify-self: start;
  margin-top: 2px;
  padding: 6px 12px;
  border: 1px solid #c5d0db;
  border-radius: 6px;
  background: #f7f9fb;
  color: #243447;
  font-size: .85rem;
  font-weight: 650;
  cursor: pointer;
}
.tool-confirm-btn:disabled {
  opacity: .55;
  cursor: not-allowed;
}
</style>
