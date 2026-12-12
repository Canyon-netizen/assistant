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
      } else if (url.pathname === '/api/papers' && url.searchParams.get('sort') === 'research') {
        const hasQuery = url.searchParams.has('q')
        if (url.searchParams.get('scope') !== 'combined') {
          res.statusCode = 400
          res.end(JSON.stringify({ error: 'Expected combined query scope' }))
          return
        }
        res.end(JSON.stringify({
          status: 'ok',
          papers: [{ ...paper, research: { rank: 1, tied: 2, reasons: ['Verified publication evidence'] } }],
          research_rank: {
            candidates: 2, ranked: 2, unranked: 0, distinct_scores: 1, largest_tie: 2,
            basis_axis_label: hasQuery ? 'Verified evidence' : 'Indexed body',
            weights: { tag: 0.6, venue: 0.25, basis: 0.15 },
          },
          research_focus: ['evaluation'],
        }))
      } else if (url.pathname === '/api/papers') {
        const query = url.searchParams.get('q')
        const matchesBody = query !== null && url.searchParams.get('scope') !== 'metadata'
        res.end(JSON.stringify({
          status: 'ok',
          papers: [matchesBody ? { ...paper, hit } : paper],
          zh_bridge: matchesBody && query === '数据泄漏' ? '数据泄漏' : null,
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

  it('shows when the backend expands a Chinese search with English terms', async () => {
    const page = await newEnglishPage(browser)
    try {
      await page.goto(scaffold.authenticatedUrl)
      await page.getByRole('button', { name: 'Research', exact: true }).click()
      await page.getByRole('button', { name: 'Papers & Alerts', exact: true }).click()
      await page.getByText(paper.abstract, { exact: true }).waitFor()

      const search = page.getByRole('searchbox')
      const submit = page.getByRole('button', { name: 'Search', exact: true })
      const hint = page.getByRole('status').filter({ hasText: 'English search terms were added for 数据泄漏' })
      await search.fill('数据泄漏')
      await submit.click()
      await hint.waitFor()
      await page.getByText(hit.text, { exact: true }).waitFor()

      await search.fill('data leakage')
      await submit.click()
      await hint.waitFor({ state: 'hidden' })
    } finally {
      await page.close()
    }
  })

  it('shows research ranking in the library and follows the backend basis when a query is added', async () => {
    const page = await newEnglishPage(browser)
    await page.goto(scaffold.authenticatedUrl)
    await page.getByRole('button', { name: 'Research', exact: true }).click()
    await page.getByRole('button', { name: 'Papers & Alerts', exact: true }).click()
    await page.getByText(paper.abstract, { exact: true }).waitFor()

    await page.getByRole('combobox', { name: 'Order', exact: true }).selectOption('research')
    await page.getByText('Rank 1, tied among 2 papers', { exact: true }).waitFor()
    await page.getByText(/0.15 × Indexed body/).waitFor()
    await page.getByText('Verified publication evidence', { exact: true }).waitFor()

    await page.getByRole('searchbox').fill('evidence fidelity')
    await page.getByRole('button', { name: 'Search', exact: true }).click()
    await page.getByText(/0.15 × Verified evidence/).waitFor()
    await page.close()
  })
})
