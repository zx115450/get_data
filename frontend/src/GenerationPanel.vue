<script setup lang="ts">
import { computed, inject, nextTick, onMounted, onUnmounted, ref, watch, watchEffect } from 'vue'
import { ApiClient, ApiError } from './api'
import { choiceRailKey, type ChoiceRailModel } from './choiceRail'

type Job = {
  id: string
  plan_revision: number
  status: 'queued' | 'running' | 'succeeded' | 'failed'
  attempt: number
  error_code: string | null
  error_message: string | null
  generator_sha256: string
  validator_sha256: string
  generator_suffix: string | null
  validator_suffix: string | null
  data_sha256: string | null
  data_size_bytes: number | null
  report: {
    count?: number
    unique_inputs?: number
    tune?: 'generator' | 'validator'
    phase?: string
    entry?: 'generator' | 'validator' | 'pack'
    draft?: string
    draft_chars?: number
    thinking?: string
    detail?: string
    failure?: string
    analysis?: {
      side?: 'generator' | 'validator' | 'checker' | 'standard' | 'either'
      title?: string
      summary?: string
      advice?: string
      agent_prompt?: string
    }
    checker_source?: string
  } | null
  download_path: string | null
  created_at?: string
}
type PackDownload = {
  id: string
  run_id: string
  plan_revision: number
  version: number
  created_at: string
  data_sha256: string
  data_size_bytes: number | null
  count: number | null
  download_path: string
}
type Catalog = {
  run_id: string
  plan_revision: number
  input_revision: number
  language: 'cpp' | 'python'
  generator_name: string
  validator_name: string
  programs_ready: boolean
  generator_ready: boolean
  validator_ready: boolean
  programs_revision: number | null
  missing_programs: string[]
  latest_revision: number
  latest_programs_ready: boolean
  auto_fill_available: boolean
  job: Job | null
  packs: PackDownload[]
}
type Stage = 'generator' | 'validator' | 'pack'

const props = defineProps<{ api: ApiClient; runId: string; version: number; after: number }>()
const emit = defineEmits<{ expired: []; generated: [] }>()

const path = `/runs/${props.runId}/generation`
const submitting = ref(false)
const error = ref('')
const catalog = ref<Catalog | null>(null)
const catalogError = ref('')
const job = ref<Job | null>(null)
const pending = computed(() => job.value?.status === 'queued' || job.value?.status === 'running')
const asksTune = computed(() => job.value?.status === 'failed' && job.value.error_code === 'PROGRAM_NEEDS_TUNE')
const failed = computed(() => job.value?.status === 'failed')
const failureDetail = computed(() => {
  const detail = job.value?.report?.detail || job.value?.report?.failure || job.value?.error_message
  return typeof detail === 'string' && detail.trim() ? detail.trim() : ''
})
const failureAnalysis = computed(() => {
  const analysis = job.value?.report?.analysis
  if (!analysis || typeof analysis !== 'object') return null
  const title = typeof analysis.title === 'string' ? analysis.title.trim() : ''
  const summary = typeof analysis.summary === 'string' ? analysis.summary.trim() : ''
  const advice = typeof analysis.advice === 'string' ? analysis.advice.trim() : ''
  const agentPrompt = typeof analysis.agent_prompt === 'string' ? analysis.agent_prompt.trim() : ''
  if (!title && !summary && !advice && !agentPrompt) return null
  return {
    side: analysis.side,
    title: title || '打包失败说明',
    summary,
    advice,
    agentPrompt,
  }
})
const placedAt = computed(() => {
  const created = Date.parse(job.value?.created_at ?? '')
  if (!Number.isFinite(created)) return Math.min(2_147_483_640, props.after + 1)
  return Math.min(2_147_483_640, Math.max(1, Math.floor(created / 1000)))
})
const tuneSide = computed(() => {
  const side = failureAnalysis.value?.side
  if (side === 'generator' || side === 'validator' || side === 'checker') return side
  const text = `${job.value?.error_message ?? ''}\n${failureDetail.value}`.toLowerCase()
  const generator = text.includes('生成器') || text.includes('generator')
  const validator = text.includes('校验器') || text.includes('validator')
  if (generator && !validator) return 'generator'
  if (validator && !generator) return 'validator'
  return 'either'
})
const writingSide = computed(() => {
  const phase = job.value?.report?.phase
  if (!pending.value) return null
  if (phase === 'generator' || phase === 'validator' || phase === 'checker' || phase === 'pack' || phase === 'explain') {
    return phase
  }
  return job.value?.report?.entry ?? 'generator'
})
const copyHint = ref('')
const stageDone = computed(() =>
  job.value?.status === 'succeeded' && (job.value.report?.entry === 'generator' || job.value.report?.entry === 'validator')
    ? job.value.report.entry
    : null)
const liveDraft = computed(() => {
  const draft = job.value?.report?.draft
  if (typeof draft !== 'string' || !draft.trim()) return ''
  if (pending.value) {
    if (writingSide.value === 'pack') return ''
    return draft.trim()
  }
  if (stageDone.value) return draft.trim()
  return ''
})
const liveThinking = computed(() => {
  if (writingSide.value === 'pack') return ''
  const text = job.value?.report?.thinking
  if (typeof text !== 'string' || !text.trim()) return ''
  if (pending.value || stageDone.value) return text.trim()
  return ''
})
const draftChars = computed(() => {
  const chars = job.value?.report?.draft_chars
  return typeof chars === 'number' && chars > 0 ? chars : liveDraft.value.length
})
const showThinking = computed(() =>
  pending.value && writingSide.value !== 'pack' && (!!liveThinking.value || !liveDraft.value))
const thinkLiveEl = ref<HTMLElement>()
const draftLiveEl = ref<HTMLElement>()

function stickEnd(el: HTMLElement | null | undefined) {
  if (el?.clientHeight) el.scrollTop = el.scrollHeight
}

watch([liveThinking, liveDraft, pending], () => {
  if (!pending.value) return
  void nextTick(() => {
    stickEnd(thinkLiveEl.value)
    stickEnd(draftLiveEl.value)
  })
})

const packs = computed(() => catalog.value?.packs ?? [])
const packDone = computed(() =>
  packs.value.length > 0 || (job.value?.status === 'succeeded' && !!job.value.data_sha256))

function formatBytes(size: number | null | undefined) {
  if (size == null || !Number.isFinite(size) || size < 0) return ''
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / (1024 * 1024)).toFixed(1)} MB`
}

function formatPackTime(iso: string) {
  const time = new Date(iso)
  if (!Number.isFinite(time.getTime())) return ''
  return time.toLocaleString([], {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
  })
}
const canWriteGenerator = computed(() =>
  !!catalog.value?.auto_fill_available && !pending.value)
const canWriteValidator = computed(() =>
  !!catalog.value?.auto_fill_available && !!catalog.value.generator_ready && !pending.value)
const canPack = computed(() =>
  !!catalog.value?.generator_ready && !!catalog.value.validator_ready && !pending.value)

const lifetime = new AbortController()
let timer: ReturnType<typeof setTimeout> | undefined
let generation = 0
const choiceRail = inject(choiceRailKey, null)
/** Avoid re-queueing the same linear gen/val step after auto-start. */
const autoStarted = ref(new Set<string>())

onUnmounted(() => {
  lifetime.abort()
  clearTimeout(timer)
  for (const handle of downloadCooldownTimers.values()) clearTimeout(handle)
  downloadCooldownTimers.clear()
  choiceRail?.set(null)
})
onMounted(() => { void loadCatalog() })

function autoStartKey(data: Catalog, stage: Stage) {
  return `${data.run_id}:${data.plan_revision}:${stage}`
}

/** Happy path: write generator then validator without a choice rail. */
function maybeAutoStartPrograms(data: Catalog): boolean {
  if (pending.value || submitting.value || asksTune.value || failed.value) return false
  if (!data.auto_fill_available) return false
  let stage: Stage | null = null
  if (!data.generator_ready && canWriteGenerator.value) stage = 'generator'
  else if (data.generator_ready && !data.validator_ready && canWriteValidator.value) stage = 'validator'
  if (!stage) return false
  const key = autoStartKey(data, stage)
  if (autoStarted.value.has(key)) return true
  autoStarted.value = new Set(autoStarted.value).add(key)
  void start(stage)
  return true
}

watchEffect(() => {
  if (!choiceRail) return
  if (pending.value || !catalog.value || submitting.value) {
    choiceRail.set(null)
    return
  }
  if (asksTune.value) {
    const options = [
      {
        id: 'generator',
        label: '修改生成器',
        hint: tuneSide.value === 'generator' ? '解读更像这一侧' : undefined,
        recommend: tuneSide.value === 'generator',
      },
      {
        id: 'validator',
        label: '修改校验器',
        hint: tuneSide.value === 'validator' ? '解读更像这一侧' : undefined,
        recommend: tuneSide.value === 'validator',
      },
    ]
    if (tuneSide.value === 'checker' || failureDetail.value.includes('特殊判题') || job.value?.report?.checker_source) {
      options.push({
        id: 'checker',
        label: '修改特殊判题',
        hint: tuneSide.value === 'checker' ? '解读更像这一侧' : undefined,
        recommend: tuneSide.value === 'checker',
      })
    }
    const model: ChoiceRailModel = {
      id: `tune-${job.value?.id ?? 'none'}`,
      question: '选择要微调的一侧',
      hint: '回车后立即开始微调这一侧',
      actionLabel: '开始微调',
      options,
      confirm(id) {
        if (id === 'generator' || id === 'validator' || id === 'checker') void tune(id)
      },
    }
    choiceRail.set(model)
    return
  }
  // Pack success should end with download, not another forced 1/2/3 rail.
  if (packDone.value) {
    choiceRail.set(null)
    return
  }
  const data = catalog.value
  // Generator → validator runs automatically; only pack (or failure tune) needs a choice.
  if (maybeAutoStartPrograms(data)) {
    choiceRail.set(null)
    return
  }
  if (data.generator_ready && data.validator_ready && canPack.value) {
    choiceRail.set({
      id: `pack-${data.run_id}-${data.plan_revision}`,
      question: '打包测例',
      hint: '生成器和校验器都齐了；回车开始打包',
      actionLabel: '开始打包',
      options: [{
        id: 'pack',
        label: '打包 data.zip',
        hint: '在沙盒跑测例并生成可下载的数据包',
        recommend: true,
      }],
      confirm(id) {
        if (id === 'pack') void start('pack')
      },
    })
    return
  }
  choiceRail.set(null)
})

async function loadCatalog() {
  try {
    catalog.value = await read(lifetime.signal)
    catalogError.value = ''
  } catch (cause) {
    if (lifetime.signal.aborted) return
    if (cause instanceof ApiError && cause.status === 401) emit('expired')
    catalogError.value = cause instanceof Error ? cause.message : '暂时无法读取生成步骤。'
  }
}

async function read(signal: AbortSignal) {
  const current = generation
  const catalog = await props.api.get<Catalog>(path, signal)
  if (!signal.aborted && current === generation) {
    if (pending.value && catalog.job?.status === 'succeeded' && catalog.job.data_sha256) emit('generated')
    observe(catalog.job)
  }
  return catalog
}

function observe(value: Job | null) {
  clearTimeout(timer)
  generation++
  job.value = value
  if (value && (value.status === 'queued' || value.status === 'running')) {
    const writing = !!value.report?.draft || !!value.report?.thinking
      || ['generator', 'validator', 'checker', 'explain'].includes(value.report?.phase ?? '')
    schedule(value.id, generation, writing ? 400 : 1000)
  } else if (value?.status === 'succeeded') {
    void refreshCatalog()
  }
}

async function refreshCatalog() {
  try {
    const next = await props.api.get<Catalog>(path, lifetime.signal)
    if (!lifetime.signal.aborted) {
      catalog.value = next
      if (next.job) job.value = next.job
    }
  } catch { /* keep the last known step visible */ }
}

function schedule(id: string, current: number, delay: number) {
  timer = setTimeout(async () => {
    try {
      const result = await props.api.get<Job>(`${path}/${id}`, lifetime.signal)
      if (lifetime.signal.aborted || current !== generation) return
      error.value = ''
      observe(result)
      if (result.status === 'succeeded' && result.data_sha256) emit('generated')
    } catch (cause) {
      if (lifetime.signal.aborted || current !== generation) return
      if (cause instanceof ApiError && cause.status === 401) { emit('expired'); return }
      error.value = cause instanceof Error ? cause.message : '暂时无法读取生成进度。'
      if (!(cause instanceof ApiError) || !cause.status || cause.status >= 500) {
        schedule(id, current, 3000)
      }
    }
  }, delay)
}

function downloadPath(link: string | null | undefined) {
  if (!link) return undefined
  try {
    const url = new URL(link, location.origin)
    if (url.origin === location.origin && url.pathname.startsWith(`/api/v1/runs/${props.runId}/`)) {
      return url.pathname + url.search
    }
  } catch { /* keep the panel from navigating away on a bad catalog link */ }
  return undefined
}

/** Brief gray-out after click so double-clicks don't fire two downloads. */
const downloadCooldown = ref(new Set<string>())
const downloadCooldownTimers = new Map<string, ReturnType<typeof setTimeout>>()

function markDownloadClicked(packId: string, event: MouseEvent) {
  const pack = packs.value.find(item => item.id === packId)
  if (!pack || !downloadPath(pack.download_path)) {
    event.preventDefault()
    return
  }
  if (downloadCooldown.value.has(packId)) {
    event.preventDefault()
    return
  }
  downloadCooldown.value = new Set(downloadCooldown.value).add(packId)
  const prior = downloadCooldownTimers.get(packId)
  if (prior) clearTimeout(prior)
  downloadCooldownTimers.set(packId, setTimeout(() => {
    downloadCooldownTimers.delete(packId)
    const next = new Set(downloadCooldown.value)
    next.delete(packId)
    downloadCooldown.value = next
  }, 2800))
}

async function tune(target: 'generator' | 'validator' | 'checker') {
  const current = job.value
  if (!current || submitting.value || pending.value || !asksTune.value) return
  submitting.value = true
  error.value = ''
  try {
    const accepted = await props.api.post<Job>(`${path}/${current.id}/tune`, { target }, lifetime.signal)
    if (!lifetime.signal.aborted) observe(accepted)
  } catch (cause) {
    if (lifetime.signal.aborted) return
    if (cause instanceof ApiError && cause.status === 401) emit('expired')
    error.value = cause instanceof Error ? cause.message : '提交微调失败，请重试。'
  } finally {
    submitting.value = false
  }
}

async function start(stage: Stage) {
  if (submitting.value || pending.value || !catalog.value) return
  if (catalog.value.plan_revision !== props.version) return
  submitting.value = true
  error.value = ''
  try {
    const accepted = await props.api.post<Job>(path, {
      plan_revision: catalog.value.plan_revision,
      entry: stage,
    }, lifetime.signal)
    if (!lifetime.signal.aborted) observe(accepted)
  } catch (cause) {
    // Keep autoStarted key to avoid tight retry loops; use「重试」to clear and re-queue.
    if (lifetime.signal.aborted) return
    if (cause instanceof ApiError && cause.status === 401) emit('expired')
    error.value = cause instanceof Error ? cause.message : '提交失败，请重试。'
  } finally {
    submitting.value = false
  }
}

function retryLinearPrograms() {
  const data = catalog.value
  if (!data || pending.value || submitting.value) return
  let stage: Stage | null = null
  if (!data.generator_ready && canWriteGenerator.value) stage = 'generator'
  else if (data.generator_ready && !data.validator_ready && canWriteValidator.value) stage = 'validator'
  if (!stage) return
  const key = autoStartKey(data, stage)
  const next = new Set(autoStarted.value)
  next.delete(key)
  next.add(key)
  autoStarted.value = next
  void start(stage)
}

function heading() {
  if (asksTune.value || (failed.value && failureAnalysis.value)) return '打包时程序出错了'
  if (failed.value) return '生成失败'
  if (pending.value && writingSide.value === 'explain') return '正在解读失败原因'
  if (pending.value && writingSide.value === 'generator') return '正在写生成器'
  if (pending.value && writingSide.value === 'validator') return '正在写校验器'
  if (pending.value && writingSide.value === 'pack') return '正在打包测例'
  if (pending.value) return '正在准备下一步'
  if (packDone.value) return '数据包已就绪'
  if (stageDone.value === 'generator') return '生成器写好了'
  if (stageDone.value === 'validator') return '校验器写好了'
  if (catalog.value?.generator_ready && catalog.value.validator_ready) return '可以打包测例了'
  if (catalog.value?.generator_ready) return '正在自动写校验器'
  if (catalog.value?.auto_fill_available) return '方案已批准，正在自动写生成器'
  return '方案已批准，分步写出程序'
}

function body() {
  const data = catalog.value
  if (!data) return '正在读取当前进度…'
  if (asksTune.value) {
    return failureAnalysis.value
      ? '下面是模型对日志的解读。确认后选一侧微调，或把修改说明复制给助手。'
      : '下面是失败原文。选一侧后，我会只改这一侧，再继续打包。'
  }
  if (failed.value && failureAnalysis.value) {
    return '模型已根据失败日志给出修改建议。可复制说明去改生成器 / 校验器，再回来打包。'
  }
  if (pending.value && writingSide.value === 'explain') {
    return '打包失败了，正在根据日志说明该改生成器还是校验器…'
  }
  if (pending.value && writingSide.value === 'generator') {
    if (liveDraft.value) {
      return `按已批准方案写 ${data.generator_name}，已写出 ${draftChars.value.toLocaleString('zh-CN')} 字。`
    }
    if (job.value?.status === 'queued') return `已排队，准备写 ${data.generator_name}…`
    return `按已批准方案写 ${data.generator_name}`
  }
  if (pending.value && writingSide.value === 'validator') {
    if (liveDraft.value) {
      return `对齐生成器读入顺序写 ${data.validator_name}，已写出 ${draftChars.value.toLocaleString('zh-CN')} 字。`
    }
    if (job.value?.status === 'queued') return `已排队，准备写 ${data.validator_name}…`
    return `对齐生成器读入顺序写 ${data.validator_name}`
  }
  if (pending.value && writingSide.value === 'pack') {
    return '生成器和校验器都齐了，正在沙盒里跑测例并打 data.zip。'
  }
  if (packDone.value) {
    const latest = packs.value[0]
    const count = latest?.count ?? job.value?.report?.count ?? '—'
    const versions = packs.value.length
    return versions > 1
      ? `本会话已保存 ${versions} 个 data.zip 版本；最新一版约 ${count} 组。请到下方下载区取用，或展开「需要重做」。`
      : `已生成 ${count} 组测例并保存到本会话。请到下方下载区取用，或展开「需要重做」。`
  }
  if (stageDone.value === 'generator') {
    return `${data.generator_name} 已写入资料，接着会自动写校验器。`
  }
  if (stageDone.value === 'validator') {
    return `${data.validator_name} 已写入资料。两边都齐了，确认后打包即可。`
  }
  if (data.generator_ready && data.validator_ready) {
    return '生成器和校验器都在，确认后打包；若要重做某一侧，展开下方「需要重做」。'
  }
  if (data.generator_ready) {
    return `生成器已在，正在自动写 ${data.validator_name}，无需再选一步。`
  }
  if (!data.auto_fill_available) {
    return '还没有个人模型，也还没有源码。请先配置模型，或到「编辑资料」粘贴生成器 / 校验器。'
  }
  return `将自动写 ${data.generator_name}，再写 ${data.validator_name}；齐了之后再确认打包。源码会在对话里展开。`
}

async function copyAgentPrompt() {
  const text = failureAnalysis.value?.agentPrompt
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
    copyHint.value = '已复制修改说明'
  } catch {
    copyHint.value = '复制失败，请手动选中下方说明'
  }
  window.setTimeout(() => { copyHint.value = '' }, 2400)
}
</script>

<template>
  <div class="generation-block">
    <article class="chat-message assistant generation-turn" :style="{ order: placedAt }" aria-label="生成与打包">
      <div class="message-meta">
        <span class="message-avatar" aria-hidden="true">助</span>
        <strong>造数助手</strong>
      </div>
      <div class="chat-bubble generation-bubble"
        :data-writing="pending && (liveDraft || liveThinking) ? 'true' : undefined"
        :class="{ 'ask-thinking': showThinking && !liveDraft }">
        <p v-if="catalogError" class="error" role="alert">{{ catalogError }}</p>
        <template v-else>
          <p><strong>{{ heading() }}</strong></p>
          <p class="muted">{{ body() }}</p>

          <header v-if="showThinking" class="ask-thinking-heading">
            <span class="ask-thinking-pulse" aria-hidden="true" />
            <strong class="thinking-label">{{ liveDraft ? '正在写源码' : '思考中' }}</strong>
          </header>
          <details v-if="liveThinking" class="thinking-block" :open="pending && !liveDraft">
            <summary>思考过程</summary>
            <pre ref="thinkLiveEl" class="thinking-copy">{{ liveThinking }}<span v-if="pending && !liveDraft" class="draft-caret" aria-hidden="true" /></pre>
          </details>

          <pre v-if="liveDraft" ref="draftLiveEl" class="program-draft" aria-live="polite">{{ liveDraft }}<span v-if="pending" class="draft-caret" aria-hidden="true" /></pre>

          <section v-if="failureAnalysis && (asksTune || failed)" class="failure-advice" aria-label="失败解读">
            <p><strong>{{ failureAnalysis.title }}</strong></p>
            <p v-if="failureAnalysis.summary" class="muted">{{ failureAnalysis.summary }}</p>
            <pre v-if="failureAnalysis.advice" class="advice-body">{{ failureAnalysis.advice }}</pre>
            <div v-if="failureAnalysis.agentPrompt" class="advice-actions">
              <button type="button" class="text-action" @click="copyAgentPrompt">复制给助手的修改说明</button>
              <small v-if="copyHint" class="muted">{{ copyHint }}</small>
            </div>
            <details v-if="failureAnalysis.agentPrompt" class="agent-prompt-block">
              <summary>给编程助手的完整说明</summary>
              <pre class="advice-body">{{ failureAnalysis.agentPrompt }}</pre>
            </details>
            <details v-if="failureDetail" class="raw-failure" open>
              <summary>原始失败日志</summary>
              <pre class="failure-log">{{ failureDetail }}</pre>
            </details>
          </section>

          <p v-if="asksTune && !failureAnalysis" class="error" role="alert">
            {{ failureDetail || job?.error_message || '打包失败，请在下方选择要修改的一侧。' }}
          </p>
          <details v-if="!pending && catalog && (packDone || (catalog.generator_ready && catalog.validator_ready))"
            class="redo-steps">
            <summary>需要重做？</summary>
            <div class="redo-actions">
              <button type="button" class="text-action" :disabled="submitting || !canWriteGenerator"
                @click="start('generator')">重写生成器 · {{ catalog.generator_name }}</button>
              <button type="button" class="text-action" :disabled="submitting || !canWriteValidator"
                @click="start('validator')">重写校验器 · {{ catalog.validator_name }}</button>
              <button type="button" class="text-action" :disabled="submitting || !canPack"
                @click="start('pack')">重新打包 data.zip</button>
            </div>
          </details>
          <template v-if="failed && !asksTune && !failureAnalysis">
            <p class="error" role="alert">
              生成失败（{{ job?.error_code }}）{{ job?.error_message ? `：${job.error_message}` : '' }}
            </p>
            <details v-if="failureDetail" class="raw-failure" open>
              <summary>原始失败日志</summary>
              <pre class="failure-log">{{ failureDetail }}</pre>
            </details>
            <button v-if="catalog && (!catalog.generator_ready || !catalog.validator_ready)"
              type="button" class="tool-confirm-btn" :disabled="submitting"
              @click="retryLinearPrograms">重试自动写出</button>
          </template>
          <p v-if="error" class="error" role="alert">{{ error }}
            <button v-if="!failed && catalog && (!catalog.generator_ready || !catalog.validator_ready)"
              type="button" class="text-action" :disabled="submitting"
              @click="retryLinearPrograms">重试</button>
          </p>
        </template>
      </div>
    </article>

    <section
      v-if="packs.length"
      class="pack-downloads"
      :style="{ order: placedAt }"
      aria-label="本会话数据包下载"
    >
      <header class="pack-downloads-header">
        <strong>数据包下载</strong>
        <span class="muted">本会话共 {{ packs.length }} 版，独立于对话消息</span>
      </header>
      <div class="pack-download-list">
        <a
          v-for="(pack, index) in packs"
          :key="pack.id"
          class="pack-download-btn"
          :class="{ latest: index === 0, clicked: downloadCooldown.has(pack.id) }"
          :href="downloadPath(pack.download_path) || undefined"
          :download="downloadPath(pack.download_path) ? `data-v${pack.version}.zip` : undefined"
          :aria-disabled="(!downloadPath(pack.download_path) || downloadCooldown.has(pack.id)) || undefined"
          @click="markDownloadClicked(pack.id, $event)"
        >
          <span class="pack-download-label">
            {{ downloadCooldown.has(pack.id) ? '已开始下载' : `下载第 ${pack.version} 版` }}
            <em v-if="index === 0 && !downloadCooldown.has(pack.id)">最新</em>
          </span>
          <small class="muted">
            <template v-if="pack.count != null">{{ pack.count }} 组</template>
            <template v-if="formatBytes(pack.data_size_bytes)">
              <template v-if="pack.count != null"> · </template>{{ formatBytes(pack.data_size_bytes) }}
            </template>
            <template v-if="formatPackTime(pack.created_at)">
              <template v-if="pack.count != null || formatBytes(pack.data_size_bytes)"> · </template>{{ formatPackTime(pack.created_at) }}
            </template>
          </small>
        </a>
      </div>
    </section>
  </div>
</template>

<style scoped>
.generation-block { display: contents; }
.generation-turn { min-width: 0; }
.generation-bubble { display: grid; gap: 10px; }
.generation-bubble > p { margin: 0; }
.generation-bubble[data-writing='true'] {
  border-left: 2px solid color-mix(in srgb, var(--accent) 45%, transparent);
  padding-left: 10px;
}
.pack-downloads {
  display: grid;
  gap: 10px;
  width: min(100%, 520px);
  margin: 4px 0 10px;
  padding: 12px 14px;
  border: 1px solid color-mix(in srgb, var(--accent-border) 75%, var(--border));
  border-radius: 12px;
  background:
    linear-gradient(180deg, color-mix(in srgb, var(--accent-soft) 55%, #fff), #fff);
  box-shadow: 0 8px 20px rgba(36, 88, 206, .06);
}
.pack-downloads-header {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
}
.pack-downloads-header strong {
  font-size: .95rem;
  color: var(--accent-strong);
}
.pack-download-list {
  display: grid;
  gap: 8px;
}
.pack-download-btn {
  display: grid;
  gap: 3px;
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid var(--accent-border);
  border-radius: 10px;
  background: var(--accent-soft);
  color: var(--accent-strong);
  text-decoration: none;
  font-weight: 650;
  transition: transform .14s ease, box-shadow .14s ease, background .14s ease, border-color .14s ease;
}
.pack-download-btn:hover {
  text-decoration: none;
  background: #fff;
  transform: translateY(-1px);
  box-shadow: 0 6px 14px rgba(36, 88, 206, .12);
}
.pack-download-btn.latest {
  border-color: color-mix(in srgb, var(--accent) 45%, transparent);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--accent) 12%, transparent);
}
.pack-download-btn[aria-disabled='true'],
.pack-download-btn.clicked {
  opacity: .45;
  pointer-events: none;
  transform: none;
  box-shadow: none;
  background: color-mix(in srgb, var(--subtle) 70%, #fff);
  color: #6a7c90;
  border-color: var(--border);
  cursor: default;
}
.pack-download-label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.pack-download-label em {
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--accent-border) 80%, transparent);
  background: #fff;
  color: var(--accent-strong);
  font-size: .68rem;
  font-style: normal;
  font-weight: 650;
}
.pack-download-btn small {
  font-weight: 500;
  overflow-wrap: anywhere;
}
.redo-steps {
  margin: 0;
  padding: 8px 10px;
  border: 1px dashed color-mix(in srgb, var(--border) 90%, transparent);
  border-radius: 8px;
  background: color-mix(in srgb, var(--subtle) 70%, #fff);
}
.redo-steps summary {
  color: var(--ink-muted);
  font-size: .82rem;
  font-weight: 620;
}
.redo-actions {
  display: grid;
  gap: 6px;
  margin-top: 8px;
  justify-items: start;
}
.program-draft {
  position: relative;
  max-height: 240px;
  overflow: auto;
  margin: 0;
  padding: 8px 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: .78rem;
  line-height: 1.45;
  color: #243447;
}
.draft-caret {
  display: inline-block;
  width: .55ch;
  height: 1em;
  margin-left: 1px;
  vertical-align: -0.12em;
  background: var(--accent-strong);
  animation: draft-blink 1s steps(1) infinite;
}
@keyframes draft-blink { 50% { opacity: 0; } }
@media (prefers-reduced-motion: reduce) {
  .draft-caret { animation: none; opacity: .55; }
}
.failure-advice {
  display: grid;
  gap: 8px;
  padding: 2px 0 2px 10px;
  border: 0;
  border-left: 2px solid color-mix(in srgb, var(--error, #c44) 45%, transparent);
  border-radius: 0;
  background: transparent;
}
.failure-advice > p { margin: 0; }
.advice-body, .failure-log {
  max-height: 220px; overflow: auto; margin: 0; padding: 10px 12px;
  border-radius: 8px; background: var(--subtle, #f4f7fb); white-space: pre-wrap; overflow-wrap: anywhere;
  font-size: .82rem; line-height: 1.45;
}
.advice-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.agent-prompt-block, .raw-failure {
  margin: 0;
  border: 0;
}
.agent-prompt-block summary, .raw-failure summary {
  cursor: pointer;
  color: #5b6b7c;
  font-size: .82rem;
}
.download-row { margin: 0; }
.download-link { color: var(--accent-strong); font-weight: 600; }
code { overflow-wrap: anywhere; user-select: all; }
</style>
