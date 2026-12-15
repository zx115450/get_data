import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { join } from 'node:path'
import test from 'node:test'
import { dist, verifyBrowser } from './browser.mjs'

async function exercise(admin, mobile) {
  const q = sel => document.querySelector(sel)
  const wait = async predicate => {
    for (let i = 0; i < 250; i++) {
      const value = predicate()
      if (value) return value
      await new Promise(resolve => setTimeout(resolve, 40))
    }
    throw Error('Timed out: ' + predicate.toString())
  }
  const tab = name => q('.app-links a[href="#/' + name + '"]').click()
  const button = (text, root = document) => [...root.querySelectorAll('button')].find(el => el.textContent.trim() === text && !el.disabled)
  const edit = (input, value) => {
    input.value = value
    input.dispatchEvent(new Event(input.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }))
  }
  const row = name => [...document.querySelectorAll('.usage-table tbody tr')].find(tr => tr.querySelector('th span').textContent === name)
  const fit = () => { if (innerWidth < document.documentElement.scrollWidth) throw Error('Horizontal overflow') }
  try {
    if (admin) {
      await wait(() => row('root'))
      if (!q('.admin-usage') || row('root').querySelector('button')) throw Error('Wrong admin entry or privileged account is editable')
      if (row('root').querySelector('[data-label="总 Token"]').innerText !== '1,234') throw Error('Wrong total')
      fit()
      button('下一页').click()
      await wait(() => row('last'))
      button('上一页').click()
      await wait(() => row('root'))
      button('新增普通账号').click()
      edit(await wait(() => q('.new-account input')), 'author')
      if (button('创建账号')) throw Error('Accepted an empty password')
      edit(q('.new-account input[type=password]'), 'fixture-password-only')
      ;(await wait(() => button('创建账号'))).click()
      await wait(() => row('author'))
      button('停用', row('author')).click()
      await wait(() => button('确认停用', row('author')))
      button('取消', row('author')).click()
      await fetch('/test/no-status')
      button('停用', row('author')).click()
      ;(await wait(() => button('确认停用', row('author')))).click()
      await wait(() => button('启用', row('author')))
      button('启用', row('author')).click()
      await wait(() => row('author')?.textContent.includes('已启用') && button('停用', row('author')))
      tab('workspace')
      await wait(() => q('.materials-reader'))
      tab('usage')
      await wait(() => q('.usage-stats'))
    } else {
      await wait(() => q('.materials-reader') && q('.ask-consent'))
      if (q('.app-links a[href="#/admin"]') || q('.admin-usage')) throw Error('Admin entry exposed to regular user')
      if (mobile) q('.mobile-switch button:last-child').click()
      edit(q('.chat-composer textarea'), '尚未发送的问题')
      q('.ask-consent input').click()
      button('Plan · 规划').click()
      button('方案规划').click()
      await wait(() => q('.task-form .notice'))
      edit(q('.task-form textarea'), '尚未提交的目标')
      q('.task-actions input').click()
      tab('model')
      await wait(() => q('.model-settings input[type=url]'))
      const url = q('.model-settings input[type=url]')
      const key = q('.model-settings input[type=password]')
      const select = q('.model-settings select')
      const list = () => button('获取模型列表')
      const save = () => button('保存模型配置')
      edit(url, 'https://models.example/v1/')
      if (list()) throw Error('Allowed discovery without a new key')
      edit(key, 'fixture-one')
      edit(url, 'https://different.example/v1')
      await wait(() => key.value === '')
      if (list()) throw Error('Carried an unsaved credential to a new address')
      edit(url, 'https://models.example/v1/')
      edit(key, 'fixture-one')
      ;(await wait(list)).click()
      await wait(() => q('.model-settings .error')?.textContent.includes('测试服务暂不可用'))
      if (url.value !== 'https://models.example/v1/' || key.value !== 'fixture-one') throw Error('Lost editable fields on discovery failure')
      ;(await wait(list)).click()
      await wait(() => select.options.length === 3 && !select.disabled)
      edit(select, 'alpha')
      ;(await wait(save)).click()
      await wait(() => q('.saved-model')?.textContent.includes('alpha') && key.value === '')
      tab('workspace')
      await wait(() => q('.task-form .notice')?.textContent.includes('models.example/v1') && q('.task-form .notice')?.textContent.includes('alpha'))
      if (q('.task-form textarea').value !== '尚未提交的目标' || q('.task-actions input').checked) throw Error('Plan draft or approval not refreshed')
      button('Ask · 讨论').click()
      if (!q('.ask-consent summary').innerText.includes('alpha') || q('.ask-consent input').checked || q('.chat-composer textarea').value !== '尚未发送的问题')
        throw Error('Ask draft or approval not refreshed')
      tab('model')
      await wait(() => url.getBoundingClientRect().width > 0)
      list().click()
      await wait(() => !select.disabled && select.options.length >= 2)
      edit(select, 'beta')
      ;(await wait(save)).click()
      await wait(() => q('.saved-model').textContent.includes('beta'))
      edit(url, 'https://other.example/v1')
      await wait(() => !list() && select.disabled)
      edit(key, 'fixture-two')
      ;(await wait(list)).click()
      await wait(() => select.value === 'gamma')
      save().click()
      await wait(() => q('.saved-model').textContent.includes('gamma') && key.value === '')
      if (document.body.innerText.includes('fixture-two')) throw Error('Key exposed as visible text')
      fit()
      tab('usage')
      await wait(() => q('.usage-stats'))
      if (!q('.usage-stats').innerText.includes('1,234') || !row('gamma').textContent.includes('Plan')) throw Error('Wrong personal totals or breakdown')
      fit()
      button('刷新用量').click()
      await wait(() => row('gamma')?.textContent.includes('1,235'))
    }
    await fetch('/test/pass')
  } catch (error) { await fetch('/test/fail', { method: 'POST', body: error.message }) }
}

for (const admin of [false, true]) for (const width of [1280, 390]) {
  test(`${admin ? 'Management' : 'Personal settings and usage'} at ${width}px`, { timeout: 50000 }, async () => {
    const html = await readFile(join(dist, 'index.html'), 'utf8')
    const done = Promise.withResolvers()
    let config = null, discoveries = 0, personalLoads = 0
    let firstDiscoveryKey
    const states = []
    const usage = { calls: 4, input_tokens: 5, output_tokens: 10, unknown_calls: 2, total_tokens: 1234 }
    const user = (name, role) => ({ ...usage, user_id: name, username: name, role, enabled: true })
    const users = [user('root', 'admin'), ...Array.from({ length: 49 }, (_, i) => user('user' + i, 'user')), user('last', 'user')]
    const routes = {
      '/auth/me': { id: 'u', role: admin ? 'admin' : 'user', username: admin ? 'root' : 'author', csrf_token: 'test' },
      '/conversations': [{ id: 'c', title: '示例题', problem_id: 'p' }],
      '/problems/p': { id: 'p', title: '示例题', current_revision: 1 },
      '/problems/p/revisions/1': { number: 1, materials: { statement: '求和', language: 'python', standard_source: 'print(0)' } },
      '/conversations/c/runs': [], '/conversations/c/messages': [], '/conversations/c/ask/latest': null,
    }
    const server = createServer(async (req, res) => {
      try {
        const url = new URL(req.url, 'http://localhost')
        const path = url.pathname.replace(/^\/api\/v1/, '')
        const json = value => res.end(JSON.stringify(value))
        if (path === '/') {
          res.setHeader('Content-Type', 'text/html; charset=utf-8')
          return res.end(html.replace('</body>', `<script type="module">(${exercise})(${admin},${width < 600})</script></body>`))
        }
        if (/^\/assets\/[\w.-]+\.(css|js)$/.test(path)) {
          res.setHeader('Content-Type', path.endsWith('.js') ? 'text/javascript' : 'text/css')
          return res.end(await readFile(join(dist, path.slice(1))))
        }
        if (path === '/test/fail') { let reason = ''; for await (const chunk of req) reason += chunk; done.reject(Error(reason)); return res.end() }
        if (path === '/test/pass') { done.resolve(); return res.end() }
        if (path === '/test/no-status') { assert.equal(states.length, 0); return res.end() }
        if (path === '/me/model-config' && req.method === 'GET') return json(config)
        if (path === '/planning-config') return json({ id: config?.id ?? 10, model: config?.model ?? 'platform',
          destination: config?.base_url ?? 'https://default.example/v1', data_scope: ['题面'], max_calls: 1, max_output_tokens: 300, scope_version: 'v1' })
        if (path === '/me/usage') {
          const totals = { ...usage, total_tokens: usage.total_tokens + personalLoads++ }
          return json({ totals, models: [{ ...totals, model: 'gamma', kind: 'plan' }] })
        }
        if (path === '/admin/usage') {
          assert.ok(admin, 'Regular user requested admin usage')
          assert.equal(url.searchParams.get('limit'), '50')
          const start = Number(url.searchParams.get('offset'))
          return json({ users: users.slice(start, start + 50), total_users: users.length })
        }
        if (req.method === 'POST') {
          assert.ok(req.headers['idempotency-key'])
          assert.equal(req.headers['x-csrf-token'], 'test')
          let raw = ''
          for await (const chunk of req) raw += chunk
          const body = JSON.parse(raw)
          if (path === '/admin/users') {
            assert.ok(admin)
            assert.deepEqual(body, { username: 'author', password: 'fixture-password-only' })
            users.unshift(user('author', 'user'))
            return json(users[0])
          }
          if (path === '/admin/users/author/status') {
            assert.ok(admin)
            states.push(body.enabled)
            users[0].enabled = body.enabled
            return json(users[0])
          }
          const other = body.base_url === 'https://other.example/v1'
          if (!other) assert.equal(body.base_url, 'https://models.example/v1')
          if (other) assert.equal(body.api_key, 'fixture-two')
          else if (!config) assert.equal(body.api_key, 'fixture-one')
          else assert.ok(!Object.hasOwn(body, 'api_key'), 'Same endpoint should accept a model change without the saved credential')
          if (path === '/me/model-config/models') {
            discoveries++
            if (discoveries === 1) {
              firstDiscoveryKey = req.headers['idempotency-key']
              res.writeHead(502)
              return json({ error: { message: '测试服务暂不可用' } })
            }
            if (discoveries === 2) assert.equal(req.headers['idempotency-key'], firstDiscoveryKey)
            return json({ models: other ? ['gamma'] : ['alpha', 'beta'] })
          }
          assert.equal(path, '/me/model-config')
          config = { id: (config?.id ?? 10) + 1, base_url: body.base_url, model: body.model }
          return json(config)
        }
        if (Object.hasOwn(routes, path)) return json(routes[path])
        res.writeHead(404); res.end()
      } catch (error) { done.reject(error); res.end() }
    })
    await verifyBrowser(server, width, done, admin ? '' : '#/admin')
    if (admin) assert.deepEqual(states, [false, true])
    else { assert.equal(config.model, 'gamma'); assert.equal(personalLoads, 2) }
  })
}
