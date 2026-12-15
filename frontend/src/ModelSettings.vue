<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ApiClient, ApiError } from './api'
import type { PersonalModel } from './contracts'

const props = defineProps<{ api: ApiClient }>()
const emit = defineEmits<{ expired: []; saved: [] }>()
const lifetime = new AbortController()
const saved = ref<PersonalModel | null>(null)
const baseUrl = ref('')
const apiKey = ref('')
const models = ref<string[]>([])
const model = ref('')
const busy = ref<'load' | 'discover' | 'save' | ''>('load')
const loaded = ref(false)
const error = ref('')
const notice = ref('')

/** Common OpenAI-compatible endpoints shown in the Base URL picker. */
const BASE_URL_PRESETS = [
  { label: 'DeepSeek', value: 'https://api.deepseek.com/v1' },
  { label: '通义千问（DashScope 兼容模式）', value: 'https://dashscope.aliyuncs.com/compatible-mode/v1' },
  { label: '智谱 GLM', value: 'https://open.bigmodel.cn/api/paas/v4' },
  { label: 'OpenAI', value: 'https://api.openai.com/v1' },
  { label: '月之暗面 Kimi', value: 'https://api.moonshot.cn/v1' },
  { label: '硅基流动 SiliconFlow', value: 'https://api.siliconflow.cn/v1' },
  { label: '百川 Baichuan', value: 'https://api.baichuan-ai.com/v1' },
] as const

function normalize(raw: string) {
  try {
    const url = new URL(raw.trim())
    if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) return ''
    return url.href.replace(/\/+$/, '')
  } catch { return '' }
}

function pickBaseUrl(value: string) {
  const next = value.trim()
  if (next === baseUrl.value) return
  baseUrl.value = next
  apiKey.value = ''
  changed()
}

function onBaseUrlInput(event: Event) {
  pickBaseUrl((event.target as HTMLInputElement).value)
}

const presetSelected = computed(() => {
  const current = endpoint.value || baseUrl.value.trim()
  return BASE_URL_PRESETS.find((item) => item.value === current)?.value ?? ''
})

const endpoint = computed(() => normalize(baseUrl.value))
const reuseKey = computed(() => !!saved.value && normalize(saved.value.base_url) === endpoint.value)
const canDiscover = computed(() => !!(loaded.value && endpoint.value && (reuseKey.value || apiKey.value.trim())))
const canSave = computed(() => canDiscover.value && models.value.includes(model.value) &&
  (!reuseKey.value || model.value !== saved.value?.model || !!apiKey.value.trim()))

function report(cause: unknown) {
  if (lifetime.signal.aborted) return
  if (cause instanceof ApiError && cause.status === 401) emit('expired')
  else error.value = cause instanceof Error ? cause.message : '操作失败，请重试。'
}

function changed() {
  models.value = []
  model.value = reuseKey.value ? saved.value?.model ?? '' : ''
  error.value = ''
  notice.value = ''
}

async function load() {
  busy.value = 'load'
  error.value = ''
  try {
    const config = await props.api.get<PersonalModel | null>('/me/model-config', lifetime.signal)
    if (lifetime.signal.aborted) return
    saved.value = config
    baseUrl.value = config?.base_url ?? ''
    model.value = config?.model ?? ''
    loaded.value = true
  } catch (cause) { report(cause) }
  finally { busy.value = '' }
}

function connection() {
  const key = apiKey.value.trim()
  return key ? { base_url: endpoint.value, api_key: key } : { base_url: endpoint.value }
}

async function discover() {
  if (!canDiscover.value || busy.value) return
  busy.value = 'discover'
  error.value = notice.value = ''
  try {
    const result = await props.api.post<{ models: string[] }>('/me/model-config/models', connection())
    if (lifetime.signal.aborted) return
    models.value = result.models
    if (!models.value.includes(model.value)) model.value = models.value.length === 1 ? models.value[0] : ''
    notice.value = models.value.length ? `已读取 ${models.value.length} 个模型。` : '服务未返回可选模型，请检查地址和 API Key。'
  } catch (cause) { report(cause) }
  finally { busy.value = '' }
}

async function save() {
  if (!canSave.value || busy.value) return
  busy.value = 'save'
  error.value = notice.value = ''
  try {
    const result = await props.api.post<PersonalModel>('/me/model-config', { ...connection(), model: model.value })
    if (lifetime.signal.aborted) return
    saved.value = result
    baseUrl.value = result.base_url
    model.value = result.model
    apiKey.value = ''
    notice.value = '已保存。后续 Ask 和 Plan 将使用此模型。'
    emit('saved')
  } catch (cause) { report(cause) }
  finally { busy.value = '' }
}

onMounted(load)
onUnmounted(() => { lifetime.abort(); apiKey.value = '' })
</script>

<template>
  <main class="account-page model-settings" aria-labelledby="settings-heading">
    <header class="page-head"><h1 id="settings-heading">个人模型设置</h1>
      <p class="muted">连接兼容 OpenAI API 的服务，供自己的 Ask 对话和 Plan 规划使用。</p>
    </header>
    <form class="surface account-card form-section" @submit.prevent="save">
      <p v-if="busy === 'load'" class="muted" role="status">正在读取个人配置…</p>
      <template v-if="loaded">
        <div v-if="saved" class="saved-model"><span class="muted">当前模型</span><strong>{{ saved.model }}</strong><span>{{ saved.base_url }}</span></div>
        <p v-else class="muted">尚未设置个人模型。</p>
        <div class="field">
          <span class="field-label">API Base URL</span>
          <div class="base-url-presets" role="listbox" aria-label="推荐 API Base URL">
            <button
              v-for="item in BASE_URL_PRESETS"
              :key="item.value"
              type="button"
              class="base-url-preset"
              role="option"
              :aria-selected="presetSelected === item.value"
              :class="{ active: presetSelected === item.value }"
              :disabled="!!busy"
              :title="item.value"
              @click="pickBaseUrl(item.value)"
            >
              <strong>{{ item.label }}</strong>
              <small>{{ item.value }}</small>
            </button>
          </div>
          <input
            :value="baseUrl"
            class="native-input"
            type="url"
            autocomplete="off"
            spellcheck="false"
            :disabled="!!busy"
            placeholder="或直接输入 https://api.example.com/v1"
            @input="onBaseUrlInput"
          />
          <span class="muted">先点选上方推荐地址，也可自行填写兼容 OpenAI 的 HTTPS 接口（可含 /v1）。</span>
        </div>
        <p v-if="baseUrl.trim() && !endpoint" class="error">请输入不含账号、查询参数或片段的 HTTPS 地址。</p>
        <label class="field">API Key
          <input v-model="apiKey" class="native-input" type="password" autocomplete="new-password" spellcheck="false"
            :disabled="!!busy" :placeholder="reuseKey ? '留空沿用已保存的 Key' : '输入此服务的 API Key'" @input="changed" />
          <span v-if="saved && !reuseKey" class="muted">更换服务地址后，请输入新地址对应的 Key。</span>
        </label>
        <div class="actions"><el-button :disabled="!!busy || !canDiscover" :loading="busy === 'discover'" @click="discover">获取模型列表</el-button></div>
        <label class="field">使用模型
          <select v-model="model" class="native-input" :disabled="!!busy || !models.length">
            <option v-if="!model" value="" disabled>{{ models.length ? '请选择模型' : '先获取模型列表' }}</option>
            <option v-if="model && !models.includes(model)" :value="model">{{ model }}</option>
            <option v-for="name in models" :key="name" :value="name">{{ name }}</option>
          </select>
        </label>
      </template>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <p v-if="notice" class="muted" role="status">{{ notice }}</p>
      <div v-if="loaded" class="actions form-actions">
        <el-button type="primary" native-type="submit" :disabled="!!busy || !canSave" :loading="busy === 'save'">保存模型配置</el-button>
      </div>
      <el-button v-else-if="!busy" @click="load">重新读取</el-button>
    </form>
  </main>
</template>
