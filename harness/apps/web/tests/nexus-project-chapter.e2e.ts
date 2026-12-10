import { once } from 'node:events'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { createServer, type Server } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { chromium, type Browser } from 'playwright'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { launchWebScaffold, type WebScaffold } from './scaffold.ts'
import { newEnglishPage } from './support.ts'

const project = { id: 'a'.repeat(32), title: 'Chapter evidence project', stage: 'literature', status: 'active', revision: 1 }
const paperId = 'hep-th/9901001v2'
const source = { kind: 'indexed', section: 'Methods', sha256: 'c'.repeat(64) }
const sessionId = 'session-12345678-1234-4234-8234-123456789012'

describe('web e2e: project chapter reading handoff', () => {
  let backend: Server
  let directory: string
  let scaffold: WebScaffold
  let browser: Browser
  let request: unknown

  beforeAll(async () => {
    directory = await mkdtemp(join(tmpdir(), 'nexus-project-chapter-'))
    backend = createServer(async (req, res) => {
      const url = new URL(req.url ?? '/', 'http://localhost')
      res.setHeader('content-type', 'application/json')
      if (url.pathname === '/') {
        res.end(JSON.stringify({ service: 'Nexus Research API', mode: 'api-only' }))
      } else if (url.pathname === '/api/health') {
        res.end(JSON.stringify({ summary: 'ok' }))
      } else if (url.pathname === '/api/research-projects') {
        res.end(JSON.stringify({ status: 'ok', projects: [project] }))
      } else if (url.pathname === '/api/research-projects/' + project.id + '/papers') {
        res.end(JSON.stringify({ shelf: {
          project_id: project.id, project_status: 'active', revision: 1, library_state: 'ready',
          items: [{
            paper_id: paperId, title: 'Benchmark source paper', reading_status: 'unread',
            state: 'active', paper_state: 'available', note: '',
          }],
        } }))
      } else if (url.pathname === '/api/paper-reading/fulltext') {
        const selected = url.searchParams.get('section') === source.section
        if (selected && url.searchParams.get('exact_section') !== 'true') {
          res.statusCode = 422
          res.end(JSON.stringify({ detail: 'Expected exact section' }))
          return
        }
        res.end(JSON.stringify({
          status: 'ok', sections: [source.section],
          text: selected ? 'Verified methods passage.' : 'Whole paper passage.',
          ...(selected ? { text_ref: source } : {}),
        }))
      } else if (req.method === 'POST' && url.pathname === '/api/paper-reading/project-session') {
        let body = ''
        for await (const chunk of req.setEncoding('utf8')) body += chunk
        request = JSON.parse(body)
        res.end(JSON.stringify({
          project_id: project.id, paper_id: paperId, section: source.section,
          session_id: sessionId, workspace_dir: directory,
        }))
      } else {
        res.end(JSON.stringify({ status: 'ok' }))
      }
    }).listen(0, '127.0.0.1')
    await once(backend, 'listening')
    const address = backend.address()
    if (address === null || typeof address === 'string') throw new Error('Missing TCP address')
    const overlay = join(directory, 'project-chapter.overlay.yml')
    await writeFile(overlay, [
      '- id: nexus-bridge',
      '  config:',
      '    backendUrl: http://127.0.0.1:' + String(address.port),
      '    backendAutoStart: false',
      '    mcpAutoStart: false',
      '',
    ].join('\n'))
    scaffold = await launchWebScaffold({ extraOverlayPath: overlay })
    const executablePath = process.env.DSH_PLAYWRIGHT_EXECUTABLE_PATH
    browser = await chromium.launch(executablePath === undefined ? {} : { executablePath })
  })

  afterAll(async () => {
    await browser?.close()
    await scaffold?.close()
    if (backend?.listening) await new Promise<void>((resolve, reject) => {
      backend.close(error => error ? reject(error) : resolve())
    })
    if (directory !== undefined) await rm(directory, { recursive: true, force: true })
  })

  it('opens a native conversation with a draft for the verified chapter', async () => {
    const page = await newEnglishPage(browser)
    await page.goto(scaffold.authenticatedUrl)
    await page.getByRole('button', { name: 'Research', exact: true }).click()
    await page.getByRole('button', { name: 'Projects', exact: true }).click()
    await page.getByText(project.title, { exact: true }).waitFor()
    await page.getByRole('button', { name: 'Project paper shelf', exact: true }).click()
    await page.getByRole('button', { name: 'Open project reading', exact: true }).click()
    await page.getByRole('button', { name: 'Indexed text', exact: true }).click()
    await page.getByText('Whole paper passage.', { exact: true }).waitFor()

    await page.getByLabel('Section', { exact: true }).selectOption('Methods')
    await page.getByText('Verified methods passage.', { exact: true }).waitFor()
    await page.getByRole('button', { name: 'Read section in Agent', exact: true }).click()
    const draft = page.locator('[data-composer-input]').filter({ hasText: /section "Methods".*exact_section set to true/ })
    await draft.waitFor()
    expect(request).toEqual({ project_id: project.id, paper_id: paperId, source })
    await page.close()
  })
})
