import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { join } from 'node:path'
import test from 'node:test'
import { dist, verifyBrowser } from './browser.mjs'

async function readHistory(mobile) {
  async function waitFor(check) {
    for (let i = 0; i < 200; i++) {
      if (check()) return
      await new Promise(resolve => setTimeout(resolve, 25))
    }
    throw Error('Did not observe ' + check.toString())
  }
  const entries = () => [...document.querySelectorAll('.chat-log [data-seq]')]
  const earlier = () => [...document.querySelectorAll('button')].find(el => el.textContent.trim() === '加载更早消息')
  const frame = () => new Promise(resolve => requestAnimationFrame(resolve))
  try {
    if (mobile) {
      await waitFor(() => document.querySelector('.mobile-switch button:last-child'))
      document.querySelector('.mobile-switch button:last-child').click()
    }
    if (sessionStorage.getItem('history-race')) {
      await waitFor(() => entries().at(-1)?.dataset.seq === '207')
      if (!entries().some(el => el.dataset.seq === '206')) throw Error('New answer lost its question while opening history')
      await fetch('/test/pass')
      return
    }
    await waitFor(() => entries().length === 40 && earlier() && !earlier().disabled)
    if (entries()[0].dataset.seq !== '166' || entries().at(-1).dataset.seq !== '205') throw Error('Wrong initial page')
    const log = document.querySelector('.chat-log')
    await waitFor(() => log.scrollHeight - log.clientHeight - log.scrollTop < 5)
    const input = document.querySelector('.chat-composer textarea')
    input.value = '这个未发送的问题要保留'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    log.scrollTop = 0
    await frame()
    earlier().click()
    await waitFor(() => log.textContent.includes('较早消息暂不可用'))
    if (entries().length !== 40 || !earlier()) throw Error('Failed page discarded the current window')
    const anchor = entries()[0]
    const top = anchor.getBoundingClientRect().top
    earlier().click()
    await waitFor(() => entries().length === 80)
    await frame()
    const shift = anchor.getBoundingClientRect().top - top
    if (Math.abs(shift) > 2) throw Error('Prepending a page moved the reader by ' + shift + 'px')
    while (earlier()) {
      log.scrollTop = 0
      const count = entries().length
      earlier().click()
      await waitFor(() => entries().length > count)
    }
    if (entries().some((el, i) => Number(el.dataset.seq) !== i + 1) || entries().length !== 205)
      throw Error('History contains a gap or a duplicate')
    if (input.value !== '这个未发送的问题要保留') throw Error('Loading history lost the draft')
    await fetch('/test/next-round')
    sessionStorage.setItem('history-race', '1')
    location.reload()
  } catch (error) { await fetch('/test/fail', { method: 'POST', body: error.message }) }
}

for (const width of [1280, 390]) {
  test(`Recent history and anchored paging at ${width}px`, { timeout: 50000 }, async () => {
    const html = await readFile(join(dist, 'index.html'), 'utf8')
    const done = Promise.withResolvers()
    const history = Array.from({ length: 205 }, (_, i) => ({
      seq: i + 1, role: i === 1 ? 'assistant' : 'user', blocks: [{ type: 'text', markdown: '消息 ' + (i + 1) }],
    }))
    const cursors = []
    let racing = false, raceReads = 0
    const routes = {
      '/auth/me': { id: 'u', role: 'user', username: 'author', csrf_token: 'fixture' },
      '/conversations': [{ id: 'c', title: '测试', problem_id: 'p' }],
      '/problems/p': { id: 'p', title: '测试', current_revision: 1 },
      '/problems/p/revisions/1': { number: 1, materials: { statement: '给定一个数组', language: 'python', standard_source: 'print(1)' } },
      '/conversations/c/runs': [],
      '/planning-config': { id: 1, model: 'test', destination: 'fixture', scope_version: 'v1', data_scope: [] },
    }
    const server = createServer(async (req, res) => {
      try {
        const url = new URL(req.url, 'http://localhost')
        const route = url.pathname.replace(/^\/api\/v1/, '')
        if (route === '/favicon.ico') { res.writeHead(204); return res.end() }
        if (route === '/') {
          res.setHeader('Content-Type', 'text/html; charset=utf-8')
          return res.end(html.replace('</body>', `<script type="module">(${readHistory})(${width < 500})</script></body>`))
        }
        if (/^\/assets\/[\w.-]+\.(css|js)$/.test(route)) {
          res.setHeader('Content-Type', route.endsWith('.js') ? 'text/javascript' : 'text/css')
          return res.end(await readFile(join(dist, route.slice(1))))
        }
        res.setHeader('Content-Type', 'application/json')
        if (route === '/conversations/c/ask/latest') return res.end(JSON.stringify({
          id: 'turn-' + (racing ? 2 : 1), status: 'completed', user_seq: racing ? 206 : 1,
          assistant_seq: racing ? 207 : 2, input_revision: 1,
        }))
        if (route === '/conversations/c/message-window') {
          const cursor = url.searchParams.get('before')
          if (racing) {
            const page = history.slice(-40)
            if (raceReads++ === 0) {
              history.push({seq: 206, role: 'user', blocks: [{type: 'text', markdown: '打开会话时发出的提问'}]},
                           {seq: 207, role: 'assistant', blocks: [{type: 'text', markdown: '刚完成的回复'}]})
            }
            return res.end(JSON.stringify({messages: page, has_older: true}))
          }
          cursors.push(cursor)
          assert.equal(url.searchParams.get('limit'), '40')
          if (cursors.length === 2) {
            res.statusCode = 503
            return res.end(JSON.stringify({ error: { message: '较早消息暂不可用' } }))
          }
          const previous = cursor === null ? history : history.filter(m => m.seq < Number(cursor))
          return res.end(JSON.stringify({ messages: previous.slice(-40), has_older: previous.length > 40 }))
        }
        if (Object.hasOwn(routes, route)) return res.end(JSON.stringify(routes[route]))
        if (route === '/test/next-round') racing = true
        else if (route === '/test/pass') done.resolve()
        else if (route === '/test/fail') {
          let reason = ''
          for await (const chunk of req) reason += chunk
          done.reject(Error(reason))
        } else throw Error('Unexpected request ' + route)
        res.end()
      } catch (error) { done.reject(error); res.end() }
    })
    await verifyBrowser(server, width, done)
    assert.equal(raceReads, 2)
    assert.deepEqual(cursors, [null, '166', '166', '126', '86', '46', '6'])
  })
}
