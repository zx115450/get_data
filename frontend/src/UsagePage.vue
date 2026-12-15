<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ApiClient, ApiError } from './api'
import type { AdminUsage, PersonalUsage, Usage } from './contracts'
import UiIcon from './UiIcon.vue'

const props = defineProps<{ api: ApiClient; admin: boolean }>()
const emit = defineEmits<{ expired: [] }>()
const personal = ref<PersonalUsage | null>(null)
const accounts = ref<AdminUsage | null>(null)
const limit = 50
const offset = ref(0)
const busy = ref(false)
const error = ref('')
const notice = ref('')
const newAccount = ref(false)
const username = ref('')
const password = ref('')
const pendingDisable = ref('')
const mutating = ref(false)
const query = ref('')
const statusFilter = ref<'all' | 'enabled' | 'disabled'>('all')
const locked = computed(() => busy.value || mutating.value)
const validPassword = computed(() => {
  const value = password.value
  return value.length >= 6 && value.length <= 256 && value.trim().length > 0
    && /[A-Za-z]/.test(value) && /[0-9]/.test(value)
})
const validAccount = computed(() => /^[a-zA-Z0-9][a-zA-Z0-9_.-]{2,63}$/.test(username.value.trim())
  && validPassword.value)
let request: AbortController | undefined
let mounted = true
const columns = [
  ['calls', '调用次数'], ['total_tokens', '总 Token'], ['input_tokens', '输入 Token'],
  ['output_tokens', '输出 Token'], ['unknown_calls', '明细不完整'],
] as const satisfies readonly (readonly [keyof Usage, string])[]
const rows = computed(() => props.admin ? (accounts.value?.users.map(user => ({
  key: user.user_id, title: user.username, detail: (user.role === 'admin' ? '管理员' : '普通用户') + (user.enabled ? ' · 已启用' : ' · 已停用'),
  usage: user, account: user,
})) ?? []) : (personal.value?.models.map(row => ({
  key: JSON.stringify([row.model, row.kind]), title: row.model, detail: row.kind === 'ask' ? 'Ask' : 'Plan', usage: row, account: null,
})) ?? []))
const visibleRows = computed(() => {
  if (!props.admin) return rows.value
  const needle = query.value.trim().toLowerCase()
  return rows.value.filter(row => {
    if (needle && !row.title.toLowerCase().includes(needle)) return false
    if (statusFilter.value === 'enabled' && !row.account?.enabled) return false
    if (statusFilter.value === 'disabled' && row.account?.enabled) return false
    return true
  })
})
const adminSummary = computed(() => {
  if (!accounts.value) return null
  const users = accounts.value.users
  const pageCalls = users.reduce((sum, user) => sum + user.calls, 0)
  const pageTokens = users.reduce((sum, user) => sum + user.total_tokens, 0)
  return {
    total: accounts.value.total_users,
    page: users.length,
    enabled: users.filter(user => user.enabled).length,
    disabled: users.filter(user => !user.enabled).length,
    admins: users.filter(user => user.role === 'admin').length,
    pageCalls,
    pageTokens,
  }
})
const format = new Intl.NumberFormat('zh-CN')
const pageLabel = computed(() => {
  if (!accounts.value || !accounts.value.total_users) return '第 1 页'
  return `第 ${offset.value / limit + 1} / ${Math.ceil(accounts.value.total_users / limit)} 页`
})

async function load(start = offset.value) {
  request?.abort()
  const controller = new AbortController()
  request = controller
  busy.value = true
  error.value = ''
  try {
    if (props.admin) {
      const data = await props.api.get<AdminUsage>(`/admin/usage?limit=${limit}&offset=${start}`, controller.signal)
      if (controller.signal.aborted) return
      if (data.total_users > 0 && start >= data.total_users) {
        await load(Math.floor((data.total_users - 1) / limit) * limit)
        return
      }
      accounts.value = data
      offset.value = data.total_users ? start : 0
    } else {
      const data = await props.api.get<PersonalUsage>('/me/usage', controller.signal)
      if (!controller.signal.aborted) personal.value = data
    }
  } catch (cause) {
    if (controller.signal.aborted) return
    if (cause instanceof ApiError && cause.status === 401) emit('expired')
    else error.value = cause instanceof Error ? cause.message : '用量读取失败。'
  } finally { if (request === controller) busy.value = false }
}

async function changeAccount(user?: AdminUsage['users'][number]) {
  if (!props.admin || locked.value || (user ? user.role !== 'user' || (user.enabled && pendingDisable.value !== user.user_id) : !validAccount.value)) return
  mutating.value = true
  notice.value = error.value = ''
  try {
    if (user) {
      await props.api.post(`/admin/users/${user.user_id}/status`, { enabled: !user.enabled })
      if (!mounted) return
      notice.value = `${user.username} 已${user.enabled ? '停用' : '启用'}。`
      pendingDisable.value = ''
    } else {
      await props.api.post('/admin/users', { username: username.value.trim(), password: password.value })
      if (!mounted) return
      notice.value = `已创建普通账号 ${username.value.trim()}。`
      username.value = password.value = ''
      newAccount.value = false
    }
    await load(user ? offset.value : 0)
  } catch (cause) {
    if (!mounted) return
    if (cause instanceof ApiError && cause.status === 401) emit('expired')
    else error.value = cause instanceof Error ? cause.message : '账号操作失败。'
  } finally { mutating.value = false }
}

function cancelCreate() {
  newAccount.value = false
  username.value = ''
  password.value = ''
}

onMounted(() => { void load() })
onUnmounted(() => { mounted = false; request?.abort(); password.value = '' })
</script>

<template>
  <main class="account-page usage-page" :class="{ 'admin-usage': admin }" aria-labelledby="usage-heading">
    <header class="page-head section-heading">
      <div class="page-head-copy">
        <p v-if="admin" class="admin-kicker"><UiIcon name="lock" :size="14" />管理端</p>
        <h1 id="usage-heading">{{ admin ? '账号用量管理' : '我的 Token 用量' }}</h1>
        <p class="muted">{{ admin
          ? '查看租户内账号状态与 Ask / Plan 累计用量，并可创建或启停普通账号。'
          : '查看自己的累计调用及各模型用量。' }}</p>
      </div>
      <div class="actions page-head-actions">
        <el-button :disabled="locked" :loading="busy" @click="load()">
          <span class="button-content">刷新</span>
        </el-button>
        <el-button v-if="admin && !newAccount" type="primary" :disabled="locked" @click="newAccount = true">
          <span class="button-content"><UiIcon name="plus" :size="16" />新增普通账号</span>
        </el-button>
      </div>
    </header>

    <el-alert v-if="error" class="usage-alert" :title="error" type="error" show-icon closable @close="error = ''" />
    <el-alert v-if="notice" class="usage-alert" :title="notice" type="success" show-icon closable @close="notice = ''" />

    <form v-if="admin && newAccount" class="surface account-card form-section new-account" @submit.prevent="changeAccount()">
      <header class="new-account-head">
        <div>
          <h2>新增普通账号</h2>
          <p class="muted">新账号默认可登录工作台；管理员账号需由运维侧创建。</p>
        </div>
      </header>
      <div class="fields-two">
        <label class="field">账号名
          <el-input v-model="username" maxlength="64" autocomplete="off" :disabled="mutating" placeholder="例如 tester01" />
          <span class="muted">3–64 位，以字母或数字开头，可含下划线、点和短横线。</span>
        </label>
        <label class="field">初始密码
          <el-input v-model="password" type="password" show-password maxlength="256" autocomplete="new-password"
            :disabled="mutating" placeholder="至少 6 位，含字母和数字" />
          <span class="muted">至少 6 个字符，须同时包含字母和数字。</span>
        </label>
      </div>
      <div class="actions form-actions">
        <el-button :disabled="mutating" @click="cancelCreate">取消</el-button>
        <el-button native-type="submit" type="primary" :loading="mutating" :disabled="locked || !validAccount">创建账号</el-button>
      </div>
    </form>

    <p v-if="busy && !(accounts || personal)" class="muted usage-loading" role="status">正在读取用量…</p>

    <template v-if="accounts || personal">
      <dl v-if="personal" class="usage-stats">
        <div v-for="[key, label] in columns" :key="key" class="surface">
          <dt>{{ label }}</dt>
          <dd>{{ format.format(personal.totals[key]) }}</dd>
        </div>
      </dl>

      <dl v-else-if="adminSummary" class="usage-stats admin-stats">
        <div class="surface"><dt>账号总数</dt><dd>{{ format.format(adminSummary.total) }}</dd></div>
        <div class="surface"><dt>本页启用</dt><dd>{{ format.format(adminSummary.enabled) }}</dd></div>
        <div class="surface"><dt>本页停用</dt><dd>{{ format.format(adminSummary.disabled) }}</dd></div>
        <div class="surface"><dt>本页调用</dt><dd>{{ format.format(adminSummary.pageCalls) }}</dd></div>
        <div class="surface"><dt>本页 Token</dt><dd>{{ format.format(adminSummary.pageTokens) }}</dd></div>
      </dl>

      <section class="surface account-card usage-panel">
        <header class="section-heading usage-panel-head">
          <div>
            <h2>{{ admin ? '账号明细' : '模型明细' }}</h2>
            <p v-if="accounts" class="muted usage-panel-meta">
              共 {{ accounts.total_users }} 个账号 · {{ pageLabel }}
              <template v-if="query.trim() || statusFilter !== 'all'"> · 当前显示 {{ visibleRows.length }} 条</template>
            </p>
          </div>
          <div v-if="admin" class="usage-toolbar">
            <el-input v-model="query" clearable placeholder="搜索账号" :disabled="busy" class="usage-search" />
            <div class="usage-filters" role="group" aria-label="账号状态筛选">
              <button type="button" :aria-pressed="statusFilter === 'all'" @click="statusFilter = 'all'">全部</button>
              <button type="button" :aria-pressed="statusFilter === 'enabled'" @click="statusFilter = 'enabled'">已启用</button>
              <button type="button" :aria-pressed="statusFilter === 'disabled'" @click="statusFilter = 'disabled'">已停用</button>
            </div>
          </div>
        </header>

        <div v-if="!visibleRows.length" class="usage-empty-state">
          <div class="empty-icon"><UiIcon name="list" :size="22" /></div>
          <h3>{{ admin ? (rows.length ? '没有匹配的账号' : '暂无账号') : '暂无已记录的模型调用' }}</h3>
          <p class="muted">{{ admin
            ? (rows.length ? '试试清空搜索或切换状态筛选。' : '点击右上角新增普通账号。')
            : '发送 Ask 或创建规划任务后，用量会出现在这里。' }}</p>
        </div>

        <div v-else class="usage-table-wrap">
          <table class="usage-table" :class="{ 'admin-table': admin }">
            <thead>
              <tr>
                <th scope="col">{{ admin ? '账号' : '模型' }}</th>
                <th v-for="[key, label] in columns" :key="key" scope="col">{{ label }}</th>
                <th v-if="admin" scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in visibleRows" :key="row.key" :class="{ 'is-disabled': admin && row.account && !row.account.enabled }">
                <th scope="row">
                  <div class="account-cell">
                    <span v-if="admin" class="account-avatar" aria-hidden="true">{{ row.title.slice(0, 1).toUpperCase() }}</span>
                    <span class="account-cell-text">
                      <span class="account-name">{{ row.title }}</span>
                      <span v-if="admin && row.account" class="account-tags">
                        <span class="status-chip" :class="row.account.role === 'admin' ? 'info' : 'neutral'">
                          {{ row.account.role === 'admin' ? '管理员' : '普通用户' }}
                        </span>
                        <span class="status-chip" :class="row.account.enabled ? 'ok' : 'warn'">
                          {{ row.account.enabled ? '已启用' : '已停用' }}
                        </span>
                      </span>
                      <small v-else class="muted">{{ row.detail }}</small>
                    </span>
                  </div>
                </th>
                <td v-for="[key, label] in columns" :key="key" :data-label="label">{{ format.format(row.usage[key]) }}</td>
                <td v-if="admin" data-label="操作" class="account-controls">
                  <template v-if="row.account?.role === 'user'">
                    <template v-if="pendingDisable === row.key && row.account.enabled">
                      <span class="disable-confirm">停用 {{ row.title }}？</span>
                      <el-button size="small" text :disabled="locked" @click="pendingDisable = ''">取消</el-button>
                      <el-button size="small" type="danger" plain :disabled="locked" :loading="mutating"
                        @click="changeAccount(row.account)">确认停用</el-button>
                    </template>
                    <el-button v-else size="small" :type="row.account.enabled ? 'danger' : 'primary'" plain
                      :disabled="locked" @click="row.account.enabled ? pendingDisable = row.key : changeAccount(row.account)">
                      {{ row.account.enabled ? '停用' : '启用' }}
                    </el-button>
                  </template>
                  <span v-else class="muted">系统账号</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <nav v-if="accounts && accounts.total_users > limit" class="usage-pages actions" aria-label="账号用量分页">
          <el-button :disabled="locked || offset === 0" @click="pendingDisable = ''; load(offset - limit)">上一页</el-button>
          <span class="muted">{{ pageLabel }}</span>
          <el-button :disabled="locked || offset + limit >= accounts.total_users"
            @click="pendingDisable = ''; load(offset + limit)">下一页</el-button>
        </nav>
        <p class="usage-help muted">「明细不完整」为缺少输入或输出 Token 数的调用次数。总 Token 计入服务报告的总数，或输入与输出均已报告时的合计。</p>
      </section>
    </template>
  </main>
</template>
