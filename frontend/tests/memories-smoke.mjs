import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { join } from 'node:path'
import test from 'node:test'
import { dist, verifyBrowser } from './browser.mjs'

async function exercise() {
  const q = selector => document.querySelector(selector)
  const library = () => [...document.querySelectorAll('.memory-library')].find(el => el.getBoundingClientRect().width)
  const entry = text => [...(library()?.querySelectorAll('.memory-item') ?? [])].find(el => el.querySelector('p').textContent === text)
  const wait = async fn => {
    for (let i = 0; i < 200; i++) {
      const value = fn()
      if (value) return value
      await new Promise(resolve => setTimeout(resolve, 30))
    }
    throw Error('Not observed: ' + fn.toString())
  }
  const click = async (label, root = document) => {
    const btn = await wait(() => [...root.querySelectorAll('button')].find(el => el.textContent.trim() === label && !el.disabled && el.getBoundingClientRect().width))
      .catch(() => { throw Error('Could not click ' + label + ' at ' + location.hash + ' (' + (library()?.querySelector('.error')?.innerText || '') + ')') })
    btn.click()
  }
  const input = (el, value) => { el.value = value; el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true })) }
  const filter = val => input(library().querySelector('.memory-toolbar select'), val)
  const nav = page => q('.app-links a[href="#/' + page + '"]').click()
  const ctl = action => fetch('/test/' + action, { method: 'POST' })
  try {
    await wait(() => library()?.querySelectorAll('.memory-item').length === 20)
    await click('加载更多记忆', library())
    await wait(() => entry('业务字典取值'))
    filter('knowledge')
    await wait(() => library().querySelectorAll('.memory-item').length === 1 && entry('业务字典取值'))
    await click('新建记忆', library())
    const form = await wait(() => q('.memory-editor'))
    input(form.querySelector('select'), 'preference')
    input(form.querySelector('textarea'), '先覆盖最小规模')
    await click('保存记忆', form)
    await wait(() => !q('.memory-editor'))
    filter('preference')
    await wait(() => entry('先覆盖最小规模'))
    await click('编辑', entry('先覆盖最小规模'))
    input(q('.memory-editor textarea'), '我编辑的偏好')
    await ctl('advance')
    await click('保存记忆', q('.memory-editor'))
    await click('读取最新记忆', q('.memory-editor'))
    await wait(() => q('.memory-editor .context-snapshot p')?.textContent === '同步后的偏好 V2')
    if (q('.memory-editor textarea').value !== '我编辑的偏好') throw Error('Conflict erased local text')
    input(q('.memory-editor textarea'), '同时覆盖最小规模与重复值')
    await click('保存记忆', q('.memory-editor'))
    await wait(() => entry('同时覆盖最小规模与重复值'))
    nav('workspace')
    await wait(() => q('.materials-reader'))
    await click('工作区上下文')
    const note = await wait(() => q('.workspace-note form textarea'))
    input(note, '已有的便笺草稿')
    q('.note-memories summary').click()
    await wait(() => entry('同时覆盖最小规模与重复值'))
    await ctl('advance')
    await click('追加到便笺草稿', entry('同时覆盖最小规模与重复值'))
    await wait(() => entry('同步后的偏好 V4'))
    if (note.value !== '已有的便笺草稿') throw Error('Stale memory copied without reviewing current version')
    input(note, '🧪'.repeat(2399))
    await click('追加到便笺草稿', entry('同步后的偏好 V4'))
    await wait(() => library().querySelector('.error')?.textContent.includes('超过 2400 字'))
    input(note, '已有的便笺草稿')
    await click('追加到便笺草稿', entry('同步后的偏好 V4'))
    await wait(() => note.value === '已有的便笺草稿\n同步后的偏好 V4' && document.activeElement === note)
    await click('追加到便笺草稿', entry('同步后的偏好 V4'))
    await wait(() => library().innerText.includes('已在当前便笺草稿中'))
    await ctl('no-note-saves')
    input(note, note.value + '，保留手动编辑')
    await click('保存便笺', q('.workspace-note'))
    await wait(() => q('.workspace-note form').textContent.includes('便笺已保存'))
    nav('memories')
    await wait(() => q('.memories-page') && entry('同步后的偏好 V4'))
    await click('遗忘', entry('同步后的偏好 V4'))
    await click('取消遗忘', entry('同步后的偏好 V4'))
    await ctl('no-forgets')
    await click('遗忘', entry('同步后的偏好 V4'))
    await ctl('advance')
    await click('确认遗忘', entry('同步后的偏好 V4'))
    await wait(() => entry('同步后的偏好 V5'))
    if (library().querySelector('.forget-memory')) throw Error('Stale deletion remained confirmed')
    await click('遗忘', entry('同步后的偏好 V5'))
    await click('确认遗忘', entry('同步后的偏好 V5'))
    await wait(() => library().textContent.includes('已遗忘这条记忆'))
    nav('workspace')
    await wait(() => q('.workspace-note form textarea')?.value.includes('保留手动编辑') && !entry('同步后的偏好 V4') && !entry('同步后的偏好 V5'))
    await click('退出')
    await wait(() => q('.login input[type=password]'))
    input(q('.login input[autocomplete=username]'), 'bob')
    input(q('.login input[type=password]'), 'test-only')
    await click('登录')
    await wait(() => q('.account-name')?.textContent === 'bob')
    nav('memories')
    await wait(() => entry('仅 Bob 可见'))
    if (library().querySelectorAll('.memory-item').length !== 1 || q('#app').textContent.includes('业务字典取值')) throw Error('Account state leaked across login')
    if (innerWidth < document.documentElement.scrollWidth) throw Error('Memory page overflow')
    await ctl('pass')
  } catch (error) { await fetch('/test/fail', { method: 'POST', body: error.message }) }
}

for (const width of [1280, 390]) {
  test(`Personal memories, version conflicts, forgetting and draft-only copy at ${width}px`, { timeout: 50000 }, async () => {
    const html = await readFile(join(dist, 'index.html'), 'utf8')
    const done = Promise.withResolvers()
    const mk = (id, category, text) => ({ id, category, text, version: 1, created_at: '2026-01-01', updated_at: '2026-01-01' })
    const alice = [...Array.from({ length: 20 }, (_, i) => mk('b' + i, 'behavior', '运行记录 ' + i)), mk('k', 'knowledge', '业务字典取值')]
    let actor = 'alice', note = { version: 0, text: '' }, forgets = 0
    const server = createServer(async (req, res) => {
      try {
        const url = new URL(req.url, 'http://localhost'), path = url.pathname.replace(/^\/api\/v1/, '')
        const json = value => res.end(JSON.stringify(value))
        const fail = (status, code) => { res.writeHead(status); return json({ error: { code, message: code } }) }
        const identity = () => ({ id: actor, role: 'user', username: actor, csrf_token: 'token-' + actor })
        const items = actor === 'bob' ? [mk('bob-only', 'knowledge', '仅 Bob 可见')] : alice
        if (path === '/') {
          res.setHeader('Content-Type', 'text/html; charset=utf-8')
          return res.end(html.replace('</body>', `<script type="module">(${exercise})()</script></body>`))
        }
        if (/^\/assets\/[\w.-]+\.(css|js)$/.test(path)) {
          res.setHeader('Content-Type', path.endsWith('.js') ? 'text/javascript' : 'text/css')
          return res.end(await readFile(join(dist, path.slice(1))))
        }
        if (path === '/test/fail') { let s = ''; for await (const c of req) s += c; done.reject(Error(s)); return res.end() }
        if (path === '/test/pass') { done.resolve(); return res.end() }
        if (path === '/test/advance') { const item = alice.find(row => row.id === 'new'); item.text = '同步后的偏好 V' + ++item.version; return res.end() }
        if (path === '/test/no-forgets') { assert.equal(forgets, 0); return res.end() }
        if (path === '/test/no-note-saves') { assert.equal(note.version, 0); return res.end() }
        if (path === '/auth/me') return json(identity())
        if (path === '/auth/logout') { actor = null; res.writeHead(204); return res.end() }
        if (path === '/auth/login') { actor = 'bob'; return json(identity()) }
        if (path === '/conversations') return json(actor === 'bob' ? [] : [{ id: 'c', problem_id: 'p', title: '示例' }])
        if (path === '/problems/p') return json({ id: 'p', title: '示例', current_revision: 1 })
        if (path === '/problems/p/revisions/1') return json({ number: 1, materials: { statement: '求和', language: 'python' } })
        if (path.endsWith('/message-window')) return json({ messages: [], has_older: false })
        if (path.endsWith('/runs')) return json([])
        if (path.endsWith('/ask/latest')) return json(null)
        if (path === '/planning-config') return fail(503, 'PLANNING_NOT_CONFIGURED')
        if (path.endsWith('/context') && req.method === 'GET') return json(note)
        if (path === '/me/memories' && req.method === 'GET') {
          assert.equal(url.searchParams.get('limit'), '20')
          const category = url.searchParams.get('category'), before = url.searchParams.get('before')
          const matches = items.filter(item => !category || item.category === category)
          const start = before ? matches.findIndex(item => item.id === before) + 1 : 0
          const batch = matches.slice(start, start + 20)
          return json({ items: batch, next_before: matches.length > start + 20 ? batch.at(-1).id : null })
        }
        const item = items.find(row => path === '/me/memories/' + row.id || path === '/me/memories/' + row.id + '/forget')
        if (req.method === 'GET' && item) return json(item)
        if (req.method === 'POST') {
          assert.equal(req.headers['x-csrf-token'], 'token-' + actor); assert.ok(req.headers['idempotency-key'])
          let raw = ''; for await (const part of req) raw += part
          const body = JSON.parse(raw)
          if (path.endsWith('/context')) {
            assert.deepEqual(body, { expected_version: 0, text: '已有的便笺草稿\n同步后的偏好 V4，保留手动编辑' })
            note = { version: 1, text: body.text }; return json(note)
          }
          if (path === '/me/memories') {
            assert.deepEqual(body, { category: 'preference', text: '先覆盖最小规模' }); alice.unshift(mk('new', body.category, body.text))
            res.writeHead(201); return json({ id: 'new', version: 1 })
          }
          assert.ok(item)
          if (body.expected_version !== item.version) return fail(409, 'VERSION_CONFLICT')
          if (path.endsWith('/forget')) { forgets++; alice.splice(alice.indexOf(item), 1) }
          else { item.text = body.text; item.category = body.category }
          return json({ id: item.id, version: ++item.version })
        }
        res.writeHead(404); res.end()
      } catch (error) { done.reject(error); res.end() }
    })
    await verifyBrowser(server, width, done, '#/memories')
    assert.equal(forgets, 1)
    assert.equal(note.version, 1)
  })
}
