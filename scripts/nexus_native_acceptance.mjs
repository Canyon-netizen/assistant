import assert from 'node:assert/strict'
import { execFileSync, spawn } from 'node:child_process'
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'

const [, , executablePath, toolsPath, outputPath] = process.argv
assert.equal(process.env.GITHUB_ACTIONS, 'true', 'Run this installer check on a disposable CI runner')
const executable = resolve(executablePath)
const output = resolve(outputPath)
const require = createRequire(join(resolve(toolsPath), 'package.json'))
const { chromium } = require('playwright')
const root = mkdtempSync(join(tmpdir(), 'nexus-native-acceptance-'))
const data = join(root, 'research-data')
const profile = join(root, 'electron-profile')
mkdirSync(data)
mkdirSync(profile)
mkdirSync(output, { recursive: true })

const projectId = 'a'.repeat(32)
const paperId = '2501.00002'
const projectTitle = '离线验收课题'
const paperText = '控制组使用固定预算。The baseline uses the same budget.'
const noteText = 'Native installer validation pins this indexed methods excerpt.'
const methods = 'Methods'
const researchButton = /^(Research|科研工作台)$/u
const projectsButton = /^(Projects|课题与方向)$/u
const notesButton = /^(Notes|笔记)$/u
const noteField = /^(Reading notes|精读笔记)$/iu

const seed = [
  'import hashlib, json, sqlite3, sys',
  'from pathlib import Path',
  'root, project, title, paper, excerpt = sys.argv[1:]',
  'fields = {"title": title, "objective": "Read a local paper", "stage": "literature"}',
  'digest = hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()',
  'with sqlite3.connect(Path(root) / "research_projects.db") as db:',
  '    db.execute("CREATE TABLE research_projects (id TEXT PRIMARY KEY, title TEXT NOT NULL, objective TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL, request_hash TEXT NOT NULL)")',
  '    db.execute("INSERT INTO research_projects VALUES (?, ?, ?, ?, \'active\', 1, 100, 100, ?)", (project, *fields.values(), digest))',
  'with sqlite3.connect(Path(root) / "papers.db") as db:',
  '    db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, meta_json TEXT)")',
  '    db.execute("INSERT INTO papers VALUES (?, ?, ?, \'{}\')", (paper, "Fixed budget evaluation", "Offline fixture"))',
  '    db.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER, text TEXT, section TEXT)")',
  '    db.execute("INSERT INTO chunks VALUES (1, ?, 0, ?, \'Methods\')", (paper, excerpt))',
].join('\n')
execFileSync('python', ['-X', 'utf8', '-c', seed, data, projectId, projectTitle, paperId, paperText])

function loopbackPort() {
  return new Promise((accept, reject) => {
    const listener = createServer()
    listener.on('error', reject)
    listener.listen(0, '127.0.0.1', () => {
      const { port } = listener.address()
      listener.close(error => error ? reject(error) : accept(port))
    })
  })
}

const port = await loopbackPort()
const apiRoot = 'http://127.0.0.1:' + port + '/api'
const projectApi = apiRoot + '/research-projects/' + projectId
const env = Object.fromEntries(Object.entries(process.env).filter(([key]) =>
  !/(?:KEY|SECRET|TOKEN|PASSWORD|PROXY)/iu.test(key) && !/^(?:NEXUS_|DSH_)/u.test(key)))
Object.assign(env, {
  DSH_HOME: join(root, 'harness-state'),
  DSH_AGENTS_HOME: join(root, 'agents'),
  DSH_TELEMETRY_DISABLED: '1',
  ASSISTANT_OFFLINE: '1',
  C8_SCHEDULER_ENABLED: '0',
  ASSISTANT_DATA_DIR: data,
  PAPERS_DB: join(data, 'papers.db'),
  APP_PORT: String(port),
})

async function waitFor(read, label, timeout = 45_000) {
  const deadline = Date.now() + timeout
  while (Date.now() < deadline) {
    const current = await read()
    if (current) return current
    await delay(250)
  }
  throw new Error('Timed out waiting for ' + label)
}

function report(message) {
  console.log('Native workbench: ' + message)
}

async function api(url, options) {
  const response = await fetch(url, { ...options, signal: AbortSignal.timeout(5000) })
  assert.equal(response.ok, true, 'HTTP ' + response.status + ' for ' + new URL(url).pathname)
  return response.json()
}

async function usingDesktop(action) {
  let browser
  let diagnostics = ''
  const debugPort = await loopbackPort()
  const debugUrl = 'http://127.0.0.1:' + debugPort
  const child = spawn(executable, [
    '--user-data-dir=' + profile, '--lang=en-US',
    '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=' + debugPort,
  ], { cwd: root, env, detached: process.platform !== 'win32', stdio: ['ignore', 'pipe', 'pipe'] })
  const record = value => { diagnostics = (diagnostics + String(value)).slice(-14000) }
  child.stdout.on('data', record)
  child.stderr.on('data', record)
  let failure
  child.on('error', error => { failure = error })
  try {
    await waitFor(async () => {
      if (failure) throw failure
      assert.equal(child.exitCode, null, 'Packaged application stopped during startup')
      const response = await fetch(debugUrl + '/json/version', { signal: AbortSignal.timeout(1000) }).catch(() => null)
      return response?.ok
    }, 'the packaged Electron window')
    browser = await chromium.connectOverCDP(debugUrl, { timeout: 10_000 })
    const page = await waitFor(async () => {
      for (const candidate of browser.contexts().flatMap(context => context.pages())) {
        if (await candidate.getByRole('button', { name: researchButton }).isVisible().catch(() => false)) {
          return candidate
        }
      }
    }, 'the Research workbench button')
    page.setDefaultTimeout(14_000)
    for (const label of [
      /^(Continue|继续)$/u, /^(Add API Key|添加 API Key)$/u, /^(Configure later|稍后配置)$/u,
    ]) {
      const action = page.getByRole('dialog').getByRole('button', { name: label }).first()
      if (await action.isVisible()) await action.click()
    }
    await waitFor(() => api(projectApi).catch(() => null), 'the bundled backend')
    await action(page)
  } catch (error) {
    console.error(diagnostics.replace(/([?&](?:token|key)=)[^&\s]+/giu, '$1[redacted]').slice(-4500))
    throw error
  } finally {
    await browser?.close().catch(() => undefined)
    if (child.pid && child.exitCode === null && child.signalCode === null) {
      if (process.platform === 'win32') {
        try { execFileSync('taskkill.exe', ['/PID', String(child.pid), '/T', '/F'], { stdio: 'ignore' }) } catch (error) {
          if (child.exitCode === null && child.signalCode === null) throw error
        }
      } else {
        try { process.kill(-child.pid, 'SIGTERM') } catch (error) {
          if (error.code !== 'ESRCH') throw error
        }
      }
    }
    await waitFor(async () => {
      try {
        await fetch(apiRoot + '/startup_metrics', { signal: AbortSignal.timeout(1000) })
        return false
      } catch {
        return child.exitCode !== null || child.signalCode !== null || !child.pid
      }
    }, 'the desktop process and its bundled backend to stop', 20_000)
  }
}

async function openReader(page) {
  await page.getByRole('button', { name: researchButton }).click()
  await page.getByRole('button', { name: projectsButton }).click()
  const project = page.locator('article').filter({ has: page.getByRole('heading', { name: projectTitle }) })
  await project.getByRole('button', { name: /^(Project paper shelf|课题文献架)$/u }).click()
  await project.getByRole('button', { name: /^(Open project reading|打开课题精读)$/u }).click()
  const reader = project.getByRole('region', { name: /^(Paper reading|论文精读)$/u })
  await reader.getByRole('button', { name: notesButton }).click()
  await reader.getByRole('combobox', { name: /^(Note type|笔记类型)$/u }).selectOption('deep-dive')
  return reader
}

let saved
await usingDesktop(async page => {
  const { project } = await api(projectApi)
  assert.equal(project.workspace_dir, '')
  assert.equal(project.title, projectTitle)
  await api(projectApi + '/papers/changes', {
    method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ action: 'add', paper_id: paperId, revision: project.revision, request_id: 'b'.repeat(32) }),
  })
  report('old project loaded through the bundled backend')
  const reader = await openReader(page)
  await reader.getByRole('button', { name: /^(Indexed text|索引全文)$/u }).click()
  await reader.getByText(paperText, { exact: true }).waitFor()
  await reader.getByRole('combobox').selectOption(methods)
  await reader.getByRole('button', { name: /^(Attach this source to note|将此来源附到笔记)$/u }).click()
  await reader.getByRole('textbox', { name: noteField }).fill(noteText)
  const save = page.waitForResponse(response =>
    response.url().endsWith('/paper-reading/project-notes') && response.request().method() === 'POST')
  await reader.getByRole('button', { name: /^(Save note|保存笔记)$/u }).click()
  const response = await save
  assert.equal(response.status(), 200)
  saved = await response.json()
  assert.equal(saved.version, 1)
  assert.equal(saved.source.kind, 'indexed')
  assert.equal(saved.source.section, methods)
  report('indexed note version 1 saved in the native renderer')
})

await usingDesktop(async page => {
  const reader = await openReader(page)
  const notesUrl = apiRoot + '/paper-reading/project-notes?' + new URLSearchParams({ project_id: projectId, paper_id: paperId })
  const { notes } = await api(notesUrl)
  assert.equal(notes.length, 1)
  assert.equal(notes[0].content, noteText)
  assert.deepEqual(notes[0].source, saved.source)
  await waitFor(async () => (await reader.getByRole('textbox', { name: noteField }).inputValue()) === noteText,
    'version 1 to reopen in the native reader', 15_000)
  await reader.scrollIntoViewIfNeeded()
  await page.screenshot({ path: join(output, 'reopened-indexed-note.png') })
  report('desktop and bundled backend restarted and reopened the same note and indexed source')
})

writeFileSync(join(output, 'native-recovery.json'), JSON.stringify({
  platform: process.platform, projectId, paperId, version: saved.version, source: saved.source,
}, null, 2) + '\n')
