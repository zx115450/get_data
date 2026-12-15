<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { ApiClient, ApiError } from './api'
import { createRunFeed } from './runFeed'
import { insertSuggestion, type Insertion } from './suggestion'
import DecisionPanel from './DecisionPanel.vue'
import ChatPanel, { type AskLive, type ToolDoneEvent } from './ChatPanel.vue'
import WorkspaceNotePanel from './WorkspaceNotePanel.vue'
import { createWorkspaceNote, type WorkspaceNote } from './workspaceNote'
import MarkdownView from './MarkdownView.vue'
import RunPanel from './RunPanel.vue'
import UiIcon from './UiIcon.vue'
import { usePaneWidth } from './paneResize'
import {
  coverageLabels, isActive, stateLabels,
  type Conversation, type DecisionAction, type Materials, type PlanningConfig, type Problem, type Revision, type Run, type Workflow,
} from './contracts'

const navPane = usePaneWidth({ key: 'workbench.navWidth', min: 200, max: 420, defaultWidth: 280 })
const chatPane = usePaneWidth({ key: 'workbench.chatWidth', min: 320, max: 720, defaultWidth: 440, invert: true })
const shellStyle = computed(() => ({ '--nav-width': `${navPane.width.value}px` }))
const workspaceStyle = computed(() => ({ '--chat-width': `${chatPane.width.value}px` }))

type Pane = 'task' | 'materials' | 'context' | 'new'
const navigation = [
  { key: 'task', label: '题面', icon: 'file' },
  { key: 'materials', label: '编辑资料', icon: 'note' },
  { key: 'context', label: '工作区上下文', icon: 'note' },
] as const
const props = defineProps<{ api: ApiClient; configEpoch: number; memoryEpoch: number }>()
const emit = defineEmits<{ expired: []; settings: [] }>()
const conversations = ref<Conversation[]>([])
const selected = ref('')
const current = computed(() => conversations.value.find(item => item.id === selected.value))
const problemQuery = ref('')
const visibleConversations = computed(() => {
  const needle = problemQuery.value.trim().toLocaleLowerCase()
  if (!needle) return conversations.value
  return conversations.value.filter(item => conversationLabel(item).toLocaleLowerCase().includes(needle))
})
const mobilePane = ref<'nav' | 'workspace' | 'chat'>('workspace')
const problem = ref<Problem | null>(null)
const materials = ref<Revision | null>(null)
const runs = ref<Run[]>([])
const activeRun = computed(() => runs.value.find(run => isActive(run.status)))
const selectedRun = ref('')
const workflow = ref<Workflow | null>(null)
const creatingPlan = ref(false)
const finished = computed(() => workflow.value && !creatingPlan.value && !isActive(workflow.value.run.status)
  ? workflow.value : null)
const followOrder = computed(() => {
  const times = (finished.value?.attempts ?? [])
    .map(item => Date.parse(item.ended_at || item.created_at))
    .filter(time => Number.isFinite(time))
  const latest = times.length ? Math.max(...times) : Date.now()
  return Math.min(2_147_483_646, Math.floor(latest / 1000) + 10)
})
const reviewed = computed(() => finished.value?.run.status === 'PLAN_READY' ? finished.value.plans.at(-1) : null)
const streamingPlan = computed(() => {
  const current = workflow.value
  return current?.run.execution_mode === 'planning' && current.run.stage === 'S2' &&
    current.run.status === 'RUNNING' ? current.planning_draft : null
})
const decision = computed(() => workflow.value?.run.status === 'WAITING_USER'
  ? workflow.value.decisions.find(item => item.status === 'PENDING') : undefined)
const askLive = ref<AskLive>({ phase: 'idle', status: '' })
const chatSeed = ref('')
const decisionGoal = computed(() => workflow.value?.run.goal ?? goal.value)
const flowLabel = computed(() => {
  if (askLive.value.phase === 'thinking') return 'Thinking'
  if (askLive.value.phase === 'streaming') return '回复中'
  if (decision.value) return '待确认'
  if (streamingPlan.value) return '方案生成中'
  if (activeRun.value) return stateLabels[activeRun.value.status] ?? '任务进行中'
  if (reviewed.value) return '方案已就绪'
  if (creatingPlan.value) return '准备规划'
  return undefined
})
const error = ref('')
const copyMdHint = ref('')
const generationEpoch = ref(0)
const busy = ref(false)
const listLoading = ref(true)
const loading = ref(false)
const panel = ref<Pane>('task')
const connection = ref('')
const goal = ref('')
const goalInput = ref<{ focus: () => void }>()
let adopted: Insertion | undefined
const askSource = ref<{ seq: number; conversation: string; revision: number }>()
let insertedNote: Insertion | undefined
const previousGoal = ref<{ revision: number; text: string } | null>(null)
const contextGoalError = ref('')
const notes = new Map<string, WorkspaceNote>()
const note = computed(() => {
  if (!problem.value || current.value?.problem_id !== problem.value.id) return null
  const key = `${selected.value}:${problem.value.current_revision}`
  let item = notes.get(key)
  if (!item) {
    item = createWorkspaceNote(props.api, selected.value, problem.value.current_revision, () => emit('expired'))
    notes.set(key, item)
  }
  return item
})
const consent = ref(false)
const planningConfig = ref<PlanningConfig | null>(null)
const planType = ref<'preview' | 'planning'>('preview')
const planError = ref('')
const createTitle = ref('')
const draft = ref<Materials>(emptyMaterials())
let createdProblem: { fingerprint: string; record: Problem } | undefined
let detailsRequest: AbortController | undefined
let runFeed: ReturnType<typeof createRunFeed> | undefined
let configRead = 0

function emptyMaterials(): Materials {
  return { statement: '', standard_source: '', generator_source: '', validator_source: '',
    input_description: '', output_description: '', language: 'cpp',
    time_limit_ms: null, memory_limit_mb: null }
}

function report(cause: unknown) {
  if (cause instanceof ApiError && cause.status === 401) emit('expired')
  else error.value = cause instanceof Error ? cause.message : '操作未完成，请重试。'
}

async function action(work: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await work() } catch (cause) { report(cause) } finally { busy.value = false }
}

async function loadList() {
  listLoading.value = true
  try {
    conversations.value = await props.api.get<Conversation[]>('/conversations?limit=100')
    if (!conversations.value.some(item => item.id === selected.value)) selected.value = conversations.value[0]?.id ?? ''
  } catch (cause) { report(cause) }
  finally { listLoading.value = false }
}

async function loadConversation(id: string) {
  detailsRequest?.abort()
  const controller = new AbortController()
  detailsRequest = controller
  if (!id || !current.value) {
    loading.value = false
    return
  }
  loading.value = true
  try {
    const { signal } = controller
    const [info, runList] = await Promise.all([
      props.api.get<Problem>(`/problems/${current.value.problem_id}`, signal),
      props.api.get<Run[]>(`/conversations/${id}/runs`, signal),
    ])
    const revision = await props.api.get<Revision>(`/problems/${info.id}/revisions/${info.current_revision}`, signal)
    if (signal.aborted) return
    problem.value = info
    materials.value = revision
    draft.value = { ...emptyMaterials(), ...revision.materials }
    runs.value = runList
    const live = runList.find(run => isActive(run.status))
    if (live) selectedRun.value = live.id
    else if (!runList.some(item => item.id === selectedRun.value)) selectedRun.value = runList[0]?.id ?? ''
    mobilePane.value = 'chat'
  } catch (cause) { if (!controller.signal.aborted) report(cause) }
  finally { if (!controller.signal.aborted) loading.value = false }
}

watch(selected, id => {
  problem.value = null
  materials.value = null
  draft.value = emptyMaterials()
  planType.value = 'preview'
  planError.value = ''
  creatingPlan.value = false
  runs.value = []
  selectedRun.value = ''
  panel.value = 'task'
  consent.value = false
  planningConfig.value = null
  goal.value = ''
  adopted = undefined
  askSource.value = undefined
  insertedNote = undefined
  previousGoal.value = null
  contextGoalError.value = ''
  error.value = ''
  void loadConversation(id)
  void nextTick(() => {
    document.querySelector<HTMLElement>(`[data-conversation-id="${CSS.escape(id)}"]`)
      ?.scrollIntoView({ block: 'nearest' })
  })
})

function selectConversation(id: string) {
  if (!id || busy.value || listLoading.value) return
  selected.value = id
  if (panel.value === 'new') panel.value = 'task'
  mobilePane.value = 'chat'
}

watch(() => problem.value?.current_revision, (revision, previous) => {
  if (!previous || !revision || revision === previous) return
  previousGoal.value = goal.value ? { revision: previous, text: goal.value } : null
  goal.value = ''
  adopted = insertedNote = undefined
  askSource.value = undefined
  consent.value = false
  contextGoalError.value = ''
}, { flush: 'sync' })

watch(goal, value => {
  consent.value = false
  contextGoalError.value = ''
  if (!value.trim() || value.trim() === adopted?.before.trim()) askSource.value = undefined
}, { flush: 'sync' })

function replacingGoal(event: InputEvent) {
  const target = event.target
  if (target instanceof HTMLTextAreaElement && target.value && target.selectionStart === 0 &&
      target.selectionEnd === target.value.length && /^(insert|delete)/.test(event.inputType)) askSource.value = undefined
}
watch(note, item => { if (item) item.stale = true }, { flush: 'sync' })

function addNoteToGoal() {
  const text = note.value?.saved?.text
  if (!text || note.value?.stale || goal.value.includes(text)) return
  const addition = insertSuggestion(goal.value, text, insertedNote)
  if (addition.after.length > 8000) {
    contextGoalError.value = '加入便笺后超过目标上限，请先精简目标。'
    return
  }
  insertedNote = addition
  goal.value = addition.after
  void nextTick(() => goalInput.value?.focus())
}

watch(selectedRun, id => {
  runFeed?.close()
  runFeed = undefined
  workflow.value = null
  if (!id) return
  runFeed = createRunFeed({
    id, read: signal => props.api.get<Workflow>(`/runs/${id}/workflow`, signal),
    show(value) {
      if (selectedRun.value !== id) return
      workflow.value = value
      const index = runs.value.findIndex(run => run.id === id)
      if (index >= 0) runs.value[index] = value.run
    },
    connection: label => { connection.value = label }, error: report,
  })
  void runFeed.refresh()
})

onMounted(() => { void loadList() })
onUnmounted(() => { runFeed?.close(); detailsRequest?.abort() })

function openCreate() {
  if (panel.value === 'new') return
  panel.value = 'new'
  mobilePane.value = 'workspace'
  draft.value = emptyMaterials()
  createTitle.value = ''
  createdProblem = undefined
  askSource.value = undefined
  error.value = ''
  problemQuery.value = ''
}

function showPane(pane: Exclude<Pane, 'new'>) {
  if (pane === 'materials' && panel.value !== 'materials' && materials.value) draft.value = { ...materials.value.materials }
  panel.value = pane
  error.value = ''
}

function create() {
  void action(async () => {
    const body = { title: createTitle.value, materials: { ...draft.value } }
    const fingerprint = JSON.stringify(body)
    if (createdProblem?.fingerprint !== fingerprint) {
      const record = await props.api.post<Problem>('/problems', body)
      createdProblem = { fingerprint, record }
    }
    const conversation = await props.api.post<Conversation>('/conversations', {
      title: body.title, problem_id: createdProblem.record.id,
    })
    conversations.value.unshift(conversation)
    selected.value = conversation.id
    createdProblem = undefined
  })
}

function problemBaseTitle(title: string) {
  return title.replace(/ · .+$/u, '') || title
}

function conversationClock(iso: string) {
  const time = new Date(iso)
  if (!Number.isFinite(time.getTime())) return ''
  return time.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })
}

function conversationLabel(item: Conversation) {
  const siblings = conversations.value.filter(entry => entry.problem_id === item.problem_id)
  if (siblings.length <= 1) return item.title
  const clock = conversationClock(item.created_at)
  return clock ? `${problemBaseTitle(item.title)} · ${clock}` : item.title
}

function newConversation() {
  const item = current.value
  if (!item || busy.value || listLoading.value) return
  void action(async () => {
    const clock = conversationClock(new Date().toISOString()) || '新对话'
    const conversation = await props.api.post<Conversation>('/conversations', {
      title: `${problemBaseTitle(item.title)} · ${clock}`,
      problem_id: item.problem_id,
    })
    conversations.value.unshift(conversation)
    selected.value = conversation.id
    panel.value = 'task'
    mobilePane.value = 'chat'
  })
}

function applyStatement(text: string) {
  applyMaterials({ statement: text })
}

function applyMaterial(field: 'statement' | 'input_description' | 'output_description', text: string) {
  applyMaterials({ [field]: text })
}

async function copyStatementMarkdown() {
  const info = problem.value
  const revision = materials.value
  if (!info || !revision || busy.value) return
  try {
    const response = await fetch(
      `/api/v1/problems/${info.id}/revisions/${revision.number}/statement.md`,
      { credentials: 'same-origin', headers: { Accept: 'text/markdown, text/plain;q=0.9, */*;q=0.8' } },
    )
    if (response.status === 401) {
      emit('expired')
      return
    }
    if (!response.ok) throw new Error('export failed')
    const text = await response.text()
    await navigator.clipboard.writeText(text)
    copyMdHint.value = '已复制 Markdown'
  } catch {
    copyMdHint.value = '复制失败，请改用导出下载'
  }
  window.setTimeout(() => { copyMdHint.value = '' }, 2400)
}

function applyMaterials(updates: Partial<Record<'statement' | 'input_description' | 'output_description', string>>) {
  const info = problem.value
  const saved = materials.value
  if (!info || !current.value || !saved) return
  const names = { statement: '题面', input_description: '输入说明', output_description: '输出说明' } as const
  const base = panel.value === 'materials' ? draft.value : saved.materials
  const next = { ...base }
  const applied: string[] = []
  for (const field of ['statement', 'input_description', 'output_description'] as const) {
    if (!(field in updates) || updates[field] == null) continue
    const body = String(updates[field]).trim()
    const limit = field === 'statement' ? 80000 : 24000
    if (!body || body.length > limit) {
      error.value = `${names[field]}为空或超过 ${limit} 字，未能替换。`
      return
    }
    next[field] = body
    applied.push(names[field])
  }
  if (!applied.length) return
  draft.value = next
  saveMaterials()
}

function saveMaterials() {
  const info = problem.value
  if (!info || !current.value) return
  void action(async () => {
    await props.api.post(`/problems/${info.id}/revisions`, { expected_version: info.current_revision, materials: { ...draft.value } })
    await loadConversation(selected.value)
    panel.value = 'task'
  })
}

async function setMode(mode: 'preview' | 'planning') {
  const read = ++configRead
  planType.value = mode
  if (mode === 'preview') askSource.value = undefined
  consent.value = false
  planError.value = ''
  planningConfig.value = null
  if (mode === 'planning') {
    const id = selected.value
    try {
      const config = await props.api.get<PlanningConfig>('/planning-config')
      if (read === configRead && selected.value === id && planType.value === mode) planningConfig.value = config
    } catch (cause) {
      if (read !== configRead || selected.value !== id || planType.value !== mode) return
      if (cause instanceof ApiError && cause.status === 401) emit('expired')
      else planError.value = cause instanceof Error ? cause.message : '无法读取规划配置。'
    }
  }
}

watch(() => props.configEpoch, () => {
  if (planType.value === 'planning') void setMode('planning')
})

function newPlan(mode: 'preview' | 'planning', text = '', sourceSeq?: number) {
  if (activeRun.value || busy.value) return
  creatingPlan.value = true
  mobilePane.value = 'chat'
  if (text) {
    adopted = insertSuggestion(goal.value, text, adopted)
    goal.value = adopted.after
  }
  askSource.value = sourceSeq && mode === 'planning' && problem.value
    ? { seq: sourceSeq, conversation: selected.value, revision: problem.value.current_revision } : undefined
  void setMode(mode)
  void nextTick(() => {
    goalInput.value?.focus()
    goalInput.value?.$el?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' })
  })
}

async function startFromDialogue(text: string, sourceSeq?: number) {
  if (activeRun.value || busy.value) return
  const goalText = text.trim()
  if (!goalText || goalText.length > 8000) return
  mobilePane.value = 'chat'
  creatingPlan.value = true
  goal.value = goalText
  adopted = undefined
  askSource.value = sourceSeq && problem.value
    ? { seq: sourceSeq, conversation: selected.value, revision: problem.value.current_revision } : undefined
  planType.value = 'planning'
  planError.value = ''
  consent.value = true
  const read = ++configRead
  const id = selected.value
  try {
    const config = await props.api.get<PlanningConfig>('/planning-config')
    if (read !== configRead || selected.value !== id || planType.value !== 'planning') return
    planningConfig.value = config
    startRun()
  } catch (cause) {
    if (read !== configRead || selected.value !== id) return
    consent.value = false
    if (cause instanceof ApiError && cause.status === 401) emit('expired')
    else planError.value = cause instanceof Error ? cause.message : '无法读取规划配置，请手动确认后开始。'
  }
}

watch(activeRun, run => {
  if (run && selectedRun.value !== run.id) selectedRun.value = run.id
})

async function continueFromDialogue(stage: 'generator' | 'validator' | 'pack') {
  // Legacy emit path kept for non-confirm UI; dialogue confirm cards use tools/confirm.
  if (activeRun.value || busy.value) return
  const selected = runs.value.find(item => item.id === selectedRun.value && item.status === 'PLAN_READY' && item.plan_revision)
  const run = selected ?? runs.value.find(item => item.status === 'PLAN_READY' && item.plan_revision)
  if (!run?.plan_revision) {
    error.value = '还没有可沿用的已批准方案。'
    return
  }
  if (selectedRun.value !== run.id) selectedRun.value = run.id
  mobilePane.value = 'chat'
  await action(async () => {
    await props.api.post(`/runs/${run.id}/generation`, { plan_revision: run.plan_revision, entry: stage })
    generationEpoch.value += 1
  })
}

const readyGeneration = computed(() => {
  const preferred = runs.value.find(item => item.id === selectedRun.value && item.status === 'PLAN_READY' && item.plan_revision)
  const run = preferred ?? runs.value.find(item => item.status === 'PLAN_READY' && item.plan_revision)
  if (!run?.plan_revision) return null
  return { runId: run.id, planRevision: run.plan_revision }
})

async function onToolDone(event: ToolDoneEvent) {
  mobilePane.value = 'chat'
  const id = selected.value
  if (!id) return
  if (event.name === 'patch_materials') {
    await loadConversation(id)
    panel.value = 'task'
    return
  }
  if (event.name === 'enqueue_plan') {
    const runId = (event.data as { run_id?: string } | undefined)?.run_id
    await loadConversation(id)
    if (runId) selectedRun.value = runId
    creatingPlan.value = false
    return
  }
  if (event.name === 'enqueue_generation_stage') {
    const runId = (event.data as { run_id?: string } | undefined)?.run_id
      ?? readyGeneration.value?.runId
    if (runId) selectedRun.value = runId
    generationEpoch.value += 1
    await loadConversation(id)
  }
}

function startRun() {
  const id = selected.value
  const revision = problem.value?.current_revision
  const config = planningConfig.value
  if ((planType.value === 'planning' && !config) || !id || !revision || !goal.value.trim() ||
      goal.value.length > 8000 || activeRun.value) return
  consent.value = true
  void action(async () => {
    const base = { input_revision: revision, goal: goal.value }
    const source = askSource.value
    let run: Run
    try {
      run = config
        ? await props.api.post<Run>(`/conversations/${id}/planning-runs`, {
          ...base, config_revision: config.id, scope_version: config.scope_version, acknowledge_external_model: true,
          ...(source?.conversation === id && source.revision === revision ? { source_ask_seq: source.seq } : {}),
        })
        : await props.api.post<Run>(`/conversations/${id}/preview-runs`, { ...base, acknowledge_preview: true })
    } catch (cause) {
      if (cause instanceof ApiError && ['ASK_SOURCE_NOT_FOUND', 'ASK_SOURCE_REVISION_CHANGED'].includes(cause.code)) {
        askSource.value = undefined
        consent.value = false
        throw new Error('来源问答目前无法关联。目标草稿已保留，可重新采用回复或确认后单独开始规划。')
      }
      throw cause
    }
    if (selected.value === id) {
      if (!runs.value.some(item => item.id === run.id)) runs.value.unshift(run)
      creatingPlan.value = false
      selectedRun.value = run.id
      consent.value = false
      goal.value = ''
      adopted = undefined
      askSource.value = undefined
      insertedNote = undefined
      previousGoal.value = null
    }
  })
}

function modifyRun(path: string, body: object) {
  const id = selectedRun.value
  void action(async () => {
    try {
      const receipt = await props.api.post<Run | { run: Run }>(path, body)
      const run = receipt && 'run' in receipt ? receipt.run : receipt
      if (selectedRun.value === id) await runFeed?.afterWrite(run?.id === id ? run.last_event_seq : undefined)
    }
    catch (cause) {
      if (cause instanceof ApiError && cause.status === 409 && selectedRun.value === id) await runFeed?.refresh(true)
      throw cause
    }
  })
}

function control(command: 'pause' | 'cancel' | 'resume') {
  const run = workflow.value?.run
  if (run) modifyRun(`/runs/${run.id}/${command}`, { expected_version: run.version })
}

function stopActiveRun() {
  const run = activeRun.value
  if (!run || run.status === 'CANCELLING') return
  if (selectedRun.value !== run.id) selectedRun.value = run.id
  creatingPlan.value = false
  control('cancel')
}

function onAskLive(live: AskLive) {
  askLive.value = live
  if (live.phase === 'thinking' || live.phase === 'streaming') {
    if (panel.value !== 'task') panel.value = 'task'
    mobilePane.value = 'chat'
  }
}

function decide(body: DecisionAction) {
  const run = workflow.value?.run
  const card = decision.value
  if (run && card) modifyRun(`/runs/${run.id}/decisions/${card.id}`, {
    ...body, expected_version: run.version, fingerprint: card.fingerprint,
  })
}

function helpDecision(text: string) {
  chatSeed.value = text
  mobilePane.value = 'chat'
}

</script>

<template>
  <main class="workbench">
    <header class="workbench-toolbar">
      <h1>题目工作台</h1>
      <el-button class="mobile-only" type="primary" plain :disabled="busy || listLoading" @click="openCreate">
        <span class="button-content"><UiIcon name="plus" :size="16" />新建题目</span>
      </el-button>
    </header>
    <nav class="mobile-switch" aria-label="工作台视图">
      <button type="button" :aria-pressed="mobilePane === 'nav'" @click="mobilePane = 'nav'">题目</button>
      <button type="button" :aria-pressed="mobilePane === 'workspace'" @click="mobilePane = 'workspace'">工作区</button>
      <button type="button" :aria-pressed="mobilePane === 'chat'" @click="mobilePane = 'chat'">对话</button>
    </nav>
    <el-alert v-if="error" class="workspace-alert" :title="error" type="error" show-icon @close="error = ''" />
    <div class="workbench-shell" :data-view="mobilePane" :style="shellStyle">
      <aside class="surface problem-nav" aria-label="题目列表">
        <header class="problem-nav-header">
          <div class="heading-with-icon"><UiIcon name="folder" /><h2>题目</h2></div>
          <el-button type="primary" plain size="small" :disabled="busy || listLoading" @click="openCreate">
            <span class="button-content"><UiIcon name="plus" :size="14" />新建</span>
          </el-button>
        </header>
        <label class="problem-nav-filter field">
          <span class="sr-only">搜索题目</span>
          <el-input v-model="problemQuery" clearable placeholder="搜索题目" :disabled="listLoading" />
        </label>
        <div class="problem-nav-list" role="listbox" aria-label="可选题目" :aria-busy="listLoading">
          <p v-if="listLoading" class="muted problem-nav-status">正在读取题目…</p>
          <p v-else-if="!conversations.length" class="muted problem-nav-status">还没有题目，点击上方新建。</p>
          <p v-else-if="!visibleConversations.length" class="muted problem-nav-status">没有匹配「{{ problemQuery.trim() }}」的题目。</p>
          <button
            v-for="item in visibleConversations"
            :key="item.id"
            type="button"
            role="option"
            class="problem-nav-item"
            :data-conversation-id="item.id"
            :aria-selected="item.id === selected && panel !== 'new'"
            :disabled="busy || listLoading"
            @click="selectConversation(item.id)"
          >
            <span class="problem-nav-title">{{ conversationLabel(item) }}</span>
            <span class="problem-nav-meta">{{ conversationClock(item.created_at) || '—' }}</span>
          </button>
        </div>
      </aside>
      <div
        class="pane-resizer pane-resizer-nav"
        role="separator"
        aria-orientation="vertical"
        aria-label="调整题目列表宽度"
        :aria-valuenow="navPane.width.value"
        aria-valuemin="200"
        aria-valuemax="420"
        tabindex="0"
        @pointerdown="navPane.onPointerDown"
        @keydown="navPane.onKeyDown"
      ></div>
      <div class="workspace" :style="workspaceStyle">
      <section class="surface main-panel" aria-labelledby="problem-heading" :aria-busy="loading || listLoading">
        <header class="problem-header section-heading">
          <div class="problem-heading-text">
            <p class="breadcrumb"><span>题目</span><UiIcon name="arrow" :size="12" /><span>{{ panel === 'new' ? '新建' : '工作区' }}</span></p>
            <h2 id="problem-heading">{{ panel === 'new' ? '新建题目' : current?.title ?? '题目工作区' }}</h2>
          </div>
          <span v-if="panel !== 'new' && problem" class="version-label">资料 V{{ problem.current_revision }}</span>
        </header>
        <nav v-if="current && panel !== 'new'" class="workspace-nav" aria-label="题目工作区">
          <button v-for="item in navigation" :key="item.key" type="button"
            :aria-current="panel === item.key ? 'page' : undefined" :disabled="busy || loading || !problem"
            @click="showPane(item.key)"><UiIcon :name="item.icon" :size="16" />{{ item.label }}</button>
        </nav>
        <div class="main-body">
          <form v-if="panel === 'new' || panel === 'materials'" class="form-section" @submit.prevent="panel === 'new' ? create() : saveMaterials()">
            <p class="muted">{{ panel === 'new' ? '填写题面和参考程序。输入、输出说明可稍后补充。' : '保存将创建资料新版本，现有任务继续使用原版本。' }}</p>
            <label v-if="panel === 'new'" class="field"><span>题目名称 <span class="required" aria-hidden="true">*</span></span>
              <el-input v-model="createTitle" placeholder="请输入题目名称" maxlength="160" />
            </label>
            <label class="field"><span>题面 <span class="required" aria-hidden="true">*</span></span>
              <el-input v-model="draft.statement" type="textarea" :rows="5" maxlength="80000" />
            </label>
            <div class="fields-two">
              <label class="field">输入说明<el-input v-model="draft.input_description" type="textarea" :rows="3" maxlength="24000" /></label>
              <label class="field">输出说明<el-input v-model="draft.output_description" type="textarea" :rows="3" maxlength="24000" /></label>
            </div>
            <label class="field compact-field language-field">程序语言
              <select v-model="draft.language" class="native-input"><option value="cpp">C++</option><option value="python">Python</option></select>
            </label>
            <p class="muted">语言同时决定生成器 / 校验器文件名：{{ draft.language === 'cpp' ? 'gen.cpp、validator.cpp' : 'gen.py、validate.py' }}。</p>
            <label class="field code-field"><span>参考程序 <span class="required" aria-hidden="true">*</span></span>
              <el-input v-model="draft.standard_source" type="textarea" :rows="7" maxlength="128000" spellcheck="false" />
            </label>
            <label class="field code-field"><span>生成器 · {{ draft.language === 'cpp' ? 'gen.cpp' : 'gen.py' }}</span>
              <el-input v-model="draft.generator_source" type="textarea" :rows="6" maxlength="128000" spellcheck="false"
                :placeholder="draft.language === 'cpp' ? '完整 gen.cpp 源码' : '完整 gen.py 源码'" />
            </label>
            <label class="field code-field"><span>校验器 · {{ draft.language === 'cpp' ? 'validator.cpp' : 'validate.py' }}</span>
              <el-input v-model="draft.validator_source" type="textarea" :rows="6" maxlength="128000" spellcheck="false"
                :placeholder="draft.language === 'cpp' ? '完整 validator.cpp 源码' : '完整 validate.py 源码'" />
            </label>
            <div class="actions form-actions">
              <el-button :disabled="busy" @click="showPane('task')">取消</el-button>
              <el-button native-type="submit" type="primary" :loading="busy"
                :disabled="!draft.statement.trim() || !draft.standard_source.trim() || (panel === 'new' && !createTitle.trim())">
                {{ panel === 'new' ? '创建题目' : '保存新版本' }}
              </el-button>
            </div>
          </form>
          <div v-else-if="loading || listLoading" class="workspace-empty" role="status"><p class="muted">正在读取题目资料…</p></div>
          <div v-else-if="!current" class="workspace-empty">
            <div class="empty-icon"><UiIcon name="folder" :size="28" /></div>
            <h3>开始管理测试数据</h3>
            <p class="muted">添加一道题目，即可制定测试目标并查看任务进度。</p>
            <el-button type="primary" @click="openCreate"><span class="button-content"><UiIcon name="plus" :size="16" />新建题目</span></el-button>
          </div>
          <div v-else-if="!problem" class="workspace-empty">
            <p class="muted">未能读取题目资料。</p>
            <el-button @click="loadConversation(selected)">重新读取</el-button>
          </div>
          <WorkspaceNotePanel v-else-if="panel === 'context' && note" :api="api" :note="note" :revision="problem.current_revision"
            :memory-epoch="memoryEpoch" @expired="emit('expired')" />
          <article v-else-if="materials" class="materials-reader">
            <div class="actions form-actions materials-export">
              <a class="text-action" :href="`/api/v1/problems/${problem.id}/revisions/${materials.number}/statement.md`"
                :download="`${problem.title || 'problem'}.md`">导出 Markdown</a>
              <button type="button" class="text-action" :disabled="busy" @click="copyStatementMarkdown">复制 Markdown</button>
              <small v-if="copyMdHint" class="muted" role="status">{{ copyMdHint }}</small>
            </div>
            <section><h3>题目描述</h3><MarkdownView :source="materials.materials.statement" /></section>
            <section v-if="materials.materials.input_description"><h3>输入说明</h3><MarkdownView :source="materials.materials.input_description" /></section>
            <section v-if="materials.materials.output_description"><h3>输出说明</h3><MarkdownView :source="materials.materials.output_description" /></section>
            <details v-if="materials.materials.standard_source"><summary>查看参考程序 · {{ materials.materials.language === 'cpp' ? 'C++' : 'Python' }}</summary>
              <pre>{{ materials.materials.standard_source }}</pre>
            </details>
            <details v-if="materials.materials.generator_source"><summary>查看生成器 · {{ materials.materials.language === 'cpp' ? 'gen.cpp' : 'gen.py' }}</summary>
              <pre>{{ materials.materials.generator_source }}</pre>
            </details>
            <details v-if="materials.materials.validator_source"><summary>查看校验器 · {{ materials.materials.language === 'cpp' ? 'validator.cpp' : 'validate.py' }}</summary>
              <pre>{{ materials.materials.validator_source }}</pre>
            </details>
          </article>
        </div>
      </section>

      <div class="chat-column">
        <div
          class="pane-resizer pane-resizer-chat"
          role="separator"
          aria-orientation="vertical"
          aria-label="调整对话区宽度"
          :aria-valuenow="chatPane.width.value"
          aria-valuemin="320"
          aria-valuemax="720"
          tabindex="0"
          @pointerdown="chatPane.onPointerDown"
          @keydown="chatPane.onKeyDown"
        ></div>
        <ChatPanel v-if="current && problem && note && panel !== 'new'" :key="`${selected}:${problem.current_revision}`" :note="note"
          :api="api" :conversation="selected" :revision="problem.current_revision"
          :config-epoch="configEpoch" :flow-label="flowLabel" :seed-draft="chatSeed"
          :new-chat-disabled="busy || listLoading" :rail-locked="!!decision" @settings="emit('settings')"
          :active-run="!!activeRun" :ready-generation="readyGeneration"
          @expired="emit('expired')" @adopt="(text, seq) => newPlan('planning', text, seq)"
          @start="(text, seq) => void startFromDialogue(text, seq)"
          @resume="stage => void continueFromDialogue(stage)"
          @replace-statement="applyStatement" @replace-material="applyMaterial"
          @replace-materials="applyMaterials"
          @tool-done="event => void onToolDone(event)"
          @stop="stopActiveRun" @preview="newPlan('preview')"
          @live="onAskLive" @seeded="chatSeed = ''" @new-chat="newConversation">
              <template #decision>
                <DecisionPanel v-if="decision" :key="decision.id" :decision="decision" :busy="busy" :goal="decisionGoal"
                  @submit="decide" @ask-help="helpDecision" />
              </template>
              <template #composer-dock>
                <div v-if="!decision && creatingPlan" class="task-actions plan-action-dock">
                  <el-button :disabled="busy" @click="creatingPlan = false">取消</el-button>
                  <el-button type="primary" :loading="busy"
                    :disabled="!goal.trim() || goal.length > 8000 || (planType === 'planning' && !planningConfig)"
                    @click="startRun">
                    {{ planType === 'planning' ? '创建规划任务' : '开始演练' }}
                  </el-button>
                </div>
              </template>
              <form v-if="!decision && creatingPlan" class="form-section task-form flow-card flow-card-now" @submit.prevent="startRun">
                <div><h3>开始规划</h3><p class="muted">确认目标与发送范围后创建任务；也可取消后继续对话，让模型自动判断何时开跑。</p></div>
                <div class="field">
                  <span id="mode-label">任务类型</span>
                  <div class="mode-options" role="group" aria-labelledby="mode-label">
                    <button type="button" :aria-pressed="planType === 'preview'" :disabled="busy" @click="setMode('preview')">流程演练</button>
                    <button type="button" :aria-pressed="planType === 'planning'" :disabled="busy" @click="setMode('planning')">方案规划</button>
                  </div>
                  <p class="muted">{{ planType === 'planning' ? '审阅通过后可下载数据方案，不执行参考程序。' : '演练任务流程，不外发资料或生成数据包。' }}</p>
                </div>
                <label class="field">测试目标
                  <el-input ref="goalInput" v-model="goal" type="textarea" :rows="4" maxlength="8000" aria-label="测试目标" placeholder="例如：重点覆盖空输入、最小规模和上限边界" @beforeinput.capture="replacingGoal" />
                  <span v-if="goal.length > 8000" class="error">请将目标精简到 8000 字以内再提交。</span>
                </label>
                <p v-if="askSource" class="muted adopted-source">目标来源 · Ask 回复 #{{ askSource.seq }}
                  <button type="button" class="text-action" :disabled="busy" @click="askSource = undefined; consent = false">取消关联</button>
                </p>
                <details v-if="previousGoal" class="context-snapshot"><summary>上版未提交的目标 · 资料 V{{ previousGoal.revision }}</summary><p>{{ previousGoal.text }}</p></details>
                <details :key="problem!.current_revision" class="plan-context" @toggle="($event.target as HTMLDetailsElement).open && note.read()">
                  <summary>使用工作区上下文</summary>
                  <p v-if="note.busy" class="muted">正在处理便笺…</p>
                  <div v-if="note.saved?.text && !note.stale" class="context-snapshot">
                    <strong>便笺 V{{ note.saved.version }}</strong><p>{{ note.saved.text }}</p>
                    <button type="button" class="text-action" :disabled="busy || goal.includes(note.saved.text)" @click="addNoteToGoal">
                      {{ goal.includes(note.saved.text) ? '已加入目标' : '加入规划目标' }}
                    </button>
                  </div>
                  <p v-else-if="!note.busy" class="muted">{{ note.error || '当前资料版本尚无已保存的便笺。' }}</p>
                  <p v-if="contextGoalError" class="error" role="alert">{{ contextGoalError }}</p>
                </details>
                <div v-if="planningConfig" class="notice">
                  <UiIcon name="lock" :size="17" />
                  <div><strong>资料发送范围</strong>
                    <p>批准后，{{ planningConfig.data_scope.join('、') }}将发送至 {{ planningConfig.destination }}，由 {{ planningConfig.model }} 处理。参考程序和历史备注不在发送范围内。</p>
                    <details><summary>查看服务信息</summary>
                      <p>最多 {{ planningConfig.max_calls }} 次，输出上限 {{ planningConfig.max_output_tokens }} tokens。</p>
                    </details>
                  </div>
                </div>
                <p v-if="planError" class="error" role="alert">{{ planError }} <button type="button" class="text-action" @click="emit('settings')">设置个人模型</button> · <button type="button" class="text-action" @click="setMode('planning')">重新读取</button></p>
                <p class="muted plan-actions-hint">确认后请使用下方提问框上方的「{{ planType === 'planning' ? '创建规划任务' : '开始演练' }}」。</p>
              </form>
              <template v-if="!decision && !creatingPlan">
                <section v-if="streamingPlan" class="draft-progress flow-card flow-card-now" aria-label="方案草稿">
                  <h3>方案草稿 · 生成中</h3>
                  <p v-if="streamingPlan.total_files != null">预计生成 {{ streamingPlan.total_files }} 组</p>
                  <dl v-if="streamingPlan.allocations.length" class="allocation-list">
                    <div v-for="item in streamingPlan.allocations" :key="item.category"><dt>{{ coverageLabels[item.category] }}</dt><dd>{{ item.count }} 组</dd></div>
                  </dl>
                  <p class="muted">完整方案通过校验后，会留在这轮对话里，后面接着写生成器、校验器和数据包。</p>
                </section>
              </template>
              <template #progress>
                <RunPanel v-if="runs.length" v-model="selectedRun"
                  :api="api" :conversation="selected" :runs="runs" :workflow="workflow"
                  :busy="busy" :connection="connection" :generation-epoch="generationEpoch" embedded
                  @expired="emit('expired')" @update:model-value="creatingPlan = false" @control="control" />
                <p v-if="selectedRun && !workflow" class="flow-card flow-card-now muted run-rail-status" role="status">
                  正在读取运行记录… <button type="button" class="text-action" @click="runFeed?.refresh()">重新读取</button>
                </p>
                <div v-if="finished && !activeRun" class="flow-card actions dialogue-run-actions" :style="{ order: followOrder }">
                  <el-button :disabled="busy"
                    @click="newPlan(finished.run.execution_mode === 'planning' ? 'planning' : 'preview')">新建规划</el-button>
                </div>
              </template>
        </ChatPanel>
        <aside v-else class="surface chat-panel chat-unavailable" aria-label="题目对话">
          <header class="panel-heading heading-with-icon"><UiIcon name="chat" /><h2>题目对话</h2></header>
          <p class="muted">{{ listLoading || loading ? '正在读取题目…' : '选择或创建题目后，即可开始讨论。' }}</p>
          <el-button v-if="panel === 'new'" class="mobile-only" @click="mobilePane = 'workspace'">填写资料</el-button>
          <el-button v-else class="mobile-only" @click="mobilePane = 'nav'">选择题目</el-button>
        </aside>
      </div>
      </div>
    </div>
  </main>
</template>
