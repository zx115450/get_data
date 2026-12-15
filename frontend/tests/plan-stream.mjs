// Run after npm run build: node --test tests/plan-stream.mjs
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { join } from 'node:path'
import test from 'node:test'
import { dist, verifyBrowser } from './browser.mjs'

async function exercise() {
  const wait = async predicate => {
    for (let i = 0; i < 140; i++) {
      if (predicate()) return
      await new Promise(resolve => setTimeout(resolve, 50))
    }
    throw Error('The expected planning view did not appear')
  }
  try {
    for (let rows = 0; rows <= 4; rows++) {
      await fetch('/test/draft/' + rows)
      await wait(() => document.querySelector('.draft-progress')?.textContent.includes('24 组') &&
        document.querySelectorAll('.draft-progress dd').length === rows)
    }
    await fetch('/test/approval')
    await wait(() => !document.querySelector('.draft-progress') && document.body.textContent.includes('核对最终方案'))
    await fetch('/test/pass')
  } catch (cause) {
    await fetch('/test/fail', { method: 'POST', body: String(cause) })
  }
}

test('renders five streamed allocations and reads the authoritative approval once', async () => {
  const bundle = process.env.WORKFLOW_SMOKE_DIST || dist
  const html = await readFile(join(bundle, 'index.html'), 'utf8')
  const connected = Promise.withResolvers()
  const done = Promise.withResolvers()
  const run = { id: 'r', input_revision: 1, goal: '规划 24 组', execution_mode: 'planning', status: 'RUNNING',
    stage: 'S2', version: 4, last_event_seq: 10, plan_revision: null, error_code: null }
  const attempt = { number: 3, stage: 'S2', status: 'RUNNING' }
  let planningDraft = null
  let reads = 0
  const decisions = []
  const routes = {
    '/auth/me': { id: 'u', username: '测试', role: 'user', csrf_token: 'fixture' },
    '/conversations': [{ id: 'c', title: '整数求和', problem_id: 'p' }],
    '/problems/p': { id: 'p', current_revision: 1 },
    '/problems/p/revisions/1': { number: 1, materials: { statement: '输入两个整数。', standard_source: 'print(0)', language: 'python' } },
    '/conversations/c/runs': [run], '/conversations/c/messages': [], '/conversations/c/ask/latest': null,
  }
  const rows = [{ category: 'boundary', count: 3 }, { category: 'small', count: 4 },
    { category: 'random', count: 7 }, { category: 'stress', count: 10 }]
  const server = createServer(async (req, res) => {
    try {
      const path = new URL(req.url, 'http://localhost').pathname.replace(/^\/api\/v1/, '')
      if (path === '/') {
        res.setHeader('content-type', 'text/html; charset=utf-8')
        return res.end(html.replace('</body>', '<script type="module">(' + exercise + ')()</script></body>'))
      }
      if (/^\/assets\/[\w.-]+\.(js|css)$/.test(path)) {
        res.setHeader('content-type', path.endsWith('.css') ? 'text/css' : 'text/javascript')
        return res.end(await readFile(join(bundle, path.slice(1))))
      }
      if (path === '/runs/r/workflow') {
        reads++
        return res.end(JSON.stringify({ run, steps: [], attempts: [attempt], decisions, plans: [], planning_usage: null,
          planning_draft: planningDraft }))
      }
      if (path === '/runs/r/events/stream') {
        res.writeHead(200, { 'content-type': 'text/event-stream' })
        res.write(': connected\n\n')
        connected.resolve(res)
        return
      }
      if (Object.hasOwn(routes, path)) return res.end(JSON.stringify(routes[path]))
      if (path.startsWith('/test/draft/') || path === '/test/approval') {
        const stream = await connected.promise
        const send = (kind, extra, duplicate = false) => {
          const event = { run_id: 'r', seq: ++run.last_event_seq, run_version: run.version, kind,
            payload: { status: run.status, stage: run.stage, ...extra } }
          const frame = 'event: run_event\ndata: ' + JSON.stringify(event) + '\n\n'
          stream.write(frame)
          if (duplicate) stream.write(frame)
        }
        if (path === '/test/approval') {
          run.version++
          run.status = 'WAITING_USER'
          attempt.status = 'COMPLETED'
          planningDraft = null
          decisions.push({ id: 'd', fingerprint: 'fixture', stage: 'S2', status: 'PENDING', card: {
            kind: 'approval', title: '核对最终方案', summary: { details: ['给出 24 组数据。'], plan: null }, next_stage: null,
          } })
          send('run.state_changed', {})
          send('stage.completed', { attempt_no: 3 })
          send('decision.created', { decision_id: 'd' })
        } else {
          planningDraft = { total_files: 24, allocations: rows.slice(0, Number(path.split('/').at(-1))) }
          send('planning.draft', { attempt_no: 3, planning_draft: planningDraft }, true)
        }
        return res.end()
      }
      if (path === '/test/pass') done.resolve()
      else if (path === '/test/fail') {
        let reason = ''
        for await (const chunk of req) reason += chunk
        done.reject(Error(reason))
      } else res.writeHead(404)
      res.end()
    } catch (cause) { done.reject(cause); res.end() }
  })
  await verifyBrowser(server, 1280, done)
  assert.equal(reads, 2, 'workflow GETs for initial load, five drafts, duplicate delivery, and the approval burst')
})
