import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { existsSync } from 'node:fs'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { basename, dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const dist = fileURLToPath(new URL('../dist/', import.meta.url))

export async function verifyBrowser(server, width, completed, hash = '') {
  const browser = process.env.CHROME_BIN || [
    'C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    '/usr/bin/chromium', '/usr/bin/google-chrome', '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  ].find(existsSync)
  assert.ok(browser, 'Set CHROME_BIN to a Chromium executable')
  const profile = await mkdtemp(join(tmpdir(), 'get-data-ui-'))
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  const child = spawn(browser, ['--headless', '--disable-gpu', '--disable-background-networking', '--no-first-run',
    `--user-data-dir=${profile}`, `--window-size=${width},900`, `http://127.0.0.1:${server.address().port}/${hash}`],
  { windowsHide: true, stdio: 'ignore' })
  const exited = once(child, 'exit')
  const timeout = setTimeout(() => completed.reject(Error('Browser did not finish the scenario')), 40000)
  try {
    await Promise.race([completed.promise, exited.then(() => { throw Error('Browser closed before verification') })])
  } finally {
    clearTimeout(timeout)
    child.kill()
    await exited
    server.closeAllConnections()
    server.close()
    if (dirname(resolve(profile)) !== resolve(tmpdir()) || !basename(profile).startsWith('get-data-ui-')) throw Error('Unexpected browser profile path')
    await rm(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 })
  }
}
