import { once } from 'node:events'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { createServer, type Server } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { chromium, type Browser } from 'playwright'
import { afterAll, beforeAll, describe, it } from 'vitest'
import { launchWebScaffold, type WebScaffold } from './scaffold.ts'
import { newEnglishPage } from './support.ts'

describe('web e2e: Nexus paper statistics', () => {
  let backend: Server
  let directory: string
  let scaffold: WebScaffold
  let browser: Browser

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
            res.end(JSON.stringify({ status: 'ok', papers: 200, chunks: 14493, with_fulltext: 12 }))
          }, 1000)
          res.once('close', () => clearTimeout(timer))
          break
        }
        case '/api/papers':
          res.end(JSON.stringify({ status: 'ok', papers: [{ id: 'slow-stats-paper', title: 'Paper list remains available' }] }))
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

  it('renders library stats even when the backend needs longer than the general timeout', async () => {
    const page = await newEnglishPage(browser)
    await page.goto(scaffold.authenticatedUrl)
    await page.getByRole('button', { name: 'Research', exact: true }).click()
    await page.getByRole('button', { name: 'Papers & Alerts', exact: true }).click()

    await page.getByText('Paper list remains available', { exact: true }).waitFor()
    await page.getByText('200 papers · 14493 chunks · 12 full-body indexed', { exact: true }).waitFor({ timeout: 10_000 })
    await page.getByText('Backend Online', { exact: true }).waitFor({ timeout: 10_000 })
  })
})
