<script setup lang="ts" generic="T">
import { onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { ApiError } from './api'

const props = defineProps<{ title: string; missing: string; load: (signal: AbortSignal) => Promise<T>; revision?: string; expanded?: boolean }>()
const emit = defineEmits<{ expired: [] }>()
const data = shallowRef<T>()
const open = ref(!!props.expanded)
const busy = ref(false)
const error = ref('')
let request: AbortController | undefined

async function read() {
  request?.abort()
  const current = new AbortController()
  request = current
  error.value = ''
  busy.value = true
  try {
    const result = await props.load(current.signal)
    if (!current.signal.aborted) data.value = result
  } catch (cause) {
    if (current.signal.aborted) return
    if (cause instanceof ApiError && cause.status === 401) emit('expired')
    if (cause instanceof ApiError && [401, 404].includes(cause.status)) data.value = undefined
    error.value = cause instanceof ApiError && cause.status === 404 ? props.missing
      : cause instanceof Error ? cause.message : '读取失败，请重试。'
  } finally { if (request === current) busy.value = false }
}
function toggle(event: Event) {
  open.value = (event.currentTarget as HTMLDetailsElement).open
  if (open.value && !busy.value && (data.value === undefined || error.value)) void read()
}
function replace(result: T) {
  request?.abort()
  request = undefined
  data.value = result
  busy.value = false
  error.value = ''
}
onMounted(() => { if (open.value) void read() })
watch(() => props.revision, () => {
  if (open.value) void read()
  else {
    request?.abort()
    request = undefined
    busy.value = false
    data.value = undefined
  }
})
onUnmounted(() => request?.abort())
</script>

<template>
  <details class="deferred-report" :open="open" @toggle="toggle">
    <summary class="text-action">{{ title }}</summary>
    <template v-if="open">
      <p v-if="busy" class="muted" role="status">正在读取…</p>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <slot v-if="data !== undefined" :data="data" :replace="replace" />
      <button v-if="error || data !== undefined" class="text-action" type="button" :disabled="busy" @click="read">{{ error ? '重试' : '刷新' }}</button>
    </template>
  </details>
</template>

<style scoped>
.deferred-report { min-width: 0; margin-top: .35rem; overflow-wrap: anywhere; }
.deferred-report > button { margin-block: .35rem; }
</style>
