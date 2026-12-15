<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import type { ApiClient } from './api'
import DeferredReport from './DeferredReport.vue'
import TraceBranch from './TraceBranch.vue'
import SourceAskPanel from './SourceAskPanel.vue'
import { rootsOf, type TraceReport } from './traceReport'

const props = defineProps<{ api: ApiClient; path: string; revision?: string; conversation?: string; live?: boolean }>()
const emit = defineEmits<{ expired: [] }>()
const clock = ref(0)
let timer = 0
const read = (signal: AbortSignal) => props.api.get<TraceReport>(props.path, signal)
const stamp = computed(() => props.live ? `${props.revision ?? ''}:${clock.value}` : props.revision)

function stop() {
  if (!timer) return
  window.clearInterval(timer)
  timer = 0
}
function start() {
  stop()
  if (props.live && (props.revision === 'queued' || props.revision === 'running')) {
    timer = window.setInterval(() => { clock.value += 1 }, 2000)
  }
}
watch(() => [props.live, props.revision] as const, start, { immediate: true })
onUnmounted(stop)
</script>
<template>
  <DeferredReport class="trace-panel" title="查看调用链" missing="这条记录暂无可读取的调用链。" :load="read"
    :expanded="live" :revision="stamp" @expired="emit('expired')" v-slot="{ data }">
    <p class="trace-ids muted">调用链 ID <code>{{ data.trace_id }}</code><template v-if="data.request_id"><br />请求 ID <code>{{ data.request_id }}</code></template></p>
    <SourceAskPanel v-if="conversation" :api="api" :conversation="conversation" :report="data" @expired="emit('expired')" />
    <TraceBranch v-if="data.spans.length" :nodes="rootsOf(data.spans)" />
    <p v-else class="muted">尚无已记录的调用节点。</p>
  </DeferredReport>
</template>
<style scoped>
.trace-ids { margin-block: .4rem; font-size: .8rem; }
</style>
