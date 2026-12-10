// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { NexusWorkbenchPage } from '../src/client/NexusWorkbenchPage.tsx'
import { en, type NexusWorkbenchKey } from '../src/client/locales.ts'

afterEach(cleanup)

const t = (key: NexusWorkbenchKey): string => en[key]

it('keeps search results independent of slow library statistics', async () => {
  const fetcher = vi.fn(async (request: string | URL) => {
    const url = String(request)
    if (url === 'nexus/status') {
      return Response.json({ backend: { reachable: true, url: 'http://127.0.0.1:7860' }, mcp: { state: 'disabled' } })
    }
    if (url.startsWith('nexus/api/papers/stats')) return new Promise<Response>(() => undefined)
    if (url.startsWith('nexus/api/papers?')) {
      return Response.json({ papers: [{ id: 'p1', title: 'Search result', abstract: '现有内容' }] })
    }
    return Response.json({ translations: {} })
  })
  render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  fireEvent.click(screen.getByRole('button', { name: en['tab.papers'] }))
  expect(await screen.findByText('Search result')).toBeTruthy()
  expect(screen.queryByText(en['papers.loading'])).toBeNull()
  expect(screen.getByRole('button', { name: en['tab.papers'] }).getAttribute('aria-pressed')).toBe('true')
})

it('reports a failed search without presenting it as an empty library', async () => {
  const fetcher = vi.fn(async () => Response.json({}, { status: 503 }))
  render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  fireEvent.click(screen.getByRole('button', { name: en['tab.papers'] }))
  await screen.findByText(en['papers.loadFailed'])
  expect(screen.queryByText(en['papers.empty'])).toBeNull()
})
