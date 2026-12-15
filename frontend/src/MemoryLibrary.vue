<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { ApiClient, ApiError } from './api'
import { noteAddition, type WorkspaceNote } from './workspaceNote'

const labels = { preference: '用户偏好', behavior: '历史行为', knowledge: '业务知识' }
type Category = keyof typeof labels
type Memory = { id: string; category: Category; text: string; version: number; created_at: string; updated_at: string }
type Page = { items: Memory[]; next_before: string | null }
type Editor = Pick<Memory, 'category' | 'text' | 'version'> & { id: string | null }
const props = defineProps<{ api: ApiClient; note?: WorkspaceNote; epoch?: number }>()
const emit = defineEmits<{ expired: []; changed: []; appended: [] }>()
const filter = ref<Category | ''>('')
const rows = ref<Memory[]>([])
const cursor = ref<string | null>(null)
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const notice = ref('')
const editor = ref<Editor | null>(null)
const newer = ref<Memory | null>(null)
const conflict = ref(false)
const removed = ref(false)
const forgetting = ref<Memory | null>(null)
const length = computed(() => [...(editor.value?.text ?? '')].length)
const lifetime = new AbortController()
let pageRead: AbortController | undefined
const base = '/me/memories'
const itemPath = (item: { id: string }) => base + '/' + encodeURIComponent(item.id)

function report(cause: unknown) {
  if (lifetime.signal.aborted) return
  if (cause instanceof ApiError && cause.status === 401) emit('expired')
  else error.value = cause instanceof Error ? cause.message : '无法完成记忆操作，请重试。'
}

async function list(more = false) {
  if (more && (!cursor.value || loading.value)) return
  pageRead?.abort()
  const controller = new AbortController()
  pageRead = controller
  const query = new URLSearchParams({ limit: '20' })
  if (filter.value) query.set('category', filter.value)
  if (more && cursor.value) query.set('before', cursor.value)
  loading.value = true
  error.value = ''
  try {
    const page = await props.api.get<Page>(base + '?' + query, controller.signal)
    if (controller.signal.aborted) return
    const ids = new Set(more ? rows.value.map(row => row.id) : [])
    rows.value = (more ? rows.value : []).concat(page.items.filter(item => !ids.has(item.id)))
    cursor.value = page.next_before
  } catch (cause) { if (!controller.signal.aborted) report(cause) }
  finally { if (pageRead === controller) loading.value = false }
}

watch([filter, () => props.epoch], () => {
  rows.value = []
  cursor.value = null
  forgetting.value = null
  void list()
}, { immediate: true })
onUnmounted(() => { pageRead?.abort(); lifetime.abort() })

function edit(item?: Memory) {
  error.value = notice.value = ''
  newer.value = forgetting.value = null
  conflict.value = removed.value = false
  editor.value = item ? { id: item.id, version: item.version, category: item.category, text: item.text }
    : { id: null, version: 0, category: filter.value || 'preference', text: '' }
}

async function readConflict() {
  const form = editor.value
  if (!form?.id || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const latest = await props.api.get<Memory>(itemPath({ id: form.id }), lifetime.signal)
    if (lifetime.signal.aborted || editor.value !== form) return
    newer.value = latest
    form.version = latest.version
    conflict.value = false
  } catch (cause) {
    if (cause instanceof ApiError && cause.status === 404) removed.value = true
    else report(cause)
  } finally { busy.value = false }
}

async function save() {
  const form = editor.value
  if (!form || busy.value || conflict.value || removed.value || !form.text.trim() || length.value > 2400) return
  busy.value = true
  error.value = notice.value = ''
  try {
    const body = { category: form.category, text: form.text }
    if (form.id) await props.api.post(itemPath({ id: form.id }), { ...body, expected_version: form.version }, lifetime.signal)
    else await props.api.post(base, body, lifetime.signal)
    if (lifetime.signal.aborted) return
    editor.value = null
    notice.value = `已保存至「${labels[form.category]}」。`
    emit('changed')
    await list()
  } catch (cause) {
    if (cause instanceof ApiError && cause.code === 'VERSION_CONFLICT') {
      conflict.value = true
      error.value = '此条记忆已更新。你的编辑已保留，请读取最新版本后核对。'
    } else if (cause instanceof ApiError && cause.status === 404 && form.id) removed.value = true
    else report(cause)
  } finally { busy.value = false }
}

function dismissEditor() {
  editor.value = null
  newer.value = null
  error.value = notice.value = ''
  if (removed.value) void list()
}

async function forget() {
  const item = forgetting.value
  if (!item || busy.value) return
  busy.value = true
  error.value = notice.value = ''
  try {
    await props.api.post(itemPath(item) + '/forget', { expected_version: item.version }, lifetime.signal)
    if (lifetime.signal.aborted) return
    forgetting.value = null
    rows.value = rows.value.filter(row => row.id !== item.id)
    notice.value = '已遗忘这条记忆。'
    emit('changed')
    await list()
  } catch (cause) {
    if (cause instanceof ApiError && (cause.status === 404 || cause.code === 'VERSION_CONFLICT')) {
      forgetting.value = null
      notice.value = cause.status === 404 ? '这条记忆已不可用。' : '条目已更新，请核对新内容后再次确认遗忘。'
      await list()
    } else report(cause)
  } finally { busy.value = false }
}

async function append(item: Memory) {
  const dest = props.note
  if (!dest?.saved || dest.busy || dest.stale || busy.value) return
  busy.value = true
  error.value = notice.value = ''
  try {
    const latest = await props.api.get<Memory>(itemPath(item), lifetime.signal)
    if (lifetime.signal.aborted || dest !== props.note) return
    if (item.version !== latest.version) {
      notice.value = '这条记忆已更新，请核对新内容后再追加。'
      await list()
      return
    }
    if (!dest.saved || dest.busy || dest.stale) return
    const addition = noteAddition(dest.draft, latest.text)
    if (addition.duplicate) notice.value = '这条记忆已在当前便笺草稿中。'
    else if (addition.tooLong) error.value = '追加后超过 2400 字，请先精简便笺草稿。'
    else {
      dest.draft = addition.text
      notice.value = '已追加到便笺草稿，可继续编辑后保存。'
      emit('appended')
    }
  } catch (cause) {
    if (cause instanceof ApiError && cause.status === 404) {
      notice.value = '这条记忆已不可用，请重新选择。'
      await list()
    } else report(cause)
  } finally { busy.value = false }
}
</script>

<template>
  <div class="memory-library form-section">
    <div class="section-heading memory-toolbar">
      <label class="field">按类别筛选<select v-model="filter" class="native-input" :disabled="busy">
        <option value="">全部类别</option><option v-for="(label, key) in labels" :key="key" :value="key">{{ label }}</option>
      </select></label>
      <div class="actions">
        <el-button :disabled="busy || loading" @click="forgetting = null; list()">刷新列表</el-button>
        <el-button v-if="!note && !editor" type="primary" :disabled="busy" @click="edit()">新建记忆</el-button>
      </div>
    </div>
    <form v-if="editor && !note" class="form-section memory-editor" @submit.prevent="save">
      <h2>{{ editor.id ? '编辑记忆' : '新建记忆' }}</h2>
      <label class="field">记忆类别<select v-model="editor.category" class="native-input" :disabled="busy || removed">
        <option v-for="(label, key) in labels" :key="key" :value="key">{{ label }}</option>
      </select></label>
      <label class="field">记忆内容<textarea v-model="editor.text" class="native-input" rows="4" :readonly="removed" :disabled="busy" /></label>
      <p :class="length > 2400 ? 'error' : 'muted'">{{ length }} / 2400 字</p>
      <p v-if="removed" class="error" role="alert">原条目已不存在或无法访问，可复制这里的编辑内容。</p>
      <section v-if="newer" class="context-snapshot"><strong>最新版本 V{{ newer.version }} · {{ labels[newer.category] }}</strong><p>{{ newer.text }}</p></section>
      <div class="actions form-actions">
        <el-button :disabled="busy" @click="dismissEditor">关闭编辑</el-button>
        <el-button v-if="conflict && !removed" :disabled="busy" @click="readConflict">读取最新记忆</el-button>
        <el-button type="primary" native-type="submit" :disabled="busy || conflict || removed || !editor.text.trim() || length > 2400">保存记忆</el-button>
      </div>
    </form>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="notice" class="muted" role="status">{{ notice }}</p>
    <p v-if="loading" class="muted" role="status">正在读取记忆…</p>
    <p v-else-if="!rows.length && !error" class="muted">{{ filter ? '此类别暂无记忆。' : '尚无长期记忆。' }}</p>
    <ul v-if="rows.length" class="memory-list">
      <li v-for="item in rows" :key="item.id" class="memory-item">
        <div class="muted">{{ labels[item.category] }} · V{{ item.version }}</div>
        <p>{{ item.text }}</p>
        <button v-if="note" class="text-action" type="button" :disabled="busy || !note.saved || note.stale || note.busy" @click="append(item)">追加到便笺草稿</button>
        <div v-else-if="forgetting?.id === item.id" class="form-section forget-memory">
          <p>遗忘这条记忆？已复制到便笺的文字由各便笺单独保存。</p>
          <div class="actions"><el-button :disabled="busy" @click="forgetting = null">取消遗忘</el-button>
            <el-button type="danger" plain :disabled="busy" @click="forget">确认遗忘</el-button></div>
        </div>
        <div v-else class="actions">
          <button class="text-action" type="button" :disabled="busy || !!editor" @click="edit(item)">编辑</button>
          <button class="text-action" type="button" :disabled="busy || !!editor" @click="forgetting = item; error = notice = ''">遗忘</button>
        </div>
      </li>
    </ul>
    <div v-if="cursor" class="actions"><el-button :disabled="loading || busy" @click="list(true)">加载更多记忆</el-button></div>
  </div>
</template>

<style scoped>
.memory-toolbar { flex-wrap: wrap; align-items: end; margin-top: 6px; }
.memory-toolbar label { min-width: 9rem; }
.memory-editor { padding: 14px; border: 1px solid var(--border); border-radius: 8px; background: var(--subtle); }
.memory-editor textarea { resize: vertical; }
.memory-list { display: grid; gap: 10px; padding: 0; list-style: none; }
.memory-item {
  min-width: 0;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--white);
  transition: border-color .16s ease, box-shadow .16s ease, transform .16s ease;
}
.memory-item:hover { border-color: var(--accent-border); box-shadow: 0 8px 20px rgba(36, 88, 206, .07); transform: translateY(-1px); }
.memory-item > p { white-space: pre-wrap; margin: 4px 0 7px; overflow-wrap: anywhere; }
.forget-memory { gap: 5px; color: var(--ink-muted); }
</style>
