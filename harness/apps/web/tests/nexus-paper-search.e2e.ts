import { once } from 'node:events'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { createServer, type Server } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { chromium, type Browser } from 'playwright'
import { afterAll, beforeAll, describe, it } from 'vitest'
import { launchWebScaffold, type WebScaffold } from './scaffold.ts'
import { newEnglishPage } from './support.ts'

const paper = { id: 'evidence', title: 'Benchmark evidence', abstract: 'A study of evidence fidelity' }
const hit = {
  section: 'Evaluation', text: 'Evidence fidelity remains stable across the benchmark cases.',
  context: { section: 'Discussion', text: 'The benchmark includes independent measurements.' },
}

describe('web e2e: paper search evidence', () => {
  let backend: Server
  let directory: string
  let scaffold: WebScaffold
  let browser: Browser

  beforeAll(async () => {
    backend = createServer((req, res) => {
      const url = new URL(req.url ?? '/', 'http://localhost')
      res.setHeader('content-type', 'application/json')
      if (url.pathname === '/') {
        res.end(JSON.stringify({ service: 'Nexus Research API', mode: 'api-only' }))
      } else if (url.pathname === '/api/health') {
        res.end(JSON.stringify({ summary: 'ok' }))
      } else if (url.pathname === '/api/papers/stats') {
        res.end(JSON.stringify({ status: 'ok', papers: 1, chunks: 2 }))
      } else if (url.pathname === '/api/papers') {
        const matchesBody = url.searchParams.has('q') && url.searchParams.get('scope') !== 'metadata'
        res.end(JSON.stringify({
          status: 'ok',
          papers: [matchesBody ? { ...paper, hit } : paper],
          ...(matchesBody ? { hit_summary: { refs_only: 2, body_filter: 'on' } } : {}),
        }))
      } else if (url.pathname === '/api/papers/evidence') {
        res.end(JSON.stringify(paper))
      } else {
        res.end(JSON.stringify({ status: 'ok' }))
      }
    }).listen(0, '127.0.0.1')
    await once(backend, 'listening')
    const address = backend.address()
    if (address === null || typeof address === 'string') throw new Error('Missing TCP address')

    directory = await mkdtemp(join(tmpdir(), 'nexus-paper-search-'))
    const overlay = join(directory, 'paper-search.overlay.yml')
    await writeFile(overlay, [
      '- id: nexus-bridge',
      '  config:',
      `    backendUrl: http://127.0.0.1:${String(address.port)}`,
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

  it('shows a duplicate search result with its actual match and nearby context', async () => {
    const page = await newEnglishPage(browser)
    await page.goto(scaffold.authenticatedUrl)
    await page.getByRole('button', { name: 'Research', exact: true }).click()
    await page.getByRole('button', { name: 'Papers & Alerts', exact: true }).click()
    await page.getByText(paper.abstract, { exact: true }).waitFor()

    await page.getByRole('searchbox').fill('evidence fidelity')
    await page.getByRole('button', { name: 'Search', exact: true }).click()
    await page.getByText('Search match · Evaluation', { exact: true }).waitFor()
    await page.getByText(hit.text, { exact: true }).waitFor()
    await page.getByText(
      'The full-text search excluded papers that matched only in references or citation entries (2).',
      { exact: true },
    ).waitFor()

    await page.getByRole('button', { name: 'Details & Digest', exact: true }).click()
    await page.getByText('Nearby text · Discussion', { exact: true }).waitFor()
    await page.getByText(hit.context.text, { exact: true }).waitFor()
    await page.close()
  })
})
