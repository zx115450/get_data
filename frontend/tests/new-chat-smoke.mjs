import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { join } from 'node:path'
import test from 'node:test'
import { dist, verifyBrowser } from './browser.mjs'

async function exercise(mobile) {
  const q = selector => document.querySelector(selector)
  async function wait(fn) {
    for (let i = 0; i < 200; i++) {
      const value = fn()
      if (value) return value
      await new Promise(resolve => setTimeout(resolve, 30))
    }
    throw Error('Not observed: ' + fn.toString())
  }
  const button = name => [...document.querySelectorAll('button')].find(el => el.textContent.trim() === name && !el.disabled)
  const click = async name => (await wait(() => button(name))).click()
  try {
    await wait(() => q('.materials-reader') && q('.chat-composer'))
    if (mobile) await click('对话')
    const priorHeading = q('#problem-heading').textContent
    await click('新建对话')
    await wait(() => q('.chat-intro') && q('#problem-heading').textContent !== priorHeading)
    if (q('.chat-log .chat-message')) throw Error('New conversation kept old messages')
    q('.workspace-picker .el-select__wrapper').click()
    const items = await wait(() => {
      const list = [...document.querySelectorAll('.el-select-dropdown__item')].filter(item => item.getBoundingClientRect().width)
      return list.length >= 2 ? list : null
    })
    if (items.filter(item => item.textContent.trim().startsWith('数组')).length < 2)
      throw Error('Same-problem conversation missing from picker')
    const prior = items.find(item => {
      const text = item.textContent.trim()
      return text.startsWith('数组') && text !== q('#problem-heading').textContent
    })
    prior.click()
    await wait(() => q('#problem-heading').textContent === priorHeading && q('.materials-reader'))
    await fetch('/test/pass', { method: 'POST' })
  } catch (error) { await fetch('/test/fail', { method: 'POST', body: error.message }) }
}

for (const width of [1280, 390]) {
  test(`Same-problem new conversation at ${width}px`, { timeout: 40000 }, async () => {
    const html = await readFile(join(dist, 'index.html'), 'utf8')
    const done = Promise.withResolvers()
    const conversations = [
      { id: 'c', problem_id: 'p', title: '数组', created_at: '2026-03-06T04:00:00.000Z' },
    ]
    let created = 0
    const server = createServer(async (req, res) => {
      try {
        const path = new URL(req.url, 'http://localhost').pathname.replace(/^\/api\/v1/, '')
        const json = value => res.end(JSON.stringify(value))
        if (path === '/') {
          res.setHeader('Content-Type', 'text/html; charset=utf-8')
          return res.end(html.replace('</body>', `<script type="module">(${exercise})(${width < 500})</script></body>`))
        }
        if (/^\/assets\/[\w.-]+\.(css|js)$/.test(path)) {
          res.setHeader('Content-Type', path.endsWith('.js') ? 'text/javascript' : 'text/css')
          return res.end(await readFile(join(dist, path.slice(1))))
        }
        if (path === '/test/pass') { done.resolve(); return res.end() }
        if (path === '/test/fail') { let s = ''; for await (const chunk of req) s += chunk; done.reject(Error(s)); return res.end() }
        if (path === '/auth/me') return json({ id: 'u', role: 'user', username: 'author', csrf_token: 'token' })
        if (path === '/conversations' && req.method !== 'POST') return json(conversations)
        if (path === '/planning-config') return json({ id: 1, model: 'fixture', destination: 'local', data_scope: ['题面'], scope_version: 'v1' })
        if (path === '/problems/p') return json({ id: 'p', current_revision: 1 })
        if (path === '/problems/p/revisions/1') return json({ number: 1, materials: { statement: '求和', language: 'python', standard_source: 'print(0)' } })
        if (path.endsWith('/runs')) return json([])
        if (path.endsWith('/message-window')) {
          if (path.includes('/c/')) return json({
            messages: [{ seq: 1, role: 'user', blocks: [{ type: 'text', markdown: '旧问' }], created_at: '2026-03-06T04:01:00.000Z' }],
            has_older: false,
          })
          return json({ messages: [], has_older: false })
        }
        if (path.endsWith('/ask/latest')) return json(null)
        if (path.endsWith('/context') && req.method === 'GET') return json({ version: 0, text: '' })
        if (req.method === 'POST') {
          assert.equal(req.headers['x-csrf-token'], 'token')
          assert.ok(req.headers['idempotency-key'])
          let raw = ''
          for await (const chunk of req) raw += chunk
          const body = JSON.parse(raw || '{}')
          assert.equal(path, '/conversations')
          assert.equal(body.problem_id, 'p')
          assert.ok(String(body.title).startsWith('数组'))
          created++
          const item = { id: 'e' + created, problem_id: 'p', title: body.title, created_at: new Date().toISOString() }
          conversations.unshift(item)
          res.writeHead(201)
          return json(item)
        }
        res.writeHead(404); res.end()
      } catch (error) { done.reject(error); res.end() }
    })
    await verifyBrowser(server, width, done)
    assert.equal(created, 1)
  })
}
