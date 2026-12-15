// After npm run build: CHROME_BIN=/path/to/chrome node --test tests/ask-smoke.mjs
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { join } from 'node:path'
import test from 'node:test'
import { dist, verifyBrowser } from './browser.mjs'

// Run inside the built app. Network handshakes ensure we inspect partial text
// before finalization and before/after reconnect, independent of timer speed.
async function exercise(mobile) {
  const wait = async predicate => {
    for (let i = 0; i < 250; i++) {
      const value = predicate()
      if (value) return value
      await new Promise(resolve => setTimeout(resolve, 40))
    }
    throw Error('Timed out: ' + predicate.toString())
  }
  const q = sel => document.querySelector(sel)
  const button = label => [...document.querySelectorAll('button')].find(b => b.textContent.trim() === label && !b.disabled)
  const replyFor = text => [...document.querySelectorAll('.assistant')].find(el => el.querySelector('.chat-bubble > p')?.textContent === text)
  const post = endpoint => fetch('/test/' + endpoint, { method: 'POST' })
  const edit = (input, text) => {
    input.value = text
    input.dispatchEvent(new Event('input', { bubbles: true }))
  }
  const chooseDirection = label => [...document.querySelectorAll('.ask-choices label')].find(el => el.innerText.trim() === label)?.click()
  try {
    await wait(() => q('.materials-reader') && q('.ask-consent'))
    if (mobile) {
      q('.mobile-switch button:last-child').click()
      await wait(() => q('.chat-panel').getBoundingClientRect().width > 0 && q('.main-panel').getBoundingClientRect().width === 0)
    }
    if (innerWidth < document.documentElement.scrollWidth)
      throw Error(`Horizontal overflow: ${innerWidth} / ${document.documentElement.scrollWidth}`)
    if (!mobile && q('.main-panel').getBoundingClientRect().right > q('.chat-panel').getBoundingClientRect().left)
      throw Error('Desktop columns overlap')
    const input = q('.chat-composer textarea')
    const phase = sessionStorage.getItem('phase')
    if (phase === 'updated-revision') {
      await wait(() => q('.chat-panel .version-label').innerText.includes('V2') && q('.past-choices'))
      if (q('.ask-choices') || replyFor('最小值🧪和最大值')?.querySelector('button,input')) throw Error('Previous revision choices still offer actions')
      const prior = [...document.querySelectorAll('.past-choices')].find(el => el.textContent.includes('上下界'))
      prior.querySelector('summary').click()
      if (!prior.innerText.includes('最小值和最大值')) throw Error('Previous revision choices not readable')
      replyFor('旧版文字记录').querySelector('button').click()
      await wait(() => q('.task-form textarea')?.value === '旧版文字记录')
      if (q('.adopted-source')) throw Error('Old revision was linked to a new plan')
      if (q('.task-actions input').checked) throw Error('Historical text adoption granted consent')
      edit(q('.task-form textarea'), '')
      button('Ask · 讨论').click()
      edit(input, '第二个问题')
      q('.ask-consent input[type=checkbox]').click()
      ;(await wait(() => button('发送提问'))).click()
      await wait(() => q('.chat-log .error')?.textContent.includes('测试失败'))
      if (q('.chat-log').textContent.includes('第二段第二段')) throw Error('Duplicated partial answer')
      edit(input, '请用文字回答')
      q('.ask-consent input[type=checkbox]').click()
      ;(await wait(() => button('发送提问'))).click()
      ;(await wait(() => replyFor('覆盖单个元素')?.querySelector('button:not(:disabled)'))).click()
      await wait(() => q('.task-form textarea')?.value === '覆盖单个元素')
      if (q('.task-actions input').checked) throw Error('Plain text adoption granted consent')
      if (!q('.adopted-source')) throw Error('Current plain-text Ask reply was not linked')
      q('.task-actions input').click()
      ;(await wait(() => button('创建规划任务'))).click()
      await wait(() => q('.workspace-alert')?.textContent.includes('目标草稿已保留'))
      if (q('.task-form textarea').value !== '覆盖单个元素' || q('.adopted-source') || q('.task-actions input').checked)
        throw Error('Rejected source lost goal or retried without fresh consent')
      await post('pass')
      return
    }
    if (!phase) {
      await wait(() => button('按规模讨论'))
      if (!q('.chat-log [data-seq="3"]')?.textContent.includes('讨论边界')) throw Error('Latest turn appeared without its question')
      if (!q('.chat-log').innerText.includes('旧版文字记录')) throw Error('Legacy text missing')
      const receipt = q('.chat-log [data-seq="2"] .model-receipt')
      if (!receipt || receipt.open || receipt.querySelector('summary').innerText !== '模型与知识来源') throw Error('Missing collapsed historical receipt')
      await post('no-receipt-reads')
      receipt.querySelector('summary').click()
      const source = await wait(() => receipt.querySelector('a'))
      const reference = 'graphs/reachability@0123456789ab'
      if (!receipt.innerText.includes('historical-model · 配置 V7') || !receipt.innerText.includes('提示词版本 ' + 'a'.repeat(12)) ||
        source.textContent !== reference || source.getAttribute('href') !== '/api/v1/knowledge/citations/graphs/reachability/0123456789ab')
        throw Error('Historical receipt does not identify the actual model, prompt or guide')
      const cited = await fetch(source.href)
      if (!cited.ok || !(await cited.text()).includes('不连通图与孤立点')) throw Error('Historical source link does not resolve')
      receipt.querySelector('summary').click()
      await wait(() => !receipt.open)
      receipt.querySelector('summary').click()
      await wait(() => receipt.open && receipt.innerText.includes(reference))
      await post('one-receipt-read')
      receipt.querySelector('summary').click()
      replyFor('旧版文字记录').querySelector('button').click()
      await wait(() => q('.adopted-source')?.textContent.includes('#2'))
      const reusedGoal = q('.task-form textarea')
      reusedGoal.select()
      reusedGoal.dispatchEvent(new InputEvent('beforeinput', { bubbles: true, inputType: 'insertFromPaste', data: '独立目标' }))
      edit(reusedGoal, '独立目标')
      await wait(() => !q('.adopted-source'))
      edit(reusedGoal, '')
      button('Ask · 讨论').click()
      edit(input, '上次尝试保存的备注')
      ;(await wait(() => button('仅保存备注'))).click()
      await wait(() => q('.pending-message')?.innerText.includes('正在保存备注') && !input.disabled && input.value === '')
      edit(input, '下一问的草稿')
      await post('reject-note')
      await wait(() => q('.chat-composer .error')?.textContent.includes('备注保存失败'))
      if (input.value !== '下一问的草稿' || q('.pending-message')) throw Error('Draft lost on failed POST')
      q('.recovered-draft summary').click()
      edit(input, '')
      ;(await wait(() => button('取回原文'))).click()
      await wait(() => input.value === '上次尝试保存的备注')
      edit(input, '如何测试边界？')
      button('按规模讨论').click()
      await wait(() => input.value === '如何测试边界？\n优先说明规模。' && document.activeElement === input)
      if (button('按规模讨论').getAttribute('aria-pressed') !== 'true') throw Error('Selection missing')
      button('按数值讨论').click()
      await wait(() => input.value === '如何测试边界？\n优先说明数值。')
      if (button('发送提问') || q('.ask-consent input').checked) throw Error('Choice granted consent')
      edit(input, input.value + '请给出示例。')
      await post('assert-no-ask')
      q('.ask-consent input[type=checkbox]').click()
      ;(await wait(() => button('发送提问'))).click()
      await wait(() => q('.pending-message')?.innerText.includes('正在提交提问') && input.value === '')
      edit(input, '还想讨论内存上限')
      if (button('发送提问') || q('.ask-consent input').checked) throw Error('Pending turn allowed a second submit')
      const log = q('.chat-log')
      log.scrollTop = 0
      await wait(() => button('回到最新消息'))
      await post('accept-ask')
      await wait(() => q('.streaming-reply .chat-bubble')?.textContent === '最小值🧪')
      if (q('.pending-message') || input.value !== '还想讨论内存上限' || log.scrollTop > 4) throw Error('POST acknowledgment moved reader or erased draft')
      if (q('.ask-choices')) throw Error('Older choices still interactive during streaming')
      await post('disconnect')
      await post('wait-reconnect')
      if (q('.streaming-reply .chat-bubble')?.textContent !== '最小值🧪') throw Error('Reconnect erased the visible prefix')
      await post('tail')
      await wait(() => q('.streaming-reply .chat-bubble')?.textContent === '最小值🧪和最大值')
      if (log.scrollTop > 4) throw Error('Incoming text interrupted reading')
      button('回到最新消息').click()
      await wait(() => log.scrollHeight - log.scrollTop - log.clientHeight < 4)
      await post('gap')
      ;(await wait(() => button('重新连接'))).click()
      await wait(() => !q('.streaming-reply .chat-bubble'))
      await post('replay')
      await wait(() => q('.streaming-reply .chat-bubble')?.textContent === '最小值🧪和最大值')
      await post('finish')
      await wait(() => q('.ask-choices input[type=radio]'))
      if (input.value !== '还想讨论内存上限' || button('发送提问')) throw Error('Completion altered the next draft or consent')
      sessionStorage.setItem('phase', 'restored-answer')
      location.reload()
      return
    }
    await wait(() => q('.ask-choices input[type=radio]'))
    if (innerWidth < document.documentElement.scrollWidth) throw Error('Choice list overflows the viewport')
    button('Plan · 规划').click()
    edit(q('.task-form textarea'), '保留已有目标。')
    button('Ask · 讨论').click()
    if (button('采用所选方向')) throw Error('A direction was selected automatically on reload')
    chooseDirection('上下界')
    await wait(() => button('采用所选方向') && q('.selected-direction')?.innerText.includes('最小值和最大值'))
    if (!q('.ask-choices input:checked') || !input.getBoundingClientRect().width) throw Error('Selection left Ask prematurely')
    button('采用所选方向').click()
    await wait(() => q('.task-form textarea')?.value === '保留已有目标。\n最小值和最大值' && q('.task-form .notice'))
    if (document.activeElement !== q('.task-form textarea')) throw Error('Adoption did not focus the editable goal')
    if (q('.task-actions input').checked) throw Error('Adoption granted planning consent')
    if (!q('.adopted-source')?.textContent.includes('#6')) throw Error('Selected direction missing source')
    button('取消关联').click()
    await wait(() => !q('.adopted-source') && q('.task-form textarea').value.includes('最小值和最大值'))
    button('Ask · 讨论').click()
    ;(await wait(() => button('采用所选方向'))).click()
    await wait(() => q('.adopted-source')?.textContent.includes('#6'))
    edit(q('.task-form textarea'), '最小值和最大值')
    await post('assert-no-run')
    q('.task-actions input[type=checkbox]').click()
    ;(await wait(() => button('创建规划任务'))).click()
    await wait(() => q('.decision-summary')?.innerText.includes('本次提交的造数目标：最小值和最大值'))
    button('Ask · 讨论').click()
    if (!q('.ask-choices:disabled') || button('采用所选方向')) throw Error('Active run allowed a competing plan')
    q('.chat-modes button:last-child').click()
    ;(await wait(() => button('批准继续'))).click()
    await wait(() => q('.draft-progress')?.textContent.includes('30 组'))
    await post('update-plan-draft')
    await wait(() => q('.draft-progress')?.textContent.includes('边界7 组'))
    await post('complete-plan-draft')
    await wait(() => q('.decision-heading')?.textContent.includes('确认范围'))
    if (q('.draft-progress')) throw Error('Draft visible after finalization')
    const summary = q('.decision .plan-summary')
    const accept = button('接受方案')
    if (!summary?.innerText.includes('共 30 组 · 按词比较') || !accept ||
        !(summary.compareDocumentPosition(accept) & Node.DOCUMENT_POSITION_FOLLOWING))
      throw Error('Approval must display the final total and comparison above its action')
    const allocations = [...summary.querySelectorAll('dl > div')].map(row => [row.querySelector('dt').innerText, row.querySelector('dd').innerText])
    if (JSON.stringify(allocations) !== JSON.stringify([['边界', '8 组'], ['随机', '22 组']]))
      throw Error('Final allocations missing from approval: ' + JSON.stringify(allocations))
    for (const detail of summary.querySelectorAll('summary')) detail.click()
    if (!['min_n', '用户目标', '1 ≤ n ≤ 100'].every(s => summary.innerText.includes(s)))
      throw Error('Approval is missing the edge cases or their cited source')
    accept.click()
    await wait(() => q('.plan-result')?.innerText.includes('方案已审阅') && q('.plan-result')?.innerText.includes('22 组'))
    button('查看方案与下载').click()
    await wait(() => q('.plan-version')?.innerText.includes('下载本地生成工具包'))
    if (mobile) q('.mobile-switch button:last-child').click()
    button('新建规划').click()
    await wait(() => q('.task-form textarea')?.value === '' && q('.task-form .notice'))
    const goal = q('.task-form textarea')
    goal.value = '确认合法长度'
    goal.dispatchEvent(new Event('input', { bubbles: true }))
    q('.task-actions input[type=checkbox]').click()
    ;(await wait(() => button('创建规划任务'))).click()
    await wait(() => q('.plan-result')?.innerText.includes('合法长度上限是多少？'))
    button('回到 Ask 澄清').click()
    ;(await wait(() => button('采用所选方向'))).click()
    await wait(() => q('.task-form textarea')?.value === '最小值和最大值')
    await post('update-revision')
    sessionStorage.setItem('phase', 'updated-revision')
    location.reload()
  } catch (error) { await fetch('/test/fail', { method: 'POST', body: error.message }) }
}

for (const [screen, width] of [['desktop', 1280], ['mobile', 390]]) {
  test(`Ask stream, reconnect, failure and Plan on ${screen}`, { timeout: 50000 }, async () => {
    const html = await readFile(join(dist, 'index.html'), 'utf8')
    let reply, runEvents, reconnects = 0, asks = 0, runs = 0, allocated = false, draftFinished = false
    let goalApproved = false, planApproved = false
    const history = [{ seq: 1, role: 'user', blocks: [{ type: 'text', markdown: Array(24).fill('第一轮讨论').join('\n') }] },
      { seq: 2, role: 'assistant', blocks: [{ type: 'text', markdown: '旧版文字记录' }] },
      { seq: 3, role: 'user', blocks: [{ type: 'text', markdown: '讨论边界。' }] },
      { seq: 4, role: 'assistant', blocks: [{ type: 'text', markdown: '想从哪里开始？' }, { type: 'choices', purpose: 'clarify', options: [
        { label: '按规模讨论', value: '优先说明规模。' }, { label: '按数值讨论', value: '优先说明数值。' },
      ] }] }]
    const planReply = { seq: 6, role: 'assistant', blocks: [{ type: 'text', markdown: '最小值🧪和最大值' },
      { type: 'choices', purpose: 'plan', options: [
        { label: '上下界', value: '最小值和最大值' }, { label: '压力测试', value: '分别比较不同输入规模下的性能。' },
      ] }] }
    let latest = { id: 'prior', status: 'completed', user_seq: 3, assistant_seq: 4, input_revision: 1 }
    const completed = Promise.withResolvers()
    let firstWindow = true, receiptReads = 0
    const acceptAsk = Promise.withResolvers(), rejectNote = Promise.withResolvers(), reconnected = Promise.withResolvers()
    const run = { id: 'r', stage: 'S2', status: 'RUNNING', goal: '最小值和最大值', execution_mode: 'planning',
      input_revision: 1, version: 1, last_event_seq: 1 }
    const retryRun = { ...run, id: 'retry', goal: '确认合法长度' }
    const plan = { total_files: 30, comparison: 'tokens', allocations: [{ category: 'boundary', count: 8 }, { category: 'random', count: 22 }],
      machine_range: { edge_cases: ['min_n'], special_constraints: [] }, range_evidence: { n: { field: 'goal', quote: '1 ≤ n ≤ 100' } } }
    const routes = {
      '/auth/me': { id: 'u', role: 'user', username: 'author', csrf_token: 'token' },
      '/conversations': [{ id: 'c', title: '数组', problem_id: 'p' }],
      '/problems/p': { id: 'p', title: '数组', current_revision: 1 },
      '/problems/p/revisions/1': { number: 1, materials: { statement: '输出数组和。', language: 'python', standard_source: 'print(0)' } },
      '/conversations/c/messages': history, '/conversations/c/runs': [],
      '/planning-config': { id: 1, model: 'fixture', destination: 'local fixture', data_scope: ['题面'], scope_version: 'v1' },
    }
    const sse = (res, name, data, id) => res.write(`${id ? 'id: ' + id + '\n' : ''}event: ${name}\ndata: ${JSON.stringify(data)}\n\n`)
    const server = createServer(async (req, res) => {
      try {
        const route = new URL(req.url, 'http://localhost').pathname.replace(/^\/api\/v1/, '')
        if (route === '/') {
          res.setHeader('Content-Type', 'text/html; charset=utf-8')
          return res.end(html.replace('</body>', `<script type="module">(${exercise})(${screen === 'mobile'})</script></body>`))
        }
        if (/^\/assets\/[\w.-]+\.(css|js)$/.test(route)) {
          res.setHeader('Content-Type', route.endsWith('.js') ? 'text/javascript' : 'text/css')
          return res.end(await readFile(join(dist, route.slice(1))))
        }
        if (route === '/conversations/c/ask/latest') return res.end(JSON.stringify(latest))
        if (route === '/conversations/c/messages/2/trace')
          return res.end(JSON.stringify({ trace_id: 'a'.repeat(32), spans: [{ name: 'ask', parent_span_id: null, status: 'completed', attributes: { input_revision: 1 } }] }))
        if (route.endsWith('/provenance')) {
          assert.equal(route, '/conversations/c/messages/2/provenance')
          receiptReads++
          return res.end(JSON.stringify({ model: 'historical-model', config_revision: 7, prompt_revision: 'a'.repeat(64),
            knowledge_refs: ['graphs/reachability@0123456789ab'] }))
        }
        if (route === '/knowledge/citations/graphs/reachability/0123456789ab') return res.end('不连通图与孤立点')
        if (route === '/conversations/c/message-window') {
          // /ask/latest already sees the new turn while this first query still sees its previous snapshot.
          const messages = firstWindow ? history.slice(0, 2) : history
          firstWindow = false
          return res.end(JSON.stringify({ messages, has_older: false }))
        }
        if (route === '/test/no-receipt-reads') assert.equal(receiptReads, 0)
        else if (route === '/test/one-receipt-read') assert.equal(receiptReads, 1)
        else if (route === '/test/accept-ask') acceptAsk.resolve()
        else if (route === '/test/reject-note') rejectNote.resolve()
        else if (route === '/test/disconnect') reply.end()
        else if (route === '/test/wait-reconnect') await reconnected.promise
        else if (route === '/test/tail') sse(reply, 'delta', width === 390
          ? { text: '最小值🧪和最大值', start: 0, end: 8 } : { text: '和最大值', start: 4, end: 8 }, 'turn1:8')
        else if (route === '/test/gap') sse(reply, 'delta', { text: '？', start: 9, end: 10 }, 'turn1:10')
        else if (route === '/test/replay') sse(reply, 'delta', { text: '最小值🧪和最大值', start: 0, end: 8 }, 'turn1:8')
        else if (route === '/test/finish') {
          history.push(planReply)
          latest = { ...latest, status: 'completed', assistant_seq: planReply.seq }
          sse(reply, 'done', { seq: planReply.seq, created_at: '2026-01-01T00:00:00Z', end: 8, choices: planReply.blocks[1] })
          reply.end()
        } else if (route === '/test/update-revision') {
          routes['/problems/p'].current_revision = 2
          routes['/problems/p/revisions/2'] = { ...routes['/problems/p/revisions/1'], number: 2 }
        } else if (route === '/test/assert-no-run') assert.equal(runs, 0)
        else if (route === '/test/assert-no-ask') assert.equal(asks, 0)
        else if (route === '/test/update-plan-draft') {
          allocated = true
          if (runEvents) sse(runEvents, 'run_event', { run_id: 'r', seq: 2, kind: 'planning.draft' })
        } else if (route === '/test/complete-plan-draft') {
          draftFinished = true
          if (runEvents) sse(runEvents, 'run_event', { run_id: 'r', seq: 3 })
        } else if (route === '/runs/retry/workflow') {
          return res.end(JSON.stringify({ run: { ...retryRun, status: 'FAILED', error_code: 'PLANNING_NEEDS_DETAILS' },
            plans: [], attempts: [], steps: [], decisions: [], planning_usage: { feedback: ['合法长度上限是多少？'] } }))
        } else if (route === '/runs/r/workflow') {
          const status = planApproved ? 'PLAN_READY' : !goalApproved || draftFinished ? 'WAITING_USER' : 'RUNNING'
          return res.end(JSON.stringify({ run: { ...run, stage: goalApproved ? 'S2' : 'S1', status },
            plans: draftFinished ? [{ number: 1, plan }] : [], attempts: [], steps: [], planning_draft: !goalApproved || draftFinished ? null : {
              total_files: 30, allocations: allocated ? [{ category: 'boundary', count: 7 }] : [],
            }, decisions: !goalApproved ? [{ id: 'goal', stage: 'S1', status: 'PENDING', input_revision: 1, fingerprint: 'g',
              card: { kind: 'approval', title: '批准发送资料', summary: { details: ['本次提交的造数目标：最小值和最大值'] }, next_stage: 'S2' } }]
              : draftFinished && !planApproved ? [{ id: 'd', stage: 'S2', status: 'PENDING', input_revision: 1, fingerprint: 'x', plan_revision: 1,
                card: { kind: 'approval', title: '确认范围', summary: { details: ['通过结构校验。'], plan }, next_stage: null, next_action: '审阅方案' } }] : [],
          }))
        }
        else if (route === '/test/pass') completed.resolve()
        else if (route === '/test/fail') {
          let reason = ''
          for await (const chunk of req) reason += chunk
          completed.reject(Error(reason))
        } else if (route.endsWith('/stream')) {
          res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' })
          res.write('retry: 100\n\n')
          if (route.includes('/ask/turn1/')) {
            reply = res
            reconnects++
            assert.equal(new URL(req.url, 'http://localhost').searchParams.get('after'), reconnects === 3 ? '8' : '0')
            if (reconnects === 1 && width === 390) sse(res, 'delta', { text: '最小值🧪' })
            else if (reconnects === 1) sse(res, 'delta', { text: '最小值🧪', start: 0, end: 4 }, 'turn1:4')
            else if (reconnects === 2) { assert.equal(req.headers['last-event-id'], width === 390 ? undefined : 'turn1:4'); reconnected.resolve() }
            else sse(res, 'reset', {}, 'turn1:0')
          } else if (route.includes('/ask/turn2/')) {
            sse(res, 'delta', { text: '第二段' })
            sse(res, 'failed', { code: 'FIXTURE_ERROR', message: '测试失败' })
            res.end()
          } else if (route.includes('/ask/turn3/')) {
            sse(res, 'done', { message: { seq: latest.user_seq + 1, role: 'assistant', blocks: [{ type: 'text', markdown: '覆盖单个元素' }] } })
            res.end()
          } else if (route === '/runs/r/events/stream') {
            runEvents = res
            if (allocated) sse(res, 'run_event', { run_id: 'r', seq: draftFinished ? 3 : 2 })
          }
          return
        } else if (req.method === 'POST') {
          assert.equal(req.headers['x-csrf-token'], 'token')
          assert.ok(req.headers['idempotency-key'])
          let raw = ''
          for await (const chunk of req) raw += chunk
          const body = JSON.parse(raw)
          if (route.endsWith('/messages')) {
            assert.deepEqual(body, { text: '上次尝试保存的备注' })
            await rejectNote.promise
            res.writeHead(503)
            return res.end(JSON.stringify({ error: { code: 'FIXTURE', message: '备注保存失败' } }))
          }
          if (route.startsWith('/runs/r/decisions/')) {
            assert.equal(body.action, 'approve')
            if (route.endsWith('/goal')) goalApproved = true
            else { assert.equal(route, '/runs/r/decisions/d'); planApproved = true }
            return res.end('{}')
          }
          assert.equal(body.acknowledge_external_model, true)
          assert.equal(body.input_revision, routes['/problems/p'].current_revision)
          if (route.endsWith('/ask')) {
            asks++
            if (asks === 1) await acceptAsk.promise
            assert.equal(body.text, ['如何测试边界？\n优先说明数值。请给出示例。', '第二个问题', '请用文字回答'][asks - 1])
            latest = { id: 'turn' + asks, status: 'queued', user_seq: history.at(-1).seq + 1, assistant_seq: null, input_revision: body.input_revision }
            history.push({ seq: latest.user_seq, role: 'user', blocks: [{ type: 'text', markdown: body.text }] })
            return res.end(JSON.stringify({ ...latest, input_revision: asks === 1 ? undefined : latest.input_revision }))
          }
          assert.equal(route, '/conversations/c/planning-runs')
          if (runs === 2) {
            assert.equal(body.source_ask_seq, latest.user_seq + 1)
            res.writeHead(409)
            return res.end(JSON.stringify({ error: { code: 'ASK_SOURCE_REVISION_CHANGED', message: '资料已更新' } }))
          }
          if (runs === 0) assert.equal(body.source_ask_seq, planReply.seq)
          else assert.equal(Object.hasOwn(body, 'source_ask_seq'), false)
          const created = ++runs === 1 ? run : retryRun
          assert.equal(body.goal, created.goal)
          return res.end(JSON.stringify(created))
        } else if (Object.hasOwn(routes, route)) return res.end(JSON.stringify(routes[route]))
        else { res.writeHead(404); return res.end() }
        res.end()
      } catch (error) { completed.reject(error); res.end() }
    })
    await verifyBrowser(server, width, completed)
    assert.deepEqual([asks, runs, reconnects], [3, 2, 3])
  })
}
