import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { join } from 'node:path'
import test from 'node:test'
import { dist, verifyBrowser } from './browser.mjs'

async function exercise(mobile) {
  const q = selector => document.querySelector(selector)
  async function wait(check) {
    for (let i = 0; i < 160; i++) {
      const value = check()
      if (value) return value
      await new Promise(resolve => setTimeout(resolve, 40))
    }
    throw Error('Missing: ' + check.toString())
  }
  const click = async (name, root = document) => (await wait(() => [...root.querySelectorAll('button')]
    .find(el => el.textContent.trim() === name && !el.disabled && el.getBoundingClientRect().width))).click()
  const toggle = (root, selector = ':scope > summary') => root.querySelector(selector).click()
  const check = (ok, msg) => { if (!ok) throw Error(msg) }
  try {
    await wait(() => q('.materials-reader') && q('.live-reply .error'))
    if (mobile) await click('对话')
    const history = q('[data-seq="2"] .trace-panel')
    check(q('[data-seq="2"] .model-receipt') && !history.open, 'History should offer both collapsed reports')
    await fetch('/test/no-reads')
    toggle(history)
    const model = await wait(() => history.querySelector('li > ul > li > ul > li'))
    check(model.querySelector('strong').textContent === '模型调用' && model.innerText.includes('1.25 秒'), 'Wrong model span parent or duration')
    check(history.innerText.includes('已完成') && history.innerText.includes('耗时未记录'), 'Historical status or unknown duration missing')
    toggle(model, '.span-attributes summary')
    check(model.innerText.includes('总 Token') && model.innerText.includes('45'), 'Missing recorded token count')
    const failed = q('.live-reply .trace-panel')
    check(failed?.open, 'Live reply should show the call chain')
    await wait(() => failed.querySelector('.span-line .error')?.innerText === '失败')
    if (mobile) await click('对话')
    const trace = await wait(() => q('.run-panel .trace-panel'))
    const artifacts = q('.artifact-panel')
    check(!trace.open && !artifacts.open, 'Run diagnostics were opened without a request')
    await fetch('/test/no-run-reads')
    toggle(trace)
    await wait(() => trace.innerText.includes('用户审批'))
    const origin = await wait(() => trace.querySelector('.source-ask'))
    check(!origin.open && origin.innerText.includes('回看来源 Ask 回复 #2'), 'No explicit cross-trace entry')
    toggle(origin)
    await wait(() => origin.innerText.includes('以前的答复') && origin.innerText.includes('模型调用'))
    check(origin.innerText.includes('d'.repeat(32)), 'Wrong Ask trace')
    toggle(artifacts)
    await wait(() => artifacts.querySelectorAll('li').length === 2)
    check(artifacts.innerText.includes('已批准方案 V3') && artifacts.innerText.includes('尚未归档'), 'Wrong artifact revision or storage')
    if (!mobile) await click('归档本版制品', artifacts)
    await wait(() => artifacts.innerText.includes('已排队，等待归档'))
    await wait(() => artifacts.innerText.includes('正在归档并校验文件'))
    await wait(() => artifacts.innerText.includes('已归档至 PostgreSQL') && artifacts.innerText.includes('已归档至 MinIO') && trace.innerText.includes('归档制品'))
    for (const file of artifacts.querySelectorAll('li')) {
      const link = file.querySelector('a[download]')
      const response = await fetch(link.href)
      check(response.ok && link.download === link.textContent && link.origin === location.origin, 'Artifact link or filename changed')
      const bytes = await response.arrayBuffer()
      const sha = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), b => b.toString(16).padStart(2, '0')).join('')
      check(file.querySelector('code').innerText === sha && file.innerText.includes(bytes.byteLength + ' 字节'), 'Digest or byte count differs from download')
    }
    check(document.documentElement.scrollWidth <= innerWidth, 'Trace or SHA-256 overflows viewport')
    const select = q('.run-panel select')
    select.value = 'old'
    select.dispatchEvent(new Event('change', { bubbles: true }))
    await wait(() => q('.run-goal')?.innerText === '历史任务')
    check(!q('.artifact-panel') && !q('.run-panel .trace-panel').open && !q('.run-panel .span-list'), 'Switched run retained the previous catalog or trace')
    toggle(q('.run-panel .trace-panel'))
    await wait(() => q('.run-panel .trace-panel [role=alert]')?.innerText.includes('暂无可读取的调用链'))
    await fetch('/test/pass')
  } catch (cause) { await fetch('/test/fail', { method: 'POST', body: cause.message }) }
}

for (const width of [1280, 390]) {
  test(`Owner trace hierarchy and approved artifact catalog at ${width}px`, { timeout: 50000 }, async () => {
    const done = Promise.withResolvers()
    const html = await readFile(join(dist, 'index.html'), 'utf8')
    let historyReads = 0, replyReads = 0, failedReads = 0, runReads = 0, catalogReads = 0, archived = false
    let queued = width < 500, statusReads = 0, submissions = 0
    const job = status => ({ id: 'job', plan_revision: 3, attempt: 1, status, error_code: null })
    const run = { id: 'r', stage: 'S3', status: 'PLAN_READY', execution_mode: 'planning', goal: '审阅完成', input_revision: 1, version: 4, last_event_seq: 9 }
    const old = { ...run, id: 'old', goal: '历史任务', execution_mode: 'record_only', status: 'FAILED' }
    const messages = ['第一轮提问', '以前的答复', '第二轮提问'].map((markdown, n) => ({ seq: n + 1, role: n === 1 ? 'assistant' : 'user', blocks: [{ type: 'text', markdown }] }))
    const routes = {
      '/auth/me': { id: 'u', role: 'user', username: 'alice', csrf_token: 'actor-token' },
      '/conversations': [{ id: 'c', problem_id: 'p', title: '图' }], '/problems/p': { id: 'p', title: '图', current_revision: 1 },
      '/problems/p/revisions/1': { number: 1, materials: { statement: '求可达性', language: 'python' } },
      '/conversations/c/message-window': { messages, has_older: false }, '/conversations/c/runs': [run, old],
      '/conversations/c/ask/latest': { id: 'failed', status: 'failed', user_seq: 3, assistant_seq: null, input_revision: 1 },
      '/planning-config': { id: 1, model: 'fixture', destination: 'fixture' },
    }
    const files = new Map([['range.json', Buffer.from('{"n":3}')], ['generation-kit.zip', Buffer.from('PK-example-bytes')]])
    function catalog() {
      return { run_id: 'r', plan_revision: 3, archive_job: queued ? job(archived ? 'succeeded' : 'queued') : null,
        items: [...files].map(([kind, file]) => ({
        kind, filename: kind, media_type: 'application/octet-stream', size_bytes: file.length, sha256: createHash('sha256').update(file).digest('hex'),
        backend: archived ? (kind === 'range.json' ? 'postgres' : 'minio') : 'on_demand', created_at: null, download_path: '/api/v1/runs/r/' + kind,
      })) }
    }
    function span(id, parent, name, status, source, attributes = {}) {
      return { span_id: id.repeat(16), parent_span_id: parent && parent.repeat(16), name, status, source, attributes,
        started_at: '2026-02-01T09:00:00.250Z', ended_at: id === 'a' ? null : '2026-02-01T09:00:01.500Z' }
    }
    const server = createServer(async (req, res) => {
      const p = new URL(req.url, 'http://localhost').pathname.replace(/^\/api\/v1/, '')
      const json = obj => res.end(JSON.stringify(obj))
      try {
        if (p === '/') { res.setHeader('Content-Type', 'text/html; charset=utf-8'); return res.end(html.replace('</body>', `<script type="module">(${exercise})(${width < 500})</script></body>`)) }
        if (/^\/assets\/[\w.-]+\.(css|js)$/.test(p)) {
          res.setHeader('Content-Type', p.endsWith('.js') ? 'text/javascript' : 'text/css')
          return res.end(await readFile(join(dist, p.slice(1))))
        }
        if (p === '/test/pass') { done.resolve(); return res.end() }
        if (p === '/test/fail') { let reason = ''; for await (const c of req) reason += c; done.reject(Error(reason)); return res.end() }
        if (p === '/test/no-reads') { assert.deepEqual([historyReads, runReads, catalogReads], [0, 0, 0]); return res.end() }
        if (p === '/test/no-run-reads') { assert.deepEqual([runReads, catalogReads], [0, 0]); return res.end() }
        if (p === '/conversations/c/messages') {
          assert.equal(new URL(req.url, 'http://localhost').search, '?after=1&limit=1')
          replyReads++
          return json([messages[1]])
        }
        if (p === '/conversations/c/ask/failed/stream') {
          res.writeHead(200, { 'Content-Type': 'text/event-stream' })
          return res.end('event: failed\ndata: {"message":"本轮失败","code":"FIXTURE_ERROR"}\n\n')
        }
        if (p === '/runs/r/workflow' || p === '/runs/old/workflow') {
          return json({ run: p.includes('/old') ? old : run, steps: [], attempts: [], decisions: [], planning_usage: null,
            plans: p.includes('/old') ? [] : [{ number: 3, plan: { total_files: 20, allocations: [{ category: 'random', count: 20 }], comparison: 'strict' } }] })
        }
        if (p.endsWith('/trace') && !p.includes('/old')) {
          const isRun = p === '/runs/r/trace', failed = p === '/conversations/c/ask/failed/trace'
          if (isRun) runReads++
          else if (failed) failedReads++
          else { assert.equal(p, '/conversations/c/messages/2/trace'); historyReads++ }
          const status = failed ? 'failed' : 'completed'
          const spans = [span('a', null, isRun ? 'run' : 'ask', status, 'api',
            isRun ? { source_ask_seq: 2, source_ask_trace_id: 'd'.repeat(32) } : {})]
          if (isRun) { spans.push(span('b', 'a', 'user.approval', 'APPROVED', 'user')); if (archived) spans.push(span('c', 'a', 'artifact.archive', 'OK', 'artifact')) }
          else if (!failed) spans.unshift(span('c', 'b', 'model.call', 'RETURNED', 'model', { total_tokens: 45 }), span('b', 'a', 'ask.worker', 'completed', 'worker'))
          return json({ trace_id: (isRun ? 'a' : 'd').repeat(32), kind: isRun ? 'run' : 'ask', request_id: null, status, spans })
        }
        if (p === '/runs/r/artifacts') { catalogReads++; return json(catalog()) }
        if (p === '/runs/r/artifacts/archive') {
          assert.equal(req.method, 'POST'); assert.equal(req.headers['x-csrf-token'], 'actor-token'); assert.ok(req.headers['idempotency-key'])
          let raw = ''; for await (const c of req) raw += c
          assert.deepEqual(JSON.parse(raw), { plan_revision: 3 }); queued = true; submissions++
          res.statusCode = 202; return json(job('queued'))
        }
        if (p === '/runs/r/artifacts/archive/job') {
          assert.ok(queued); statusReads++
          archived = statusReads >= 2
          return json(job(archived ? 'succeeded' : 'running'))
        }
        for (const [kind, bytes] of files) if (p === '/runs/r/' + kind) return res.end(bytes)
        if (Object.hasOwn(routes, p)) return json(routes[p])
        res.writeHead(404); return json({ error: { code: 'NOT_FOUND', message: '未找到' } })
      } catch (error) { done.reject(error); res.end() }
    })
    await verifyBrowser(server, width, done)
    assert.deepEqual([historyReads, replyReads, failedReads, runReads, catalogReads, archived], [2, 1, 1, 2, 2, true])
    assert.equal(submissions, width < 500 ? 0 : 1)
  })
}
