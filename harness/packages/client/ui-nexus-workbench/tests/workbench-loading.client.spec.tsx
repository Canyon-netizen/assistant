// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { NexusWorkbenchPage } from '../src/client/NexusWorkbenchPage.tsx'
import { en, type NexusWorkbenchKey } from '../src/client/locales.ts'

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

const t = (key: NexusWorkbenchKey): string => en[key]

function backendStatus(reachable: boolean) {
  return Response.json({
    backend: { reachable, url: 'http://127.0.0.1:7860' },
    mcp: { state: 'disabled' },
  })
}

it.each([200, 503])('distinguishes a pending status or an unusable HTTP %i response from an offline backend', async (httpStatus) => {
  const status = Promise.withResolvers<Response>()
  const fetcher = vi.fn(async (request: string | URL) => {
    if (String(request) === 'nexus/status') return status.promise
    return Response.json({})
  })
  render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  expect(screen.getByText('Checking backend…')).toBeTruthy()
  expect(screen.queryByText(en['status.backendOffline'])).toBeNull()
  expect(screen.queryByText(en['status.mcpUnavailable'])).toBeNull()

  status.resolve(Response.json({}, { status: httpStatus }))
  expect(await screen.findByText('Backend status unavailable')).toBeTruthy()
  expect(screen.getByText(en['status.refreshFailed'])).toBeTruthy()
  expect(screen.queryByText(en['status.backendOffline'])).toBeNull()
})

it('rechecks an offline backend and reloads the failed library when the backend returns', async () => {
  vi.useFakeTimers()
  let online = false
  let statusRequests = 0
  const fetcher = vi.fn(async (request: string | URL) => {
    const url = String(request)
    if (url === 'nexus/status') {
      statusRequests += 1
      return backendStatus(online)
    }
    if (!online) return Response.json({}, { status: 503 })
    if (url.startsWith('nexus/api/papers?')) {
      return Response.json({ papers: [{ id: 'p1', title: 'Recovered library', abstract: '现有内容' }] })
    }
    return Response.json({ translations: {}, papers: 1, chunks: 0, with_fulltext: 0 })
  })
  render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  fireEvent.click(screen.getByRole('button', { name: en['tab.papers'] }))
  await act(async () => {})
  expect(screen.getByText(en['status.backendOffline'])).toBeTruthy()
  expect(screen.getByText(en['papers.loadFailed'])).toBeTruthy()

  online = true
  await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
  expect(screen.getByText(en['status.backendOnline'])).toBeTruthy()
  expect(screen.getByText('Recovered library')).toBeTruthy()
  expect(screen.queryByText(en['status.backendOffline'])).toBeNull()

  await act(async () => { await vi.advanceTimersByTimeAsync(45_000) })
  expect(statusRequests).toBe(2)
})

it('keeps search results independent of slow library statistics', async () => {
  const fetcher = vi.fn(async (request: string | URL) => {
    const url = String(request)
    if (url === 'nexus/status') return backendStatus(true)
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
