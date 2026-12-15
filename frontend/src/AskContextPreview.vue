<script setup lang="ts">
import { onUnmounted, ref, watch } from 'vue'
import { ApiClient, ApiError } from './api'
import MarkdownView from './MarkdownView.vue'

const props = defineProps<{
  api: ApiClient; conversation: string; revision: number; question: string
  contextVersion?: number | null; includeHistory: boolean
}>()
const emit = defineEmits<{ expired: []; snapshot: [digest: string | null]; staleNote: [] }>()
type Preview = {
  input_revision: number; materials: { statement: string; input_description: string; output_description: string }
  question: string; history: { question: string; answer: string }[]
  workspace_context_version: number | null; workspace_context: string | null; used_bytes: number; budget_bytes: number
  preview_digest: string
}
const fields = { statement: '题面', input_description: '输入说明', output_description: '输出说明' } as const
const data = ref<Preview | null>(null)
const busy = ref(false)
const error = ref('')
let reading: AbortController | undefined

function clear() {
  reading?.abort()
  reading = undefined
  data.value = null
  emit('snapshot', null)
  error.value = ''
  busy.value = false
}
watch(() => [props.conversation, props.revision, props.question, props.contextVersion, props.includeHistory], clear, { flush: 'sync' })
onUnmounted(clear)

async function preview() {
  if (data.value) { data.value = null; return }
  if (busy.value || !props.question.trim()) return
  const controller = new AbortController()
  reading = controller
  busy.value = true
  error.value = ''
  try {
    const body = { text: props.question.trim(), input_revision: props.revision, include_history: props.includeHistory,
      workspace_context_version: props.contextVersion ?? null }
    const result = await props.api.post<Preview>(`/conversations/${props.conversation}/ask/context-preview`, body, controller.signal)
    if (!controller.signal.aborted) {
      data.value = result
      emit('snapshot', result.preview_digest)
    }
  } catch (cause) {
    if (controller.signal.aborted) return
    if (cause instanceof ApiError && cause.status === 401) emit('expired')
    if (cause instanceof ApiError && cause.code === 'WORKSPACE_CONTEXT_CHANGED') {
      emit('staleNote')
      return
    }
    error.value = cause instanceof ApiError && cause.status === 404 ? '当前工作台服务尚未提供预览。'
      : cause instanceof Error ? cause.message : '无法读取预览，请重试。'
  } finally { if (!controller.signal.aborted) busy.value = false }
}
</script>

<template>
  <div class="context-preview">
    <button type="button" class="text-action" :disabled="busy || !question.trim()" :aria-expanded="!!data" @click="preview">
      {{ busy ? '正在读取预览…' : data ? '收起预览' : '预览本轮上下文' }}
    </button>
    <span v-if="!question.trim()" class="muted">填写提问后可预览。</span>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <section v-if="data" class="context-contents" aria-label="本轮上下文预览">
      <p role="status">资料 V{{ data.input_revision }} · {{ data.history.length }} 轮历史问答 ·
        {{ data.workspace_context_version ? '便笺 V' + data.workspace_context_version : '未附便笺' }}</p>
      <p class="muted">含系统提示共 {{ data.used_bytes.toLocaleString() }} / {{ data.budget_bytes.toLocaleString() }} 字节。预览仅在工作台内生成，可识别的邮箱、联系电话和凭证会在发送前隐藏。</p>
      <details><summary>题目资料和本轮提问</summary>
        <dl><template v-for="(label, key) in fields" :key="key">
          <template v-if="data.materials[key]"><dt>{{ label }}</dt><dd><MarkdownView :source="data.materials[key]" /></dd></template>
        </template><dt>本轮提问</dt><dd>{{ data.question }}</dd></dl>
      </details>
      <details v-if="data.workspace_context"><summary>附上的便笺 V{{ data.workspace_context_version }}</summary>
        <p class="verbatim">{{ data.workspace_context }}</p>
      </details>
      <details v-if="data.history.length"><summary>纳入的历史问答（{{ data.history.length }} 轮）</summary>
        <dl v-for="(turn, i) in data.history" :key="i"><dt>提问</dt><dd>{{ turn.question }}</dd>
          <dt>回复</dt><dd>{{ turn.answer }}</dd></dl>
      </details>
    </section>
  </div>
</template>

<style scoped>
.context-preview { display: grid; justify-items: start; gap: 4px; }
.context-contents { width: 100%; max-height: 20rem; overflow: auto; }
.context-contents dl { margin: .45rem 0; }
.context-contents dt { font-weight: 600; }
.context-contents dd, .verbatim { margin: .15rem 0 .6rem; white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
