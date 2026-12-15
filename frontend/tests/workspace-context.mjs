import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { join } from 'node:path'
import test from 'node:test'
import { dist, verifyBrowser } from './browser.mjs'

async function exercise(mobile, historyOnly) {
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
  const edit = (field, text) => { field.value = text; field.dispatchEvent(new Event('input', { bubbles: true })) }
  const pane = async name => { if (mobile) await click(name) }
  const control = suffix => fetch('/test/' + suffix, { method: 'POST' })
  const consent = () => q('.ask-consent input')
  const attach = () => q('.ask-scope .scope-choice:nth-of-type(2) input')
  const history = () => q('.ask-scope .scope-choice:first-of-type input')
  const noteText = () => q('.workspace-note textarea')
  const openNote = async () => {
    await pane('工作区')
    await click('工作区上下文')
    await wait(() => noteText() && !noteText().disabled)
  }
  const pick = async name => {
    q('.workspace-picker .el-select__wrapper').click()
    const option = await wait(() => [...document.querySelectorAll('.el-select-dropdown__item')].find(item => {
      const text = item.textContent.trim()
      return (text === name || text.startsWith(name + ' · ')) && item.getBoundingClientRect().width
    }))
    option.click()
    await wait(() => {
      const heading = q('#problem-heading').textContent
      return (heading === name || heading.startsWith(name + ' · ')) && q('.materials-reader')
    })
  }
  try {
    await wait(() => q('.materials-reader') && consent())
    await control('no-background-read')
    if (historyOnly) {
      await pane('工作区')
      await click('编辑资料')
      await click('保存新版本')
      await wait(() => q('.problem-header .version-label')?.textContent.includes('V2'))
      await openNote()
      if (noteText().value) throw Error('New revision inherited the previous note')
      q('.earlier-note summary').click()
      await control('no-old-reads')
      edit(noteText(), '本版草稿')
      await click('读取旧版便笺')
      await wait(() => q('.earlier-note [role=alert]')?.textContent.includes('暂时无法读取旧版便笺'))
      await click('读取旧版便笺')
      await wait(() => q('.earlier-content strong')?.textContent === '资料 V1 · 便笺 V7')
      if (noteText().value !== '本版草稿') throw Error('Viewing an old note replaced the current draft')
      edit(noteText(), '🙂'.repeat(2399))
      await wait(() => q('.earlier-content .error')?.textContent.includes('2400'))
      if (button('追加到当前编辑框')) throw Error('Allowed an oversized copy')
      edit(noteText(), '本版草稿')
      await click('追加到当前编辑框')
      await wait(() => noteText().value === '本版草稿\n旧版范围 🧪' && !button('追加到当前编辑框'))
      await control('second-still-unsaved')
      await click('保存便笺')
      await wait(() => q('.workspace-note').textContent.includes('便笺已保存'))
      await click('编辑资料')
      await click('保存新版本')
      await wait(() => q('.problem-header .version-label')?.textContent.includes('V3'))
      await openNote()
      if (noteText().value) throw Error('Saved copy carried forward to the next revision')
      q('.earlier-note summary').click()
      const source = q('.earlier-note input')
      edit(source, '1')
      await control('hold-oldest')
      await click('读取旧版便笺')
      await control('oldest-started')
      edit(source, '2')
      await click('读取旧版便笺')
      await wait(() => q('.earlier-content strong')?.textContent === '资料 V2 · 便笺 V1')
      await control('release-oldest')
      if (!q('.earlier-content p').textContent.includes('本版草稿') || noteText().value) throw Error('Superseded historical load changed the visible note')
      await control('pass')
      return
    }
    await openNote()
    edit(noteText(), '🧪'.repeat(2401))
    await wait(() => q('.workspace-note').textContent.includes('2401 / 2400'))
    if (button('保存便笺')) throw Error('Allowed 2401 Unicode code points')
    edit(noteText(), '🧪'.repeat(2400))
    await wait(() => button('保存便笺'))
    edit(noteText(), '保留最小规模')
    await click('保存便笺')
    await wait(() => q('.workspace-note').textContent.includes('便笺 V1'))
    edit(noteText(), '我的边界要求')
    await control('other-edit')
    await click('保存便笺')
    await wait(() => q('.workspace-note .error')?.textContent.includes('保存冲突'))
    await click('读取最新版本')
    await wait(() => q('.workspace-note .context-snapshot')?.textContent.includes('其他编辑者的要求'))
    if (noteText().value !== '我的边界要求') throw Error('Conflict discarded local edits')
    edit(noteText(), '我的边界要求和其他要求')
    await click('保存便笺')
    await wait(() => q('.workspace-note').textContent.includes('便笺 V3'))

    await pane('对话')
    q('.ask-scope summary').click()
    await wait(() => q('.ask-scope .context-snapshot')?.innerText.includes('我的边界要求和其他要求'))
    if (attach().checked || !history().checked) throw Error('Wrong initial sending scope')
    edit(q('.chat-composer textarea'), '讨论范围')
    consent().click()
    await wait(() => button('发送提问'))
    history().click()
    await wait(() => !consent().checked)
    attach().click()
    await wait(() => q('.ask-scope summary').innerText.includes('便笺 V3'))
    consent().click()
    await control('other-edit')
    await click('发送提问')
    await wait(() => q('.ask-scope .context-snapshot')?.innerText.includes('便笺 V4'))
    if (q('.chat-composer textarea').value !== '讨论范围' || attach().checked || consent().checked) throw Error('Stale note was silently reused')
    attach().click()
    await wait(() => q('.ask-scope summary').innerText.includes('便笺 V4'))
    await click('预览本轮上下文')
    await wait(() => q('.context-contents')?.textContent.includes('0 轮历史问答'))
    await click('收起预览')
    consent().click()
    await click('发送提问')
    await wait(() => q('.chat-composer .error')?.textContent.includes('提交结果待确认'))
    if (q('.chat-composer textarea').value !== '讨论范围') throw Error('Retry lost previewed question')
    consent().click()
    await click('发送提问')
    await wait(() => q('.assistant .chat-bubble')?.textContent.includes('已收到范围'))
    if (attach().checked || !history().checked || consent().checked) throw Error('Next question inherited a nondefault scope')
    edit(q('.chat-composer textarea'), '默认讨论')
    await click('预览本轮上下文')
    await wait(() => q('.context-contents')?.textContent.includes('未附便笺'))
    consent().click()
    await wait(() => button('发送提问'))
    edit(q('.chat-composer textarea'), '修订中的问题')
    await wait(() => !q('.context-contents') && !consent().checked)
    edit(q('.chat-composer textarea'), '默认讨论')
    await wait(() => q('.chat-composer textarea').value === '默认讨论' && !consent().checked)
    consent().click()
    await click('发送提问')
    await wait(() => document.querySelectorAll('.chat-log .assistant .chat-bubble').length === 2)

    attach().click()
    await wait(() => q('.ask-scope summary').innerText.includes('便笺 V4'))
    consent().click()
    await openNote()
    edit(noteText(), '检查两端边界')
    await click('保存便笺')
    await wait(() => q('.workspace-note').textContent.includes('便笺 V5'))
    await pane('对话')
    if (attach().checked || consent().checked) throw Error('Saving a new version retained authorization')
    await click('Plan · 规划')
    edit(q('.task-form textarea'), '覆盖空数组')
    q('.task-actions input').click()
    q('.plan-context summary').click()
    await click('加入规划目标')
    await wait(() => q('.task-form textarea').value === '覆盖空数组\n检查两端边界')
    if (q('.task-actions input').checked || button('加入规划目标')) throw Error('Plan duplicated text or reused authorization')
    edit(q('.task-form textarea'), '覆盖空数组\n检查两端边界，再补一例')
    q('.task-actions input').click()
    await openNote()
    await click('清空编辑框')
    await click('保存便笺')
    await wait(() => q('.workspace-note').textContent.includes('便笺已清空'))
    await click('编辑资料')
    await click('保存新版本')
    await wait(() => q('.problem-header .version-label')?.textContent.includes('V2'))
    await pane('对话')
    await click('Plan · 规划')
    if (q('.task-form textarea').value || q('.task-actions input').checked) throw Error('Previous revision goal or consent carried over')
    q('.task-form .context-snapshot summary').click()
    if (!q('.task-form .context-snapshot p').innerText.includes('再补一例')) throw Error('Previous draft not readable')
    await openNote()
    if (noteText().value) throw Error('New revision inherited the previous note')

    await pick('另一题')
    await click('工作区上下文')
    await wait(() => q('.workspace-note [role=status]'))
    await pick('数组')
    await openNote()
    await control('release-other-note')
    await wait(() => !noteText().disabled)
    if (noteText().value || q('.workspace-note').innerText.includes('另一题专用')) throw Error('Late note crossed scopes')
    if (innerWidth < document.documentElement.scrollWidth) throw Error('Horizontal overflow')
    await control('pass')
  } catch (error) { await fetch('/test/fail', { method: 'POST', body: error.message }) }
}

for (const width of [1280, 390]) for (const historyOnly of [false, true]) {
  const name = historyOnly ? 'Earlier workspace notes' : 'Workspace context, consent and revision isolation'
  test(`${name} at ${width}px`, { timeout: 50000 }, async () => {
    const html = await readFile(join(dist, 'index.html'), 'utf8')
    const done = Promise.withResolvers(), otherNote = Promise.withResolvers()
    const oldestStarted = Promise.withResolvers(), oldestReleased = Promise.withResolvers()
    let note = historyOnly ? { version: 7, text: '旧版范围 🧪' } : { version: 0, text: '' }
    let revision = 1, second = { version: 0, text: '' }, reads = 0, oldReads = 0, asks = 0
    let retryKey
    let holdOldest = false
    const conversations = [
      { id: 'c', problem_id: 'p', title: '数组', created_at: '2026-03-06T04:00:00.000Z' },
      { id: 'd', problem_id: 'q', title: '另一题', created_at: '2026-03-06T05:00:00.000Z' },
    ]
    const server = createServer(async (req, res) => {
      try {
        const path = new URL(req.url, 'http://localhost').pathname.replace(/^\/api\/v1/, '')
        const json = value => res.end(JSON.stringify(value))
        if (path === '/') {
          res.setHeader('Content-Type', 'text/html; charset=utf-8')
          return res.end(html.replace('</body>', `<script type="module">(${exercise})(${width < 500}, ${historyOnly})</script></body>`))
        }
        if (/^\/assets\/[\w.-]+\.(css|js)$/.test(path)) {
          res.setHeader('Content-Type', path.endsWith('.js') ? 'text/javascript' : 'text/css')
          return res.end(await readFile(join(dist, path.slice(1))))
        }
        if (path === '/test/pass') { done.resolve(); return res.end() }
        if (path === '/test/fail') { let s = ''; for await (const chunk of req) s += chunk; done.reject(Error(s)); return res.end() }
        if (path === '/test/no-background-read') { assert.equal(reads, 0); return res.end() }
        if (path === '/test/no-old-reads') { assert.equal(oldReads, 0); return res.end() }
        if (path === '/test/second-still-unsaved') { assert.equal(second.version, 0); return res.end() }
        if (path === '/test/hold-oldest') { holdOldest = true; return res.end() }
        if (path === '/test/oldest-started') { await oldestStarted.promise; return res.end() }
        if (path === '/test/release-oldest') { oldestReleased.resolve(); return res.end() }
        if (path === '/test/other-edit') { note = { version: note.version + 1, text: '其他编辑者的要求' }; return res.end() }
        if (path === '/test/release-other-note') { otherNote.resolve(); return res.end() }
        if (path === '/auth/me') return json({ id: 'u', role: 'user', username: 'author', csrf_token: 'token' })
        if (path === '/conversations') return json(conversations)
        if (path === '/planning-config') return json({ id: 1, model: 'fixture', destination: 'local', data_scope: ['题面'], scope_version: 'v1' })
        if (/^\/problems\/[pq]$/.test(path)) return json({ id: path.slice(-1), current_revision: path.endsWith('/p') ? revision : 1 })
        if (/^\/problems\/[pq]\/revisions\/\d+$/.test(path)) return json({ number: Number(path.slice(-1)), materials: { statement: '求和', language: 'python', standard_source: 'print(0)' } })
        if (path.endsWith('/runs')) return json([])
        if (path.endsWith('/message-window')) return json({ messages: [], has_older: false })
        if (path.endsWith('/ask/latest')) return json(null)
        if (path.endsWith('/stream')) {
          res.setHeader('Content-Type', 'text/event-stream')
          return res.end('event: done\ndata: ' + JSON.stringify({ message: { seq: asks * 2, role: 'assistant', blocks: [{ type: 'text', markdown: '已收到范围' }] } }) + '\n\n')
        }
        if (path.endsWith('/context') && req.method === 'GET') {
          reads++
          if (path.includes('/d/')) { await otherNote.promise; return json({ version: 1, text: '另一题专用' }) }
          const n = Number(path.split('/').at(-2))
          if (n < revision) {
            oldReads++
            if (oldReads === 1) { res.writeHead(503); return json({error: {message: '暂时无法读取旧版便笺'}}) }
            if (holdOldest && n === 1) { oldestStarted.resolve(); await oldestReleased.promise }
          }
          return json(n === 1 ? note : n === 2 ? second : { version: 0, text: '' })
        }
        if (req.method === 'POST') {
          assert.equal(req.headers['x-csrf-token'], 'token')
          let raw = ''
          for await (const chunk of req) raw += chunk
          const body = JSON.parse(raw)
          if (path.endsWith('/ask/context-preview')) {
            assert.equal(req.headers['idempotency-key'], undefined)
            return json({ input_revision: 1, materials: { statement: '求和', input_description: '', output_description: '' },
              workspace_context_version: body.workspace_context_version, workspace_context: body.workspace_context_version ? note.text : null,
              history: [], question: body.text, used_bytes: 4096, budget_bytes: 65536, preview_digest: 'b'.repeat(64) })
          }
          assert.ok(req.headers['idempotency-key'])
          if (path === '/conversations/c/revisions/1/context') {
            if (body.expected_version !== note.version) { res.writeHead(409); return json({ error: { code: 'VERSION_CONFLICT', message: '版本冲突' } }) }
            note = { version: note.version + 1, text: body.text }
            return json(note)
          }
          if (path === '/conversations/c/revisions/2/context') {
            assert.equal(body.expected_version, second.version)
            second = { version: second.version + 1, text: body.text }
            return json(second)
          }
          if (path === '/problems/p/revisions') { revision++; return json({ number: revision }) }
          assert.equal(path, '/conversations/c/ask')
          if (body.text === '讨论范围') {
            assert.equal(body.include_history, false)
            if (body.workspace_context_version !== note.version) {
              res.writeHead(409); return json({ error: { code: 'WORKSPACE_CONTEXT_CHANGED', message: '请重新确认便笺。' } })
            }
            assert.equal(body.workspace_context_version, 4)
            assert.equal(body.preview_digest, 'b'.repeat(64))
            if (!retryKey) {
              retryKey = req.headers['idempotency-key']
              res.writeHead(503)
              return json({ error: { code: 'TEST_UNCERTAIN', message: '提交结果待确认' } })
            }
            assert.equal(req.headers['idempotency-key'], retryKey)
          } else {
            assert.equal(body.text, '默认讨论')
            assert.ok(!Object.hasOwn(body, 'preview_digest'))
            assert.ok(!Object.hasOwn(body, 'workspace_context_version') && !Object.hasOwn(body, 'include_history'))
          }
          assert.equal(body.acknowledge_external_model, true)
          return json({ id: 'ask' + ++asks, status: 'queued', user_seq: asks * 2 - 1, assistant_seq: null, input_revision: 1 })
        }
        res.writeHead(404); res.end()
      } catch (error) { done.reject(error); res.end() }
    })
    await verifyBrowser(server, width, done)
    if (historyOnly) assert.deepEqual([asks, revision, second], [0, 3, { version: 1, text: '本版草稿\n旧版范围 🧪' }])
    else assert.deepEqual([asks, revision, note], [2, 2, { version: 6, text: '' }])
  })
}
