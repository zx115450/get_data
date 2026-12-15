<script setup lang="ts">
import { computed } from 'vue'
import type { ApiClient } from './api'
import type { Message } from './contracts'
import DeferredReport from './DeferredReport.vue'
import MarkdownView from './MarkdownView.vue'
import TraceBranch from './TraceBranch.vue'
import { rootsOf, sourceAsk, type TraceReport } from './traceReport'

const props = defineProps<{ api: ApiClient; conversation: string; report: TraceReport }>()
const source = computed(() => sourceAsk(props.report))
const emit = defineEmits<{ expired: [] }>()

async function read(signal: AbortSignal) {
  const origin = source.value
  if (!origin) throw new Error('此任务没有来源问答。')
  const seq = origin.seq
  const messages = `/conversations/${props.conversation}/messages`
  const [rows, trace] = await Promise.all([
    props.api.get<Message[]>(`${messages}?after=${seq - 1}&limit=1`, signal),
    props.api.get<TraceReport>(`${messages}/${seq}/trace`, signal),
  ])
  const reply = rows.find(message => message.seq === seq && message.role === 'assistant')
  if (!reply || trace.trace_id !== origin.traceId) throw new Error('来源问答与当前运行记录不匹配。')
  return { reply, trace }
}
</script>

<template>
  <DeferredReport v-if="source" :key="source.traceId" class="source-ask" :title="`回看来源 Ask 回复 #${source.seq}`" missing="来源问答已不可读取。"
    :load="read" @expired="emit('expired')" v-slot="{ data }">
    <template v-for="(block, index) in data.reply.blocks" :key="index">
      <MarkdownView v-if="block.type === 'text'" class="source-text" :source="block.markdown" />
      <dl v-else><div v-for="option in block.options" :key="option.label"><dt>{{ option.label }}</dt><dd>{{ option.value }}</dd></div></dl>
    </template>
    <p class="muted">来源调用链 ID <code>{{ data.trace.trace_id }}</code></p>
    <TraceBranch :nodes="rootsOf(data.trace.spans)" />
  </DeferredReport>
</template>
