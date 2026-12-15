<script setup lang="ts">
import { computed, ref } from 'vue'
import type { ApiClient } from './api'
import ModelReceipt from './ModelReceipt.vue'
import TracePanel from './TracePanel.vue'
import ArtifactPanel from './ArtifactPanel.vue'
import GenerationPanel from './GenerationPanel.vue'
import PackHistoryPanel from './PackHistoryPanel.vue'
import { coverageLabels, isActive, runErrorMessage, stateLabels, type Run, type Workflow } from './contracts'
import PlanSummary from './PlanSummary.vue'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  api: ApiClient; conversation: string; runs: Run[]; workflow: Workflow | null; busy: boolean; connection: string
  embedded?: boolean; generationEpoch?: number
}>()
const selectedRun = defineModel<string>({ required: true })
const archiveEpoch = ref(0)
const emit = defineEmits<{ control: [command: 'pause' | 'resume' | 'cancel']; expired: [] }>()

const latest = computed(() => props.workflow?.plans.at(-1))
const prior = computed(() => props.workflow?.plans.at(-2))
const steps = computed(() => props.workflow?.steps.filter(step => step.status !== 'NOT_IN_SCOPE') ?? [])
const currentStage = computed(() => {
  const flow = props.workflow
  if (!flow || !isActive(flow.run.status)) return null
  const approval = flow.steps.find(step => step.stage === 'S3')
  return flow.run.stage === 'S2' && ['WAITING_USER', 'PAUSED'].includes(approval?.status ?? '') ? 'S3' : flow.run.stage
})
const modeLabels = { preview: '流程演练', planning: '方案规划', record_only: '历史记录' }
const completed = new Set(['APPROVED', 'PREVIEW_DONE', 'COMPLETED'])
const dialogueSteps = computed(() => steps.value.filter(step => step.status !== 'NOT_STARTED'))

function attemptTimes(stage?: string, ended = false) {
  return (props.workflow?.attempts ?? [])
    .filter(item => !stage || item.stage === stage)
    .map(item => Date.parse(ended ? (item.ended_at || item.created_at) : item.created_at))
    .filter(time => Number.isFinite(time))
    .map(time => Math.min(2_147_483_640, Math.max(1, Math.floor(time / 1000))))
}
function stepOrder(stage: string) {
  const times = attemptTimes(stage)
  return times.length ? Math.min(...times) : 1
}
const openedAt = computed(() => {
  const times = attemptTimes()
  return times.length ? Math.min(...times) : 1
})
const planAt = computed(() => {
  const ended = attemptTimes('S2', true)
  const started = attemptTimes('S2')
  if (ended.length) return Math.max(...ended)
  if (started.length) return Math.max(...started)
  return Math.min(2_147_483_640, openedAt.value + 1)
})

function statusTone(status: Run['status']): string {
  if (status === 'FAILED' || status === 'INTERRUPTED') return 'alert'
  if (status === 'CANCELLED' || status === 'PAUSED') return 'neutral'
  return 'info'
}
</script>

<template>
  <aside class="run-panel" :class="{ surface: !embedded, embedded }" aria-labelledby="run-panel-title">
    <header class="panel-heading run-heading">
      <div class="heading-with-icon"><UiIcon name="list" /><h2>运行进度</h2></div>
      <span v-if="connection" class="connection" role="status">{{ connection }}</span>
    </header>
    <div v-if="!runs.length" class="rail-empty">
      <div class="empty-icon"><UiIcon name="list" :size="21" /></div>
      <strong>暂无运行记录</strong>
      <p class="muted">创建任务后，可在这里查看进度和方案。</p>
    </div>
    <div v-else class="run-body">
      <div v-if="!workflow" class="rail-empty flow-card flow-card-now" role="status">正在读取运行记录…</div>
      <template v-else>
        <section class="flow-card run-summary" :style="{ order: openedAt }">
          <div class="heading-with-icon flow-card-title"><UiIcon name="list" /><h2 id="run-panel-title">当前进度</h2></div>
          <label v-if="runs.length > 1" class="field compact-field">运行记录
            <select v-model="selectedRun" class="native-input" :disabled="busy">
              <option v-for="run in runs" :key="run.id" :value="run.id">{{ stateLabels[run.status] }} · {{ run.goal.slice(0, 32) }}</option>
            </select>
          </label>
          <div class="run-status-row">
            <span class="status-chip" :class="statusTone(workflow.run.status)">{{ stateLabels[workflow.run.status] }}</span>
            <span class="version-label">资料 V{{ workflow.run.input_revision }}</span>
          </div>
          <p class="run-goal">{{ workflow.run.goal }}</p>
          <p class="muted">{{ modeLabels[workflow.run.execution_mode] }}</p>
          <ModelReceipt v-if="workflow.planning_usage && ['SENDING','RETURNED','UNKNOWN'].includes(workflow.planning_usage.status)"
            :key="workflow.run.id" :api="api" :path="`/runs/${workflow.run.id}/provenance`" @expired="emit('expired')" />
          <TracePanel :key="`trace-${workflow.run.id}`" :api="api" :path="`/runs/${workflow.run.id}/trace`"
            :conversation="conversation"
            :revision="`${workflow.run.stage}:${workflow.run.status}:${archiveEpoch}`" @expired="emit('expired')" />
          <p v-if="workflow.run.error_code" class="error" role="alert">{{ runErrorMessage(workflow.run.error_code) }}</p>
          <ul v-if="workflow.planning_usage?.feedback?.length" class="feedback-list" aria-label="校验详情">
            <li v-for="(item, index) in workflow.planning_usage.feedback" :key="index">{{ item }}</li>
          </ul>
          <div v-if="isActive(workflow.run.status)" class="actions run-actions">
            <el-button v-if="['QUEUED', 'RUNNING', 'WAITING_USER'].includes(workflow.run.status) && workflow.run.execution_mode !== 'record_only' && !(workflow.run.status === 'RUNNING' && workflow.planning_usage)"
              size="small" :disabled="busy" @click="emit('control', 'pause')">暂停</el-button>
            <el-button v-if="['INTERRUPTED', 'PAUSED'].includes(workflow.run.status)"
              size="small" :disabled="busy" @click="emit('control', 'resume')">继续</el-button>
            <el-popconfirm v-if="workflow.run.status !== 'CANCELLING'" title="确认取消本次任务？" @confirm="emit('control', 'cancel')">
              <template #reference><el-button size="small" :disabled="busy">取消任务</el-button></template>
            </el-popconfirm>
          </div>
        </section>

        <section v-for="(step, index) in dialogueSteps" :key="step.stage" class="flow-card step-card"
          :style="{ order: stepOrder(step.stage) }"
          :aria-current="step.stage === currentStage ? 'step' : undefined"
          :class="{ active: step.stage === currentStage, done: completed.has(step.status), held: ['PAUSED', 'INTERRUPTED', 'WAITING_USER'].includes(step.status) }">
          <div class="step-line">
            <span class="step-index" aria-hidden="true"><UiIcon v-if="completed.has(step.status)" name="check" :size="13" /><template v-else>{{ index + 1 }}</template></span>
            <div class="step-content">
              <strong>{{ step.title }}</strong>
              <p class="muted">{{ stateLabels[step.status] ?? step.status }}</p>
              <p v-if="['PAUSED', 'INTERRUPTED', 'WAITING_USER'].includes(step.status)" class="muted">这一步已停下，之后可以接着进行。</p>
            </div>
          </div>
          <details v-if="step.output" class="step-detail">
            <summary>查看详情</summary>
            <p v-for="(detail, detailIndex) in step.output.details" :key="detailIndex">{{ detail }}</p>
          </details>
        </section>

        <section v-if="latest" class="flow-card plan-version" :style="{ order: planAt }" aria-label="数据方案">
          <div class="section-heading"><h3>数据方案</h3><span class="version-label">V{{ latest.number }}</span></div>
          <PlanSummary :plan="latest.plan" />
          <details v-if="latest.range_json_text"><summary>查看 range.json</summary><pre class="range-preview">{{ latest.range_json_text }}</pre></details>
          <details v-if="prior"><summary>与 V{{ prior.number }} 对照</summary>
            <p>{{ latest.reason }}</p>
            <p v-for="(label, category) in coverageLabels" :key="category">{{ label }}：
              {{ prior.plan.allocations.find(item => item.category === category)?.count ?? 0 }} →
              {{ latest.plan.allocations.find(item => item.category === category)?.count ?? 0 }} 组</p>
          </details>
          <template v-if="workflow.run.status === 'PLAN_READY'">
            <a class="download-link" :href="`/api/v1/runs/${workflow.run.id}/range.json`" download="range.json">
              <UiIcon name="download" :size="16" />下载 range.json
            </a>
            <a class="download-link" :href="`/api/v1/runs/${workflow.run.id}/generation-kit.zip`" download="generation-kit.zip" aria-describedby="generation-kit-help">
              <UiIcon name="download" :size="16" />下载本地生成工具包
            </a>
            <PackHistoryPanel
              :key="`packs-${workflow.run.id}`"
              :api="api"
              :run-id="workflow.run.id"
              :revision="`${archiveEpoch}:${generationEpoch ?? 0}`"
              @expired="emit('expired')"
            />
            <p id="generation-kit-help" class="muted">也可下载工具包到本机离线生成。服务端会按资料语言运行对话里写出的生成器和校验器。</p>
            <ArtifactPanel :key="`${workflow.run.id}:${latest.number}`" :api="api" :run-id="workflow.run.id"
              :version="latest.number" @expired="emit('expired')" @archived="archiveEpoch++" />
          </template>
        </section>
        <GenerationPanel v-if="workflow.run.status === 'PLAN_READY' && latest" :key="`gen-${workflow.run.id}:${latest.number}:${generationEpoch ?? 0}`"
          :api="api" :run-id="workflow.run.id" :version="latest.number" :after="planAt"
          @expired="emit('expired')" @generated="archiveEpoch++" />

        <details v-if="workflow.decisions.length || workflow.attempts.length || workflow.planning_usage" class="flow-card run-history" :style="{ order: planAt + 8 }">
          <summary>处理记录</summary>
          <ul v-if="workflow.decisions.length">
            <li v-for="item in workflow.decisions" :key="item.id">{{ item.card.title }} · {{ stateLabels[item.status] ?? item.status }}</li>
          </ul>
          <ul v-if="workflow.attempts.length">
            <li v-for="attempt in workflow.attempts" :key="attempt.number">尝试 {{ attempt.number }} · {{ attempt.stage }} · {{ stateLabels[attempt.status] ?? attempt.status }}</li>
          </ul>
          <p v-if="workflow.planning_usage?.status === 'RETURNED'">服务用量：输入 {{ workflow.planning_usage.input_tokens ?? '未知' }} / 输出 {{ workflow.planning_usage.output_tokens ?? '未知' }} tokens</p>
        </details>
      </template>
    </div>
  </aside>
</template>
