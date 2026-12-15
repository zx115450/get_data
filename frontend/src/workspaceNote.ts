import { reactive } from 'vue'
import { ApiClient, ApiError } from './api'

export type WorkspaceNote = ReturnType<typeof createWorkspaceNote>
export type NoteSnapshot = { version: number; text: string }

export function noteAddition(draft: string, source: string) {
  const text = source ? draft + (draft && !draft.endsWith('\n') ? '\n' : '') + source : draft
  const block = '\n' + source + (source.endsWith('\n') ? '' : '\n')
  const duplicate = !!source && ('\n' + draft + '\n').includes(block)
  return { text, duplicate, tooLong: [...text].length > 2400 }
}

export function createWorkspaceNote(api: ApiClient, conversation: string, revision: number, expired: () => void) {
  const contextPath = (version: number) => `/conversations/${conversation}/revisions/${version}/context`
  const path = contextPath(revision)
  const state = reactive({
    saved: null as NoteSnapshot | null, draft: '', busy: false, stale: true, conflict: false,
    compare: false, error: '', notice: '',
  })

  function report(cause: unknown) {
    if (cause instanceof ApiError && cause.status === 401) expired()
    else if (cause instanceof ApiError && cause.status === 404) state.error = '当前服务未提供此便笺，请确认题目与版本。'
    else state.error = cause instanceof Error ? cause.message : '便笺操作失败，请重试。'
  }

  async function read(force = false) {
    if (state.busy || (!force && !state.stale && state.saved)) return
    state.busy = true
    state.error = state.notice = ''
    try {
      const latest = await api.get<NoteSnapshot>(path)
      const dirty = !!state.saved && state.draft !== state.saved.text
      state.compare = dirty && (state.conflict || state.saved?.version !== latest.version)
      if (!dirty) state.draft = latest.text
      state.saved = latest
      state.conflict = state.stale = false
    } catch (cause) { report(cause) }
    finally { state.busy = false }
  }

  async function save() {
    const base = state.saved
    if (!base || state.stale || state.busy || state.conflict || state.draft === base.text || [...state.draft].length > 2400) return
    state.busy = true
    state.error = state.notice = ''
    try {
      const text = state.draft.trim() ? state.draft : ''
      const result = await api.post<NoteSnapshot>(path, { expected_version: base.version, text })
      state.saved = result
      state.draft = result.text
      state.compare = state.stale = state.conflict = false
      state.notice = result.text ? '便笺已保存。' : '便笺已清空。'
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409 && cause.code === 'VERSION_CONFLICT') {
        state.stale = state.conflict = true
        state.error = '保存冲突，已保留你的编辑。请读取最新版本后核对。'
      } else report(cause)
    } finally { state.busy = false }
  }
  async function readEarlier(version: number, signal: AbortSignal) {
    if (!Number.isInteger(version) || version < 1 || version >= revision) throw Error('请选择已有的旧资料版本。')
    try {
      return await api.get<NoteSnapshot>(contextPath(version), signal)
    } catch (cause) {
      if (!signal.aborted && cause instanceof ApiError && cause.status === 401) expired()
      throw cause
    }
  }
  return Object.assign(state, { read, save, readEarlier })
}
