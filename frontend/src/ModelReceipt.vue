<script setup lang="ts">
import { onUnmounted, ref } from 'vue'
import { ApiClient, ApiError } from './api'

const props = defineProps<{ api: ApiClient; path: string }>()
const emit = defineEmits<{ expired: [] }>()
const receipt = ref<{ model: string; config_revision: number; prompt_revision: string | null; knowledge_refs: string[] | null }>()
const error = ref('')
const busy = ref(false)
const request = new AbortController()
onUnmounted(() => request.abort())
async function load(event: Event) {
  if (!(event.target as HTMLDetailsElement).open || busy.value || receipt.value) return
  busy.value = true
  error.value = ''
  try { receipt.value = await props.api.get(props.path, request.signal) }
  catch (cause) {
    if (request.signal.aborted) return
    if (cause instanceof ApiError && cause.status === 401) emit('expired')
    error.value = cause instanceof ApiError && cause.status === 404 ? '这条记录没有可读的模型调用凭据。'
      : cause instanceof Error ? cause.message : '读取失败，请重试。'
  } finally { busy.value = false }
}
function sourceUrl(ref: string) {
  const match = /^([a-z]+)\/([a-z]+)@([a-f0-9]{12})$/.exec(ref)
  return match ? '/api/v1/knowledge/citations/' + match.slice(1).join('/') : undefined
}
</script>

<template>
  <details class="model-receipt" @toggle="load">
    <summary class="text-action">模型与知识来源</summary>
    <p v-if="busy" class="muted" role="status">正在读取调用记录…</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <template v-if="receipt">
      <p>{{ receipt.model }} · 配置 V{{ receipt.config_revision }}</p>
      <p class="muted">提示词版本 {{ receipt.prompt_revision?.slice(0, 12) || '未记录' }}</p>
      <p v-if="receipt.knowledge_refs?.length">发送给模型的指南段落</p>
      <ul v-if="receipt.knowledge_refs?.length"><li v-for="ref in receipt.knowledge_refs" :key="ref">
        <a :href="sourceUrl(ref)" target="_blank" rel="noopener">{{ ref }}</a>
      </li></ul>
      <p v-else class="muted">{{ receipt.knowledge_refs ? '本轮没有附上可核验的指南段落。' : '此轮尚无指南来源记录。' }}</p>
    </template>
  </details>
</template>

<style scoped>
.model-receipt { margin-top: .3rem; }
.model-receipt p, .model-receipt ul { margin: .3rem 0; }
</style>
