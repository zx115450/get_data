<script setup lang="ts">
import { computed, nextTick, onUnmounted, reactive, ref, watch } from 'vue'
import { coverageLabels, type Answer, type Choice, type Coverage, type Decision, type DecisionAction, type Question } from './contracts'
import { labelAnswer, suggestClarification } from './clarificationSuggest'
import PlanSummary from './PlanSummary.vue'

const props = defineProps<{ decision: Decision; busy: boolean; goal?: string }>()
const emit = defineEmits<{ submit: [action: DecisionAction]; askHelp: [text: string] }>()

const answers = reactive<Record<string, Answer>>({})
const recommended = reactive<Record<string, Answer>>({})
const open = ref(false)
const index = ref(0)
const optionCursor = ref(0)
const picker = ref<HTMLElement>()
const stepError = ref('')
const editing = ref(false)
const counts = ref<Record<Coverage, number>>({ small: 0, boundary: 0, random: 0, stress: 0 })
const reason = ref('')
const formError = ref('')
const categories = Object.keys(coverageLabels) as Coverage[]
const total = computed(() => categories.reduce((sum, category) => sum + (Number(counts.value[category]) || 0), 0))

const questions = computed(() =>
  props.decision.card.kind === 'questions' ? props.decision.card.questions : [])
const current = computed(() => questions.value[index.value] ?? null)
const progress = computed(() =>
  questions.value.length ? `${index.value + 1} / ${questions.value.length}` : '')

function seedQuestions(list: Question[], goal: string) {
  Object.keys(answers).forEach(key => { delete answers[key] })
  Object.keys(recommended).forEach(key => { delete recommended[key] })
  const suggested = suggestClarification(list, goal)
  for (const question of list) {
    recommended[question.id] = structuredClone(suggested[question.id])
    answers[question.id] = structuredClone(suggested[question.id])
  }
}

function syncCursor(question: Question) {
  if (question.kind !== 'single' && question.kind !== 'multi') {
    optionCursor.value = 0
    return
  }
  const options = question.options
  if (question.kind === 'single') {
    const at = options.findIndex(option => option.value === asSingle(question))
    optionCursor.value = at >= 0 ? at : 0
    return
  }
  const selected = asMulti(question)
  const at = options.findIndex(option => selected.includes(option.value))
  optionCursor.value = at >= 0 ? at : 0
}

async function focusPicker() {
  await nextTick()
  picker.value?.focus({ preventScroll: true })
}

watch(() => [props.decision.id, props.goal] as const, () => {
  editing.value = false
  formError.value = ''
  stepError.value = ''
  reason.value = ''
  counts.value = { small: 0, boundary: 0, random: 0, stress: 0 }
  open.value = false
  index.value = 0
  optionCursor.value = 0
  if (props.decision.card.kind === 'questions') {
    seedQuestions(props.decision.card.questions, props.goal ?? '')
    open.value = true
    syncCursor(props.decision.card.questions[0])
    void focusPicker()
  } else if (props.decision.card.kind === 'approval') {
    for (const item of props.decision.card.summary.plan?.allocations ?? []) {
      counts.value[item.category] = item.count
    }
  }
}, { immediate: true })

watch([open, index], () => {
  const question = current.value
  if (!open.value || !question) return
  syncCursor(question)
  void focusPicker()
})

function asNumber(question: Question): number {
  const value = answers[question.id]
  return typeof value === 'number' ? value : question.kind === 'number' ? question.min_value : 0
}

function asText(question: Question): string {
  const value = answers[question.id]
  return typeof value === 'string' ? value : ''
}

function asSingle(question: Question): string {
  const value = answers[question.id]
  return typeof value === 'string' ? value : ''
}

function asMulti(question: Question): string[] {
  const value = answers[question.id]
  return Array.isArray(value) ? value : []
}

function setNumber(question: Question, raw: string | number | undefined) {
  if (question.kind !== 'number') return
  const parsed = typeof raw === 'number' ? raw : Number(raw)
  answers[question.id] = Number.isFinite(parsed) ? parsed : question.min_value
}

function setText(question: Question, raw: string) {
  answers[question.id] = raw
}

function setSingle(question: Question, value: string) {
  answers[question.id] = value
}

function toggleMulti(question: Question, option: Choice) {
  if (question.kind !== 'multi') return
  const selected = new Set(asMulti(question))
  if (selected.has(option.value)) selected.delete(option.value)
  else {
    if (selected.size >= question.max_choices) return
    selected.add(option.value)
  }
  answers[question.id] = [...selected]
}

function applyRecommended() {
  const question = current.value
  if (!question || props.busy) return
  answers[question.id] = structuredClone(recommended[question.id])
  stepError.value = ''
  if (question.kind === 'number' || question.kind === 'single') goNext()
}

function isRecommended(question: Question, value: string): boolean {
  const pick = recommended[question.id]
  if (question.kind === 'multi') return Array.isArray(pick) && pick.includes(value)
  return pick === value
}

function validateOne(question: Question): string | null {
  const value = answers[question.id]
  if (question.kind === 'number') {
    if (typeof value !== 'number' || !Number.isInteger(value)) return '请输入整数'
    if (value < question.min_value || value > question.max_value) {
      return `范围 ${question.min_value}–${question.max_value}`
    }
    return null
  }
  if (question.kind === 'text') {
    if (typeof value !== 'string' || !value.trim()) return '请填写内容（可填「无」）'
    if ([...value].length > question.max_length) return `最多 ${question.max_length} 字`
    return null
  }
  if (question.kind === 'single') {
    if (!question.options.some(option => option.value === value)) return '请选择一项'
    return null
  }
  if (!Array.isArray(value) || value.length < question.min_choices || value.length > question.max_choices ||
      !value.every(item => question.options.some(option => option.value === item))) {
    return `请选择 ${question.min_choices}–${question.max_choices} 项`
  }
  return null
}

function goPrev() {
  if (index.value <= 0) return
  stepError.value = ''
  index.value -= 1
}

function goNext() {
  const question = current.value
  if (!question) return
  const message = validateOne(question)
  if (message) {
    stepError.value = message
    return
  }
  stepError.value = ''
  if (index.value >= questions.value.length - 1) {
    emit('submit', { action: 'answer', answers: { ...answers } })
    open.value = false
    return
  }
  index.value += 1
}

function nudge(delta: number) {
  const question = current.value
  if (!question || props.busy) return
  if (question.kind === 'number') {
    const next = asNumber(question) + delta
    setNumber(question, Math.min(question.max_value, Math.max(question.min_value, next)))
    stepError.value = ''
    return
  }
  if (question.kind === 'text') return
  const count = question.options.length
  if (!count) return
  const next = Math.min(count - 1, Math.max(0, optionCursor.value + delta))
  if (next === optionCursor.value) return
  optionCursor.value = next
  if (question.kind === 'single') {
    setSingle(question, question.options[optionCursor.value].value)
    stepError.value = ''
  }
}

function inChatComposer(target: EventTarget | null) {
  return target instanceof HTMLElement && !!target.closest('.chat-composer')
}

function inPickerField(target: EventTarget | null) {
  return target instanceof HTMLElement && !!target.closest('.chat-picker input, .chat-picker textarea')
}

function composerHasDraft(target: EventTarget | null) {
  if (!(target instanceof HTMLElement)) return false
  const root = target.closest('.chat-composer')
  if (!root) return false
  const area = root.querySelector('textarea')
  return !!area && !!area.value.trim()
}

function approve() {
  if (props.busy || props.decision.card.kind !== 'approval' || editing.value) return
  emit('submit', { action: 'approve' })
}

function onWindowKeydown(event: KeyboardEvent) {
  if (props.busy) return
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    // Buttons activate via click; handling Enter here would double-fire.
    if (event.target instanceof HTMLElement
        && event.target.closest('button, a, [role="button"], .el-button')) return
    // Non-empty Ask draft: let the composer send.
    if (inChatComposer(event.target) && composerHasDraft(event.target)) return
    if (props.decision.card.kind === 'approval') {
      if (editing.value) return
      event.preventDefault()
      event.stopPropagation()
      approve()
      return
    }
    if (!open.value || !current.value) return
    event.preventDefault()
    event.stopPropagation()
    goNext()
    return
  }
  if (props.decision.card.kind !== 'questions' || !open.value || !current.value) return
  if (inChatComposer(event.target)) return
  // Keep native caret / spin for number & text inputs inside the picker.
  if (inPickerField(event.target)) return
  if (event.key === 'ArrowUp') {
    event.preventDefault()
    event.stopPropagation()
    nudge(-1)
    return
  }
  if (event.key === 'ArrowDown') {
    event.preventDefault()
    event.stopPropagation()
    nudge(1)
    return
  }
  if (event.key === ' ' && current.value.kind === 'multi') {
    event.preventDefault()
    const option = current.value.options[optionCursor.value]
    if (option) toggleMulti(current.value, option)
    return
  }
  if (/^[1-9]$/.test(event.key) && (current.value.kind === 'single' || current.value.kind === 'multi')) {
    const at = Number(event.key) - 1
    const option = current.value.options[at]
    if (!option) return
    event.preventDefault()
    optionCursor.value = at
    if (current.value.kind === 'single') {
      setSingle(current.value, option.value)
      stepError.value = ''
    } else {
      toggleMulti(current.value, option)
    }
  }
}

function pickOption(optionIndex: number) {
  const question = current.value
  if (!question || props.busy || (question.kind !== 'single' && question.kind !== 'multi')) return
  const option = question.options[optionIndex]
  if (!option) return
  optionCursor.value = optionIndex
  if (question.kind === 'single') {
    setSingle(question, option.value)
    stepError.value = ''
    return
  }
  toggleMulti(question, option)
}

window.addEventListener('keydown', onWindowKeydown, true)
onUnmounted(() => window.removeEventListener('keydown', onWindowKeydown, true))

function askInChat() {
  const question = current.value
  if (!question) return
  emit('askHelp', [
    `关于「${question.label}」请帮我确认合适取值。`,
    question.context ? `背景：${question.context}` : '',
    `当前推荐：${labelAnswer(question, recommended[question.id])}；我暂填：${labelAnswer(question, answers[question.id])}。`,
    '请给出推荐选项或数值，并简短说明理由。',
  ].filter(Boolean).join('\n'))
}

function revise() {
  const entries = categories.map(category => ({ category, count: Number(counts.value[category]) }))
  if (!reason.value.trim() || entries.some(({ count }) => !Number.isInteger(count) || count < 0) ||
      total.value < 1 || total.value > 200) {
    formError.value = '请填写修改原因和整数分配，文件总数须为 1–200。'
    return
  }
  formError.value = ''
  emit('submit', { action: 'revise_plan', reason: reason.value,
    allocation: { total_files: total.value, allocations: entries.filter(item => item.count > 0) } })
}
</script>

<template>
  <section class="decision flow-card flow-card-now" aria-labelledby="decision-heading">
    <header class="decision-heading">
      <span class="status-chip info">{{ decision.card.kind === 'questions' ? '待补充' : '待确认' }}</span>
      <h3 id="decision-heading">{{ decision.card.title }}</h3>
      <p class="muted">资料 V{{ decision.input_revision }}<template v-if="decision.plan_revision"> · 方案 V{{ decision.plan_revision }}</template></p>
    </header>

    <div v-if="decision.card.kind === 'questions'" class="form-section questions-flow">
      <div
        v-if="open && current"
        ref="picker"
        class="chat-picker"
        role="dialog"
        aria-modal="false"
        tabindex="0"
        :aria-label="current.label"
      >
        <header class="picker-head">
          <div>
            <p class="step">第 {{ progress }} 题</p>
            <h4>{{ current.label }}</h4>
          </div>
          <button type="button" class="close" :disabled="busy" aria-label="稍后继续" @click="open = false">×</button>
        </header>
        <p class="context">{{ current.context }}</p>
        <div class="recommend">
          <span>推荐 <strong>{{ labelAnswer(current, recommended[current.id]) }}</strong></span>
          <button type="button" class="recommend-apply" :disabled="busy" @click.stop="applyRecommended">
            使用推荐并继续
          </button>
        </div>

        <div v-if="current.kind === 'number'" class="field">
          <input
            type="number"
            class="native-input question-number"
            :value="asNumber(current)"
            :min="current.min_value"
            :max="current.max_value"
            step="1"
            :disabled="busy"
            :aria-label="current.label"
            @input="setNumber(current, ($event.target as HTMLInputElement).value)"
          >
        </div>
        <div v-else-if="current.kind === 'text'" class="field">
          <el-input
            type="textarea"
            :rows="3"
            :model-value="asText(current)"
            :maxlength="current.max_length"
            :disabled="busy"
            placeholder="可填写「无」"
            @update:model-value="setText(current, $event)"
          />
        </div>
        <ol v-else class="choices" :aria-label="current.label">
          <li v-for="(option, optionIndex) in current.options" :key="option.value">
            <button
              type="button"
              class="choice"
              :class="{
                active: current.kind === 'single'
                  ? asSingle(current) === option.value
                  : asMulti(current).includes(option.value),
                recommend: isRecommended(current, option.value),
                focused: optionIndex === optionCursor,
              }"
              :disabled="busy"
              @click="pickOption(optionIndex)"
            >
              <span class="num">{{ optionIndex + 1 }}</span>
              <span class="choice-body">
                <strong>{{ option.label }}</strong>
                <small v-if="isRecommended(current, option.value)">推荐</small>
              </span>
            </button>
          </li>
        </ol>

        <p v-if="stepError" class="error" role="alert">{{ stepError }}</p>

        <footer class="picker-foot">
          <el-button text :disabled="busy" @click="askInChat">对话里问这项</el-button>
          <div class="nav">
            <span class="keys muted">
              ↑↓ 调整 · Enter 确认本题
              <template v-if="current.kind === 'single' || current.kind === 'multi'"> · 数字键选选项</template>
              <template v-if="current.kind === 'multi'"> · Space 勾选</template>
            </span>
            <el-button :disabled="busy || index === 0" @click="goPrev">上一题</el-button>
            <el-button type="primary" :loading="busy" @click="goNext">
              {{ index >= questions.length - 1 ? '确认提交' : '下一题' }}
            </el-button>
          </div>
        </footer>
      </div>

      <div v-else class="paused">
        <p class="muted">待补充 {{ questions.length }} 项 · 已到第 {{ Math.min(index + 1, questions.length) }} 题</p>
        <el-button type="primary" :disabled="busy" @click="open = true; stepError = ''">继续本题</el-button>
      </div>
    </div>

    <div v-else class="form-section">
      <ul class="decision-summary"><li v-for="(detail, index) in decision.card.summary.details" :key="index">{{ detail }}</li></ul>
      <p class="notice decision-notice">{{ decision.card.next_action }}</p>
      <PlanSummary v-if="decision.card.summary.plan" :plan="decision.card.summary.plan" />
      <form v-if="editing" class="form-section" @submit.prevent="revise">
        <div class="fields-two">
          <label v-for="category in categories" :key="category" class="field">{{ coverageLabels[category] }}
            <input v-model.number="counts[category]" type="number" class="native-input" min="0" max="200" step="1" :disabled="busy" />
          </label>
        </div>
        <p class="muted">合计 {{ total }} 组。{{ decision.card.summary.plan?.range_evidence ? '请保留原总数及必需覆盖类型。' : '分配为 0 的类型将移除。' }}</p>
        <label class="field">修改原因<el-input v-model="reason" maxlength="1000" aria-label="修改原因" /></label>
        <div class="actions form-actions">
          <el-button :disabled="busy" @click="editing = false; formError = ''">返回</el-button>
          <el-button native-type="submit" type="primary" :loading="busy">保存并重新确认</el-button>
        </div>
      </form>
      <div v-else class="actions form-actions">
        <el-popconfirm title="拒绝将结束本次任务，继续吗？" @confirm="emit('submit', { action: 'reject', reason: '用户拒绝继续该阶段' })">
          <template #reference><el-button text :disabled="busy">拒绝并结束</el-button></template>
        </el-popconfirm>
        <el-button v-if="decision.stage === 'S2'" :disabled="busy" @click="editing = true">修改分配</el-button>
        <el-button type="primary" :loading="busy" @click="approve">{{ decision.card.next_stage ? '批准继续' : '接受方案' }}</el-button>
        <span class="keys muted">Enter 批准</span>
      </div>
    </div>
    <p v-if="formError" class="error" role="alert">{{ formError }}</p>
  </section>
</template>

<style scoped>
.questions-flow {
  display: grid;
  gap: 0.75rem;
}

.paused {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  flex-wrap: wrap;
  border: 1px dashed #c5d7ff;
  border-radius: 12px;
  background: #f8fbff;
  padding: 0.75rem 0.9rem;
}

.chat-picker {
  width: min(100%, 100%);
  justify-self: stretch;
  border: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
  padding: 0.75rem 0.2rem 0.55rem;
  display: grid;
  gap: 0.55rem;
  animation: picker-in .22s ease-out both;
}
@keyframes picker-in {
  from { opacity: 0; transform: translateY(6px) scale(0.98); }
  to { opacity: 1; transform: none; }
}
@media (prefers-reduced-motion: reduce) {
  .chat-picker { animation: none; }
}

.picker-head {
  display: flex;
  justify-content: space-between;
  gap: 0.75rem;
  align-items: start;
}

.step {
  margin: 0;
  color: #6a7c90;
  font-size: 0.78rem;
}

.chat-picker h4 {
  margin: 0.2rem 0 0;
  color: #17324d;
  font-size: 0.98rem;
}

.close {
  border: 0;
  background: transparent;
  font-size: 1.35rem;
  line-height: 1;
  color: #6a7c90;
  cursor: pointer;
  padding: 0 0.2rem;
}

.context {
  margin: 0;
  color: #5b6b7c;
  font-size: 0.86rem;
  line-height: 1.5;
}

.recommend {
  margin: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.55rem 0.75rem;
  color: #5b6b7c;
  font-size: 0.86rem;
  line-height: 1.5;
}

.recommend strong {
  color: #1f4f9a;
  font-variant-numeric: tabular-nums;
}

.recommend-apply {
  border: 1px solid color-mix(in srgb, var(--accent, #2f6fed) 35%, transparent);
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent-soft, #eef4ff) 90%, #fff);
  color: #1f4f9a;
  cursor: pointer;
  font-size: 0.8rem;
  padding: 0.22rem 0.7rem;
}

.recommend-apply:hover:not(:disabled) {
  border-color: #2f6fed;
}

.recommend-apply:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.linkish {
  margin-left: 0.55rem;
  border: 0;
  background: transparent;
  color: #2f6fed;
  cursor: pointer;
  font-size: 0.82rem;
}

.choices {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}

.choice {
  width: auto;
  max-width: 100%;
  display: inline-grid;
  grid-template-columns: auto 1fr;
  gap: 0.55rem;
  align-items: center;
  border: 1px solid transparent;
  border-radius: 999px;
  padding: 0.4rem 0.75rem 0.4rem 0.45rem;
  cursor: pointer;
  background: color-mix(in srgb, var(--subtle, #f4f7fb) 80%, #fff);
  text-align: left;
  transition: border-color .12s ease, background .12s ease, color .12s ease;
}

.choice:hover:not(:disabled) {
  border-color: #c5d7ff;
  background: #f4f8ff;
}

.choice.active {
  border-color: color-mix(in srgb, var(--accent, #2f6fed) 55%, transparent);
  background: color-mix(in srgb, var(--accent-soft, #eef4ff) 88%, #fff);
}

.choice.focused {
  outline: 2px solid #7aa2ff;
  outline-offset: 1px;
}

.choice.recommend:not(.active) {
  border-color: #c5d7ff;
}

.num {
  width: 1.55rem;
  height: 1.55rem;
  border-radius: 999px;
  background: #dfe9ff;
  color: #2f5fbf;
  display: grid;
  place-items: center;
  font-size: 0.82rem;
  font-weight: 700;
  flex: none;
}

.choice.active .num {
  background: #2f6fed;
  color: #fff;
}

.choice-body strong {
  color: #243447;
  font-size: 0.9rem;
}

.choice-body small {
  margin-left: 0.4rem;
  color: #2f6fed;
  font-size: 0.72rem;
}

.chat-picker:focus {
  outline: none;
}

.keys {
  font-size: 0.75rem;
  margin-right: 0.35rem;
  align-self: center;
}

.picker-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 0.5rem;
  flex-wrap: wrap;
  padding-top: 0.15rem;
}

.nav {
  display: flex;
  gap: 0.45rem;
  align-items: center;
  flex-wrap: wrap;
}
</style>
