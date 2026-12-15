<script setup lang="ts">
import { onUnmounted, ref, watch } from 'vue'
import { ApiClient, ApiError } from './api'
import { noteAddition, type WorkspaceNote } from './workspaceNote'

type Citation = { source: string; revision: string; document: string; anchor: string; title: string; text: string }
const props = defineProps<{ api: ApiClient; note: WorkspaceNote }>()
const emit = defineEmits<{ expired: [] }>()
const query = ref('')
const results = ref<Citation[] | null>(null)
const error = ref('')
const busy = ref(false)
let reading: AbortController | undefined

function reset() {
  reading?.abort()
  reading = undefined
  results.value = null
  busy.value = false
  error.value = ''
}
watch(query, reset, { flush: 'sync' })
watch(() => props.note, () => { query.value = ''; reset() })
onUnmounted(reset)

async function search() {
  if (!query.value.trim() || busy.value) return
  reset()
  const request = new AbortController()
  reading = request
  busy.value = true
  try {
    const found = await props.api.post<Citation[]>('/knowledge/search', { query: query.value.trim() }, request.signal)
    if (!request.signal.aborted) results.value = found
  } catch (cause) {
    if (request.signal.aborted) return
    if (cause instanceof ApiError && cause.status === 401) emit('expired')
    error.value = cause instanceof Error ? cause.message : '检索失败，请重试。'
  } finally { if (!request.signal.aborted) busy.value = false }
}
function addition(hit: Citation) {
  const reference = `[指南 ${hit.source}/${hit.anchor}@${hit.revision.slice(0, 12)} · ${hit.title}]`
  return noteAddition(props.note.draft, reference + '\n' + hit.text)
}
function insert(hit: Citation) {
  const change = addition(hit)
  if (props.note.saved && !props.note.busy && !change.duplicate && !change.tooLong) props.note.draft = change.text
}
</script>

<template>
  <details class="context-snapshot guide-search">
    <summary>检索出题指南</summary>
    <form class="actions" @submit.prevent="search">
      <label class="field">查询出题知识
        <input v-model="query" class="native-input" placeholder="例如，不可达的情况如何覆盖？" maxlength="160" />
      </label>
      <el-button native-type="submit" :disabled="!query.trim() || busy" :loading="busy">检索指南</el-button>
    </form>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="results?.length === 0" class="muted" role="status">当前指南没有匹配的段落。</p>
    <article v-for="hit in results" :key="hit.source + '/' + hit.anchor">
      <strong>{{ hit.title }}</strong><p>{{ hit.text }}</p>
      <a :href="`/api/v1/knowledge/sources/${encodeURIComponent(hit.source)}?revision=${encodeURIComponent(hit.revision)}`"
        target="_blank" rel="noopener">原文 · {{ hit.document }}</a>
      <button type="button" class="text-action" :disabled="!note.saved || note.busy || addition(hit).duplicate || addition(hit).tooLong"
        @click="insert(hit)">{{ addition(hit).duplicate ? '已加入草稿' : '将引用加入便笺草稿' }}</button>
      <p v-if="addition(hit).tooLong && !addition(hit).duplicate" class="muted">追加后超过 2400 字，请先精简草稿。</p>
    </article>
  </details>
</template>

<style scoped>
.guide-search form { align-items: end; margin-block: 12px; }
.guide-search .field { flex: 1; }
.guide-search article { border-top: 1px solid var(--line, #dde3ec); padding-block: .7rem; }
.guide-search article p { margin-block: .4rem; }
.guide-search article a { margin-right: 1rem; }
</style>
