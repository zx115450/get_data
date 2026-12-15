<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { ApiClient, ApiError } from './api'
import DeferredReport from './DeferredReport.vue'

type Backend = 'on_demand' | 'postgres' | 'minio'
type Artifact = { kind: 'range.json' | 'generation-kit.zip'; filename: string; media_type: string; size_bytes: number;
  sha256: string; backend: Backend; created_at: string | null; download_path: string }
type Job = { id: string; plan_revision: number; status: 'queued' | 'running' | 'succeeded' | 'failed'; attempt: number; error_code: string | null }
type Catalog = { run_id: string; plan_revision: number; items: Artifact[]; archive_job: Job | null }
const props = defineProps<{ api: ApiClient; runId: string; version: number }>()
const emit = defineEmits<{ expired: []; archived: [] }>()
const path = `/runs/${props.runId}/artifacts`
const storage: Record<Backend, string> = { on_demand: '按需生成，尚未归档', postgres: '已归档至 PostgreSQL', minio: '已归档至 MinIO' }
const archiving = ref(false)
const error = ref('')
const job = ref<Job | null>(null)
const pending = computed(() => job.value?.status === 'queued' || job.value?.status === 'running')
const revision = ref(0)
const lifetime = new AbortController()
let timer: ReturnType<typeof setTimeout> | undefined
let generation = 0
onUnmounted(() => { lifetime.abort(); clearTimeout(timer) })

async function read(signal: AbortSignal) {
  const current = generation
  const catalog = await props.api.get<Catalog>(path, signal)
  if (!signal.aborted && current === generation) {
    if (pending.value && catalog.archive_job?.status === 'succeeded') emit('archived')
    observe(catalog.archive_job)
  }
  return catalog
}
function observe(value: Job | null) {
  clearTimeout(timer)
  generation++
  job.value = value
  if (value && pending.value) schedule(value.id, generation, 1000)
}
function schedule(id: string, current: number, delay: number) {
  timer = setTimeout(async () => {
    try {
      const result = await props.api.get<Job>(path + '/archive/' + id, lifetime.signal)
      if (lifetime.signal.aborted || current !== generation) return
      error.value = ''
      observe(result)
      if (result.status === 'succeeded') { revision.value++; emit('archived') }
    } catch (cause) {
      if (lifetime.signal.aborted || current !== generation) return
      if (cause instanceof ApiError && cause.status === 401) { emit('expired'); return }
      error.value = cause instanceof Error ? cause.message : '暂时无法读取归档进度。'
      if (!(cause instanceof ApiError) || !cause.status || cause.status >= 500) schedule(id, current, 3000)
    }
  }, delay)
}

function downloadPath(path: string) {
  try {
    const url = new URL(path, location.origin)
    if (url.origin === location.origin && url.pathname.startsWith(`/api/v1/runs/${props.runId}/`)) return url.pathname + url.search
  } catch { /* An unusable catalog link must not navigate away from the workspace. */ }
  return undefined
}
async function archive(version: number) {
  if (archiving.value || pending.value) return
  archiving.value = true
  error.value = ''
  try {
    const accepted = await props.api.post<Job>(path + '/archive', { plan_revision: version }, lifetime.signal)
    if (!lifetime.signal.aborted) observe(accepted)
  } catch (cause) {
    if (lifetime.signal.aborted) return
    if (cause instanceof ApiError && cause.status === 401) emit('expired')
    error.value = cause instanceof Error ? cause.message : '归档失败，请重试。'
  } finally { archiving.value = false }
}
</script>

<template>
  <DeferredReport class="artifact-panel" title="制品目录与校验" missing="当前服务未提供该批准版本的制品目录。"
    :load="read" :revision="String(revision)" @expired="emit('expired')" v-slot="{ data }">
    <p>已批准方案 V{{ data.plan_revision }} · {{ data.items.length }} 个文件</p>
    <ul class="artifact-list">
      <li v-for="file in data.items" :key="file.kind">
        <a v-if="downloadPath(file.download_path)" :href="downloadPath(file.download_path)" :download="file.filename">{{ file.filename }}</a>
        <strong v-else>{{ file.filename }}</strong>
        <span class="muted">{{ file.size_bytes.toLocaleString('zh-CN') }} 字节 · {{ storage[file.backend] }}</span>
        <small>SHA-256 <code>{{ file.sha256 }}</code></small>
      </li>
    </ul>
    <el-button v-if="data.plan_revision === version && !pending && (job?.status === 'failed' || (!job && data.items.some(item => item.backend === 'on_demand')))"
      size="small" :disabled="archiving" :loading="archiving" @click="archive(data.plan_revision)">{{ job?.status === 'failed' ? '重新归档' : '归档本版制品' }}</el-button>
    <p v-if="job?.status === 'queued'" class="muted" role="status">{{ job.attempt > 1 ? '归档等待重试' : '已排队，等待归档' }} · 第 {{ job.attempt }} 次</p>
    <p v-else-if="job?.status === 'running'" class="muted" role="status">正在归档并校验文件…</p>
    <p v-else-if="job?.status === 'succeeded'" class="muted" role="status">已归档方案 V{{ job.plan_revision }} 的制品。</p>
    <p v-else-if="job?.status === 'failed'" class="error" role="alert">归档失败（{{ job.error_code }}），任务 {{ job.id }}。</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
  </DeferredReport>
</template>

<style scoped>
.artifact-list { list-style: none; padding: 0; margin: .4rem 0; }
.artifact-list li { display: grid; gap: .15rem; border-top: 1px solid var(--border); padding-block: .5rem; }
.artifact-list li > a { color: var(--accent-strong); font-weight: 600; }
.artifact-list code { overflow-wrap: anywhere; user-select: all; }
</style>
