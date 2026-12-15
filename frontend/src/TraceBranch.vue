<script setup lang="ts">
import { duration, spanName, statusName, type TraceNode } from './traceReport'

defineProps<{ nodes: TraceNode[] }>()
const attributes: Record<string, string> = {
  stage: '阶段', attempt: '尝试', error_code: '错误码', config_revision: '模型配置版本',
  input_tokens: '输入 Token', output_tokens: '输出 Token', total_tokens: '总 Token', request_id: '请求 ID',
  source_ask_seq: '来源 Ask 回复序号', source_ask_trace_id: '来源 Ask 调用链 ID',
  kind: '文件种类', backend: '存储后端', size_bytes: '文件字节数', sha256: 'SHA-256',
  plan_revision: '方案版本', input_revision: '题面版本', prompt_revision: '提示词指纹', execution_mode: '运行模式',
}
</script>

<template>
  <ul class="span-list">
    <li v-for="{ span, children } in nodes" :key="span.span_id">
      <div class="span-line">
        <strong>{{ spanName(span.name) }}</strong>
        <span :class="['error', 'failed', 'unknown', 'interrupted'].includes(span.status.toLowerCase()) ? 'error' : 'muted'">{{ statusName(span.status) }}</span>
        <span class="muted">{{ duration(span) }}</span>
      </div>
      <details v-if="Object.keys(span.attributes).length" class="span-attributes">
        <summary>节点详情</summary>
        <dl><div v-for="(value, key) in span.attributes" :key="key">
          <dt>{{ attributes[key] ?? key }}</dt><dd>{{ value ?? '未记录' }}</dd>
        </div></dl>
      </details>
      <TraceBranch v-if="children.length" :nodes="children" />
    </li>
  </ul>
</template>

<style scoped>
.span-list { list-style: none; padding: 0; margin: .4rem 0; }
.span-list .span-list { border-inline-start: 1px solid var(--border); margin-inline-start: .3rem; padding-inline-start: .75rem; }
.span-list > li + li { margin-top: .55rem; }
.span-line { display: flex; flex-wrap: wrap; align-items: baseline; gap: .15rem .65rem; font-size: .86rem; }
.span-attributes { margin-block: .15rem; font-size: .8rem; color: var(--ink-muted); }
.span-attributes dl { margin: .25rem 0; }
.span-attributes dl div { display: flex; flex-wrap: wrap; gap: .1rem .5rem; }
.span-attributes dd { margin: 0; }
</style>
