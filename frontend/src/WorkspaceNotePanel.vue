<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { noteAddition, type NoteSnapshot, type WorkspaceNote } from './workspaceNote'
import type { ApiClient } from './api'
import MemoryLibrary from './MemoryLibrary.vue'
import KnowledgeLookup from './KnowledgeLookup.vue'

const props = defineProps<{ api: ApiClient; note: WorkspaceNote; revision: number; memoryEpoch: number }>()
const emit = defineEmits<{ expired: [] }>()
const memoriesOpen = ref(false)
const size = computed(() => [...props.note.draft].length)
const editor = ref<HTMLTextAreaElement>()
const sourceRevision = ref<number | ''>('')
const sourceValid = computed(() => typeof sourceRevision.value === 'number' && Number.isInteger(sourceRevision.value)
  && sourceRevision.value >= 1 && sourceRevision.value < props.revision)
const previous = ref<(NoteSnapshot & { revision: number }) | null>(null)
const loadingPrevious = ref(false)
const previousError = ref('')
let pending: AbortController | undefined

function resetPrevious() {
  pending?.abort()
  pending = undefined
  previous.value = null
  previousError.value = ''
  loadingPrevious.value = false
}
watch(sourceRevision, resetPrevious, { flush: 'sync' })
watch([() => props.note, () => props.revision], ([note, revision]) => {
  resetPrevious()
  sourceRevision.value = revision - 1
  void note.read()
}, { immediate: true })
onBeforeUnmount(resetPrevious)

async function readPrevious() {
  const revision = sourceRevision.value
  if (typeof revision !== 'number' || !sourceValid.value || loadingPrevious.value || previous.value) return
  const controller = new AbortController()
  pending = controller
  loadingPrevious.value = true
  previousError.value = ''
  try {
    const result = await props.note.readEarlier(revision, controller.signal)
    if (!controller.signal.aborted) previous.value = { ...result, revision }
  } catch (cause) {
    if (!controller.signal.aborted) previousError.value = cause instanceof Error ? cause.message : '读取旧版便笺失败，请重试。'
  } finally {
    if (pending === controller) {
      loadingPrevious.value = false
      pending = undefined
    }
  }
}

const addition = computed(() => noteAddition(props.note.draft, previous.value?.text ?? ''))
const canAppend = computed(() => !!previous.value?.text && !!props.note.saved && !props.note.busy && !addition.value.duplicate && !addition.value.tooLong)
function appendPrevious() {
  if (!canAppend.value) return
  props.note.draft = addition.value.text
  focusDraft()
}
function focusDraft() {
  void nextTick(() => {
    editor.value?.focus()
    editor.value?.setSelectionRange(props.note.draft.length, props.note.draft.length)
  })
}
</script>

<template>
  <section class="form-section workspace-note">
    <form class="form-section" @submit.prevent="note.save">
      <div><h3>工作区上下文</h3><p class="muted">记录本会话在资料 V{{ revision }} 下的约定，可在 Ask 或 Plan 中选用。</p></div>
      <template v-if="note.saved">
        <label class="field">便笺内容
          <textarea ref="editor" v-model="note.draft" class="native-input" rows="5" :disabled="note.busy" placeholder="例如，待澄清的输入范围或偏好的测试方向" />
        </label>
        <div class="section-heading"><span class="muted">{{ note.saved.version ? '便笺 V' + note.saved.version : '尚未保存便笺' }}</span>
          <span :class="size > 2400 ? 'error' : 'muted'">{{ size }} / 2400 字</span></div>
        <p v-if="!note.draft && note.saved.text" class="muted">保存后将清空这份便笺。</p>
        <section v-if="note.compare" class="context-snapshot"><strong>服务器上的最新版本 · V{{ note.saved.version }}</strong>
          <p>{{ note.saved.text || '（空便笺）' }}</p></section>
      </template>
      <p v-if="note.busy" class="muted" role="status">正在处理便笺…</p>
      <p v-if="note.error" class="error" role="alert">{{ note.error }}</p>
      <p v-if="note.notice && note.draft === note.saved?.text" class="muted" role="status">{{ note.notice }}</p>
      <div class="actions">
        <el-button v-if="note.saved || note.error" :disabled="note.busy" @click="note.read(true)">读取最新版本</el-button>
        <template v-if="note.saved">
          <el-button :disabled="note.busy || !note.draft" @click="note.draft = ''">清空编辑框</el-button>
          <el-button type="primary" native-type="submit" :disabled="note.busy || note.stale || note.conflict || size > 2400 || note.draft === note.saved.text">保存便笺</el-button>
        </template>
      </div>
    </form>
    <details v-if="revision > 1" :key="revision" class="context-snapshot earlier-note">
      <summary>查阅旧版便笺</summary>
      <form class="actions" @submit.prevent="readPrevious">
        <label class="field">旧资料版本
          <input v-model.number="sourceRevision" class="native-input" type="number" min="1" :max="revision - 1" step="1" required />
        </label>
        <el-button native-type="submit" :disabled="!sourceValid || loadingPrevious || !!previous">读取旧版便笺</el-button>
      </form>
      <p v-if="loadingPrevious" class="muted" role="status">正在读取资料 V{{ sourceRevision }} 的便笺…</p>
      <p v-if="previousError" class="error" role="alert">{{ previousError }}</p>
      <div v-if="previous" class="earlier-content">
        <strong>资料 V{{ previous.revision }}<template v-if="previous.version"> · 便笺 V{{ previous.version }}</template></strong>
        <p>{{ previous.text || (previous.version ? '这份便笺已清空。' : '此资料版本尚未保存便笺。') }}</p>
        <template v-if="previous.text">
          <el-button :disabled="!canAppend" @click="appendPrevious">追加到当前编辑框</el-button>
          <p v-if="addition.duplicate" class="muted" role="status">这段内容已在当前编辑框中。</p>
          <p v-else-if="addition.tooLong" class="error">追加后超过 2400 字，请先精简当前便笺。</p>
        </template>
      </div>
    </details>
    <details class="context-snapshot note-memories" @toggle="memoriesOpen = ($event.target as HTMLDetailsElement).open">
      <summary>选用长期记忆</summary>
      <template v-if="memoriesOpen">
        <a class="text-action" href="#/memories">管理我的长期记忆</a>
        <MemoryLibrary :api="api" :note="note" :epoch="memoryEpoch" @expired="emit('expired')" @appended="focusDraft" />
      </template>
    </details>
    <KnowledgeLookup :api="api" :note="note" @expired="emit('expired')" />
  </section>
</template>

<style scoped>
.earlier-note form { margin-block: 12px; align-items: end; }
.earlier-note input { width: 8rem; }
.earlier-content p { margin-block: 6px 12px; }
</style>
