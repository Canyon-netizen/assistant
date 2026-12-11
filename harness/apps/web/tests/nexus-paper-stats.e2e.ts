import { once } from 'node:events'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { createServer, type Server } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { chromium, type Browser } from 'playwright'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { launchWebScaffold, type WebScaffold } from './scaffold.ts'
import { newEnglishPage } from './support.ts'

describe('web e2e: Nexus paper statistics', () => {
  let backend: Server
  let directory: string
  let scaffold: WebScaffold
  let browser: Browser
  let unreadable = false
  let alertStatus = 'never_scanned'

  beforeAll(async () => {
    backend = createServer((req, res) => {
      res.setHeader('content-type', 'application/json')
      switch (new URL(req.url ?? '/', 'http://localhost').pathname) {
        case '/':
          res.end(JSON.stringify({ service: 'Nexus Research API', mode: 'api-only' }))
          break
        case '/api/health':
          res.end(JSON.stringify({ summary: 'ok' }))
          break
        case '/api/papers/stats': {
          const timer = setTimeout(() => {
            const stats = unreadable
              ? { status: 'ok', degraded: true, degraded_kind: 'unreadable', papers: 0, chunks: 0, body_grades: null }
              : { status: 'ok', papers: 200, chunks: 14493, with_fulltext: 12 }
            res.end(JSON.stringify(stats))
          }, 1000)
          res.once('close', () => clearTimeout(timer))
          break
        }
        case '/api/papers':
          res.end(JSON.stringify({
            status: 'ok',
            papers: [
              {
                id: 'slow-stats-paper', title: 'Paper list remains available',
                vector: { state: 'partial', semantic_ok: true, what: 'Body vectors are complete; references were skipped' },
              },
              {
                id: 'missing-vectors-paper', title: 'Paper with incomplete body vectors',
                vector: { state: 'partial', semantic_ok: false, what: 'One body chunk has no vectors' },
              },
            ],
          }))
          break
        case '/api/proactive/paper-alerts':
          res.end(JSON.stringify({ status: alertStatus, alerts: [] }))
          break
        case '/api/arxiv/pull/status':
          res.end(JSON.stringify({ status: 'done', done: 12, ingested: 7 }))
          break
        case '/api/proactive/paper-subscriptions':
          res.end(JSON.stringify({ subscriptions: [] }))
          break
        default:
          res.end(JSON.stringify({ status: 'ok' }))
      }
    }).listen(0, '127.0.0.1')
    await once(backend, 'listening')
    const address = backend.address()
    if (address === null || typeof address === 'string') throw new Error('Missing TCP address')

    directory = await mkdtemp(join(tmpdir(), 'nexus-paper-stats-'))
    const overlay = join(directory, 'stats.overlay.yml')
    await writeFile(overlay, [
      '- id: nexus-bridge',
      '  config:',
      `    backendUrl: http://127.0.0.1:${String(address.port)}`,
      '    backendAutoStart: false',
      '    mcpAutoStart: false',
      '    requestTimeoutMs: 500',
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

  it('renders delayed library stats and paper vector coverage', async () => {
    const page = await newEnglishPage(browser)
    await page.goto(scaffold.authenticatedUrl)
    await page.getByRole('button', { name: 'Research', exact: true }).click()
    await page.getByRole('button', { name: 'Papers & Alerts', exact: true }).click()

    await page.getByText('Paper list remains available', { exact: true }).waitFor()
    await page.getByText('Vectors indexed', { exact: true }).waitFor()
    await page.getByText('Some vectors missing', { exact: true }).waitFor()
    await page.getByText('200 papers · 14493 chunks · 12 full-body indexed', { exact: true }).waitFor({ timeout: 10_000 })
    await page.getByText('Backend Online', { exact: true }).waitFor({ timeout: 10_000 })
    await page.close()
  })

  it('shows an unreadable stats response as unavailable and replaces it when refreshed', async () => {
    unreadable = true
    const page = await newEnglishPage(browser)
    await page.goto(scaffold.authenticatedUrl)
    const status = page.waitForResponse(response => new URL(response.url()).pathname.endsWith('/nexus/status'))
    await page.getByRole('button', { name: 'Research', exact: true }).click()
    await page.getByRole('button', { name: 'Papers & Alerts', exact: true }).click()

    await page.getByText('Library statistics are unavailable', { exact: true }).waitFor({ timeout: 10_000 })
    await page.getByText('Paper list remains available', { exact: true }).waitFor()
    expect(await page.getByText('0 papers · 0 chunks · 0 full-body indexed', { exact: true }).count()).toBe(0)
    const statusPayload = await (await status).json()
    expect(statusPayload.backend).toMatchObject({ reachable: true })
    expect(statusPayload.backend).not.toHaveProperty('papersCount')
    expect(statusPayload.backend).not.toHaveProperty('chunksCount')

    unreadable = false
    await page.getByRole('button', { name: 'Refresh', exact: true }).click()
    await page.getByText('200 papers · 14493 chunks · 12 full-body indexed', { exact: true }).waitFor({ timeout: 10_000 })
    await page.close()
  })

  it('shows the current paper pull receipt in the browser', async () => {
    const page = await newEnglishPage(browser)
    try {
      await page.goto(scaffold.authenticatedUrl)
      await page.getByRole('button', { name: 'Research', exact: true }).click()
      await page.getByRole('button', { name: 'Papers & Alerts', exact: true }).click()
      await page.getByRole('button', { name: 'Subscriptions & Pull', exact: true }).click()

      const receipt = page.getByText('Pull status: done · Done 12 · Ingested 7', { exact: true })
      await receipt.waitFor({ state: 'visible' })
      await receipt.scrollIntoViewIfNeeded()
      const bounds = await receipt.boundingBox()
      expect(bounds?.width ?? 0).toBeGreaterThan(0)
      expect(bounds?.height ?? 0).toBeGreaterThan(0)
      expect((await page.screenshot()).length).toBeGreaterThan(10_000)

      await page.getByRole('button', { name: 'Daily Alerts', exact: true }).click()
      await receipt.waitFor({ state: 'hidden' })
    } finally {
      await page.close()
    }
  })

  it('distinguishes unstarted, failed, and successfully empty paper scans', async () => {
    const page = await newEnglishPage(browser)
    await page.goto(scaffold.authenticatedUrl)
    await page.getByRole('button', { name: 'Research', exact: true }).click()
    await page.getByRole('button', { name: 'Papers & Alerts', exact: true }).click()
    await page.getByRole('button', { name: 'Daily Alerts', exact: true }).click()

    await page.getByText('Daily paper scanning has not run yet.', { exact: true }).waitFor()
    alertStatus = 'error'
    const refresh = page.getByRole('button', { name: 'Refresh Alerts', exact: true })
    await refresh.click()
    await page.getByText('Could not load paper alerts. Refresh to try again.', { exact: true }).waitFor()
    alertStatus = 'ok'
    await refresh.click()
    await page.getByText('No new papers in the last scan.', { exact: true }).waitFor()
    await page.close()
  })
})
