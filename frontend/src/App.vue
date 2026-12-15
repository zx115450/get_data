<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { ApiClient, ApiError } from './api'
import type { Identity } from './contracts'
import UiIcon from './UiIcon.vue'
import Workspace from './Workspace.vue'
import ModelSettings from './ModelSettings.vue'
import UsagePage from './UsagePage.vue'
import MemoryLibrary from './MemoryLibrary.vue'

const api = new ApiClient()
const actor = ref<Identity | null>(null)
const checking = ref(true)
const busy = ref(false)
const error = ref('')
const username = ref('')
const password = ref('')
type Page = 'workspace' | 'memories' | 'model' | 'usage' | 'admin'
const page = ref<Page>('workspace')
const workspaceOpened = ref(false)
const settingsOpened = ref(false)
const configEpoch = ref(0)
const memoryEpoch = ref(0)
const links = [
  { page: 'workspace', title: '工作台' }, { page: 'memories', title: '长期记忆' }, { page: 'model', title: '模型设置' },
  { page: 'usage', title: '我的用量' }, { page: 'admin', title: '管理端' },
] as const

function readRoute() {
  if (!actor.value) return
  const route = location.hash.slice(2)
  const allowed = links.find(link => link.page === route && (route !== 'admin' || actor.value?.role === 'admin'))
  page.value = allowed?.page ?? (actor.value.role === 'admin' ? 'admin' : 'workspace')
  if (location.hash && !allowed) history.replaceState(null, '', '#/' + page.value)
  if (page.value === 'workspace') workspaceOpened.value = true
  if (page.value === 'model') settingsOpened.value = true
}

function openSettings() { location.hash = '/model' }

function accept(identity: Identity) {
  api.csrf = identity.csrf_token
  actor.value = identity
  workspaceOpened.value = settingsOpened.value = false
  configEpoch.value = memoryEpoch.value = 0
  readRoute()
}

function expire() {
  api.clear()
  actor.value = null
  error.value = '会话已失效，请重新登录。'
}

onMounted(async () => {
  window.addEventListener('hashchange', readRoute)
  try {
    accept(await api.get<Identity>('/auth/me'))
  } catch (cause) {
    if (!(cause instanceof ApiError && cause.status === 401)) error.value = (cause as Error).message
  } finally {
    checking.value = false
  }
})
onUnmounted(() => window.removeEventListener('hashchange', readRoute))

async function login() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    accept(await api.post<Identity>('/auth/login', { username: username.value.trim(), password: password.value }))
    password.value = ''
  } catch (cause) {
    error.value = (cause as Error).message
  } finally {
    busy.value = false
  }
}

async function logout() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await api.post('/auth/logout')
    api.clear()
    actor.value = null
    history.replaceState(null, '', location.pathname + location.search)
  } catch (cause) {
    if (cause instanceof ApiError && cause.status === 401) expire()
    else error.value = (cause as Error).message
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <span class="brand-mark"><UiIcon name="brand" :size="21" /></span>
        <span>造数工作台</span>
      </div>
      <nav v-if="actor" class="app-links" aria-label="账号导航">
        <template v-for="link in links" :key="link.page">
          <a v-if="link.page !== 'admin' || actor.role === 'admin'" :href="'#/' + link.page"
            :aria-current="page === link.page ? 'page' : undefined">{{ link.title }}</a>
        </template>
      </nav>
      <div v-if="actor" class="account">
        <span class="account-avatar" aria-hidden="true">{{ actor.username.slice(0, 1).toUpperCase() }}</span>
        <span class="account-name" :title="actor.username">{{ actor.username }}</span>
        <el-button class="quiet-button" text :loading="busy" @click="logout">
          <span class="button-content"><UiIcon name="logout" :size="16" />退出</span>
        </el-button>
      </div>
    </div>
  </header>
  <p v-if="checking" class="page-loading" role="status">正在检查登录状态…</p>
  <template v-else-if="actor">
    <el-alert v-if="error" class="global-alert" :title="error" type="error" show-icon @close="error = ''" />
    <Workspace v-if="workspaceOpened" v-show="page === 'workspace'" :key="actor.id" :api="api" :config-epoch="configEpoch" :memory-epoch="memoryEpoch"
      @settings="openSettings" @expired="expire" />
    <ModelSettings v-if="settingsOpened" v-show="page === 'model'" :api="api" @expired="expire" @saved="configEpoch++" />
    <main v-if="page === 'memories'" :key="'memory-' + actor.id" class="account-page memories-page">
      <header class="page-head"><h1>我的长期记忆</h1><p class="muted">保存跨题目使用的偏好、做法和业务知识。在题目工作区可将选定条目追加到便笺草稿。</p></header>
      <section class="surface account-card"><MemoryLibrary :api="api" @expired="expire" @changed="memoryEpoch++" /></section>
    </main>
    <UsagePage v-if="page === 'usage' || (page === 'admin' && actor.role === 'admin')" :key="page" :api="api"
      :admin="page === 'admin'" @expired="expire" />
  </template>
  <main v-else class="login-shell">
    <form class="surface login" aria-labelledby="login-title" @submit.prevent="login">
      <div class="empty-icon login-icon"><UiIcon name="lock" :size="22" /></div>
      <div class="login-heading">
        <h1 id="login-title">登录工作台</h1>
        <p class="muted">管理题目资料、测试任务和数据方案。</p>
      </div>
      <label class="field">账号
        <el-input v-model="username" placeholder="请输入账号" maxlength="64" autocomplete="username" aria-label="账号" :disabled="busy" />
      </label>
      <label class="field">密码
        <el-input v-model="password" placeholder="请输入密码" type="password" maxlength="256" autocomplete="current-password" aria-label="密码" :disabled="busy" />
      </label>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <el-button type="primary" native-type="submit" :loading="busy" :disabled="!username.trim() || !password">登录</el-button>
    </form>
  </main>
</template>
