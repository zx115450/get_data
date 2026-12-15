<script setup lang="ts">
import { onUnmounted, ref, watch } from 'vue'
import { ApiClient, ApiError } from './api'
import UiIcon from './UiIcon.vue'

type PackDownload = {
  id: string
  run_id: string
  plan_revision: number
  version: number
  created_at: string
  data_sha256: string
  data_size_bytes: number | null
  count: number | null
  download_path: string
}

type Catalog = {
  packs: PackDownload[]
}

const props = defineProps<{ api: ApiClient; runId: string; revision?: string | number }>()
const emit = defineEmits<{ expired: [] }>()

const open = ref(false)
const loading = ref(false)
const error = ref('')
const packs = ref<PackDownload[]>([])
const lifetime = new AbortController()
const downloadCooldown = ref(new Set<string>())
const downloadCooldownTimers = new Map<string, ReturnType<typeof setTimeout>>()

onUnmounted(() => {
  lifetime.abort()
  for (const handle of downloadCooldownTimers.values()) clearTimeout(handle)
  downloadCooldownTimers.clear()
})

function downloadPath(link: string | null | undefined) {
  try {
    if (!link) return undefined
    const url = new URL(link, location.origin)
    if (url.origin === location.origin && url.pathname.startsWith(`/api/v1/runs/${props.runId}/`)) {
      return url.pathname + url.search
    }
  } catch { /* keep the workspace from navigating away */ }
  return undefined
}

function markDownloadClicked(packId: string, event: MouseEvent) {
  const pack = packs.value.find(item => item.id === packId)
  if (!pack || !downloadPath(pack.download_path)) {
    event.preventDefault()
    return
  }
  if (downloadCooldown.value.has(packId)) {
    event.preventDefault()
    return
  }
  downloadCooldown.value = new Set(downloadCooldown.value).add(packId)
  const prior = downloadCooldownTimers.get(packId)
  if (prior) clearTimeout(prior)
  downloadCooldownTimers.set(packId, setTimeout(() => {
    downloadCooldownTimers.delete(packId)
    const next = new Set(downloadCooldown.value)
    next.delete(packId)
    downloadCooldown.value = next
  }, 2800))
}

function formatBytes(size: number | null | undefined) {
  if (size == null || !Number.isFinite(size) || size < 0) return ''
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / (1024 * 1024)).toFixed(1)} MB`
}

function formatPackTime(iso: string) {
  const time = new Date(iso)
  if (!Number.isFinite(time.getTime())) return ''
  return time.toLocaleString([], {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
  })
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const catalog = await props.api.get<Catalog>(`/runs/${props.runId}/generation`, lifetime.signal)
    if (!lifetime.signal.aborted) packs.value = catalog.packs ?? []
  } catch (cause) {
    if (lifetime.signal.aborted) return
    if (cause instanceof ApiError && cause.status === 401) {
      emit('expired')
      return
    }
    error.value = cause instanceof Error ? cause.message : '暂时无法读取历史数据包。'
  } finally {
    if (!lifetime.signal.aborted) loading.value = false
  }
}

async function toggle() {
  open.value = !open.value
  if (open.value) await load()
}

watch(() => [props.runId, props.revision], () => {
  packs.value = []
  error.value = ''
  if (open.value) void load()
})
</script>

<template>
  <div class="pack-history">
    <button type="button" class="download-link pack-history-toggle" :aria-expanded="open" @click="toggle">
      <UiIcon name="download" :size="16" />
      历史 data.zip
      <span v-if="open && packs.length" class="muted count">{{ packs.length }} 版</span>
    </button>
    <div v-if="open" class="pack-history-panel" role="region" aria-label="本会话历史数据包">
      <p v-if="loading" class="muted" role="status">正在读取历史版本…</p>
      <p v-else-if="error" class="error" role="alert">{{ error }}</p>
      <p v-else-if="!packs.length" class="muted">本会话还没有成功打包的 data.zip。</p>
      <ul v-else class="pack-history-list">
        <li v-for="(pack, index) in packs" :key="pack.id">
          <a
            class="pack-history-link"
            :class="{ latest: index === 0, clicked: downloadCooldown.has(pack.id) }"
            :href="downloadPath(pack.download_path) || undefined"
            :download="downloadPath(pack.download_path) ? `data-v${pack.version}.zip` : undefined"
            :aria-disabled="(!downloadPath(pack.download_path) || downloadCooldown.has(pack.id)) || undefined"
            @click="markDownloadClicked(pack.id, $event)"
          >
            <span>
              {{ downloadCooldown.has(pack.id) ? '已开始下载' : `第 ${pack.version} 版` }}
              <em v-if="index === 0 && !downloadCooldown.has(pack.id)">最新</em>
            </span>
            <small class="muted">
              <template v-if="pack.count != null">{{ pack.count }} 组</template>
              <template v-if="formatBytes(pack.data_size_bytes)">
                <template v-if="pack.count != null"> · </template>{{ formatBytes(pack.data_size_bytes) }}
              </template>
              <template v-if="formatPackTime(pack.created_at)">
                <template v-if="pack.count != null || formatBytes(pack.data_size_bytes)"> · </template>
                {{ formatPackTime(pack.created_at) }}
              </template>
            </small>
          </a>
        </li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.pack-history {
  display: grid;
  gap: 8px;
}
.pack-history-toggle {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  width: fit-content;
  border: 0;
  background: transparent;
  padding: 0;
  cursor: pointer;
  font: inherit;
  text-align: left;
}
.pack-history-toggle .count {
  font-weight: 500;
}
.pack-history-panel {
  display: grid;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: color-mix(in srgb, var(--subtle, #f4f7fb) 80%, #fff);
}
.pack-history-list {
  display: grid;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.pack-history-link {
  display: grid;
  gap: 2px;
  padding: 8px 10px;
  border: 1px solid var(--accent-border, #c5d4f0);
  border-radius: 8px;
  background: var(--accent-soft, #eef4ff);
  color: var(--accent-strong, #1f4fbf);
  text-decoration: none;
  font-weight: 650;
}
.pack-history-link:hover {
  text-decoration: none;
  background: #fff;
}
.pack-history-link.latest {
  border-color: color-mix(in srgb, var(--accent, #2f6fed) 45%, transparent);
}
.pack-history-link[aria-disabled='true'],
.pack-history-link.clicked {
  opacity: .45;
  pointer-events: none;
  background: color-mix(in srgb, var(--subtle, #f4f7fb) 70%, #fff);
  color: #6a7c90;
  border-color: var(--border);
  cursor: default;
}
.pack-history-link span {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.pack-history-link em {
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--accent-border, #c5d4f0) 80%, transparent);
  background: #fff;
  color: var(--accent-strong, #1f4fbf);
  font-size: .68rem;
  font-style: normal;
  font-weight: 650;
}
.pack-history-link small {
  font-weight: 500;
}
</style>
