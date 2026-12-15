import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const vite = await createServer({ root: fileURLToPath(new URL('../', import.meta.url)), configFile: false,
  optimizeDeps: { noDiscovery: true, include: [] },
  server: { middlewareMode: true, hmr: false, watch: null } })
const { createRunFeed } = await vite.ssrLoadModule('/src/runFeed.ts')
await vite.close()
const settle = () => new Promise(resolve => setImmediate(resolve))

function snapshot(seq, status = 'RUNNING') {
  return { run: { id: 'r', stage: 'S2', execution_mode: 'planning', version: 3, last_event_seq: seq, status },
    attempts: [{ number: 2, stage: 'S2', status }], planning_draft: null, decisions: [], plans: [], steps: [] }
}

function draftEvent(seq, attempt = 2) {
  return { seq, run_id: 'r', run_version: 3, kind: 'planning.draft', payload: {
    stage: 'S2', status: 'RUNNING', attempt_no: attempt,
    planning_draft: { total_files: 20, allocations: [{ category: 'small', count: 3 }] },
  } }
}

function setup(t) {
  t.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
  const views = [], reads = [], streams = [], errors = [], status = []
  const oldSource = globalThis.EventSource
  globalThis.EventSource = class extends EventTarget {
    static CLOSED = 2
    constructor(url) { super(); this.url = url; streams.push(this) }
    close() { this.readyState = 2 }
    emit(type, data) { this.dispatchEvent(new MessageEvent(type, { data: JSON.stringify(data) })) }
  }
  const feed = createRunFeed({ id: 'r', show: value => views.push(value), error: e => errors.push(e),
    connection: label => status.push(label), read(signal) {
      const request = Promise.withResolvers()
      reads.push({ ...request, signal })
      return request.promise
    } })
  t.after(() => { feed.close(); globalThis.EventSource = oldSource })
  return { feed, views, reads, streams, errors, status }
}

test('stale in-flight reads cannot undo a draft and a state burst requires at most one trailing read', async t => {
  const { feed, views, reads, streams } = setup(t)
  const first = feed.refresh()
  reads[0].resolve(snapshot(1))
  await first
  const source = streams[0]
  const poll = feed.refresh()
  source.emit('run_event', draftEvent(2))
  reads[1].resolve(snapshot(1))
  await poll
  assert.equal(views.at(-1).run.last_event_seq, 2)
  assert.equal(views.at(-1).planning_draft.allocations[0].count, 3)
  const state = seq => source.emit('run_event', { run_id: 'r', seq, kind: 'run.state_changed' })
  state(3)
  t.mock.timers.tick(20)
  assert.equal(reads.length, 3)
  state(4)
  state(5)
  state(5)
  assert.equal(reads.length, 3)
  assert.equal(reads[2].signal.aborted, false)
  const submitted = feed.afterWrite(5)
  reads[2].resolve(snapshot(3))
  await settle()
  assert.equal(reads.length, 4)
  reads[3].resolve(snapshot(5, 'WAITING_USER'))
  await submitted
  await feed.afterWrite(5)
  assert.equal(views.at(-1).run.status, 'WAITING_USER')
  assert.equal(views.at(-1).planning_draft, null)
  source.emit('run_event', draftEvent(5))
  t.mock.timers.tick(20)
  assert.equal(reads.length, 4)
})

test('ignores other runs, recovers gaps and unknown attempts, and reopens from a reset cursor', async t => {
  const { feed, views, reads, streams } = setup(t)
  const first = feed.refresh()
  reads[0].resolve(snapshot(10))
  await first
  const source = streams[0]
  source.emit('run_event', { ...draftEvent(11), run_id: 'other' })
  t.mock.timers.tick(20)
  assert.equal(reads.length, 1)
  source.emit('run_event', draftEvent(11, 7))
  source.emit('run_event', draftEvent(13))
  t.mock.timers.tick(20)
  assert.equal(views.at(-1).planning_draft, null)
  assert.equal(reads.length, 2)
  source.emit('snapshot_required', { run_id: 'r', after: 3 })
  reads[1].resolve(snapshot(13))
  await settle()
  assert.equal(views.at(-1).run.last_event_seq, 10)
  reads[2].resolve(snapshot(3))
  await settle()
  assert.match(streams[1].url, /after=3$/)
  source.emit('run_event', draftEvent(14))
  assert.equal(views.at(-1).run.last_event_seq, 3)
  streams[1].emit('run_event', draftEvent(4))
  assert.equal(views.at(-1).run.last_event_seq, 4)
  const late = feed.refresh()
  feed.close()
  reads[3].resolve(snapshot(30, 'FAILED'))
  await late
  assert.equal(reads[3].signal.aborted, true)
  assert.equal(views.at(-1).run.last_event_seq, 4)
})

test('retries an initial read, polls once while disconnected, and stops on reconnect and completion', async t => {
  const { feed, views, reads, streams, status, errors } = setup(t)
  const first = feed.refresh()
  reads[0].reject(Error('temporary network error'))
  await first
  assert.equal(errors.length, 1)
  assert.equal(status.at(-1), '定时刷新')
  t.mock.timers.tick(5000)
  reads[1].resolve(snapshot(3))
  await settle()
  const source = streams[0]
  source.onopen()
  assert.equal(status.at(-1), '实时更新')
  t.mock.timers.tick(11000)
  assert.equal(reads.length, 2)
  source.onerror()
  t.mock.timers.tick(5000)
  t.mock.timers.tick(15000)
  assert.equal(reads.length, 3)
  source.onopen()
  reads[2].resolve(snapshot(4))
  await settle()
  t.mock.timers.tick(10000)
  assert.equal(reads.length, 3)
  source.close()
  source.onerror()
  t.mock.timers.tick(5000)
  reads[3].resolve(snapshot(8, 'PLAN_READY'))
  await settle()
  assert.equal(views.at(-1).run.status, 'PLAN_READY')
  assert.equal(status.at(-1), '')
  t.mock.timers.tick(20000)
  assert.equal(reads.length, 4)
  assert.equal(streams.length, 1)
})
