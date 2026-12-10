// @vitest-environment jsdom
import { cleanup, fireEvent, render, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { NexusWorkbenchPage } from '../src/client/NexusWorkbenchPage.tsx'
import { en, type NexusWorkbenchKey } from '../src/client/locales.ts'

afterEach(cleanup)

function t(key: NexusWorkbenchKey, params?: Record<string, string>): string {
  return Object.entries(params ?? {}).reduce((text, [name, value]) => text.replaceAll(`{${name}}`, value), en[key])
}

function statusResponse(): Response {
  return Response.json({
    backend: { reachable: true, url: 'http://127.0.0.1:7860' },
    mcp: { state: 'unavailable', toolsCount: 0 },
  })
}

it('opens on Today and keeps local paper search independent of model translation', async () => {
  const paper = { id: 'paper-1', title: 'English test paper', abstract: 'English test abstract.' }
  const fetcher = vi.fn(async (input: string | URL, _init?: RequestInit) => {
    const url = String(input)
    if (url === 'nexus/status') return statusResponse()
    if (url.startsWith('nexus/api/papers?')) return Response.json({ papers: [paper] })
    if (url === 'nexus/papers/translate') return Response.json({ translations: { [paper.id]: { abstractZh: 'Test translation' } } })
    return Response.json({ translations: {}, today_todos: [], jobs: [] })
  })
  const view = render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  const nav = within(view.getByRole('navigation', { name: t('title') }))
  expect(nav.getByRole('button', { name: t('tab.home') }).getAttribute('aria-pressed')).toBe('true')
  expect(nav.getAllByRole('button')).toHaveLength(5)
  expect(nav.queryByRole('button', { name: t('tab.gpu') })).toBeNull()
  expect(fetcher.mock.calls.some(([url]) => String(url).startsWith('nexus/api/papers?'))).toBe(false)
  fireEvent.click(nav.getByRole('button', { name: t('tab.papers') }))
  await view.findByText(paper.title)
  fireEvent.change(view.getByRole('searchbox'), { target: { value: 'English' } })
  fireEvent.click(view.getByRole('button', { name: t('papers.searchButton') }))
  await waitFor(() => expect(fetcher.mock.calls.some(([url]) => String(url).startsWith('nexus/api/papers?') && String(url).includes('q=English'))).toBe(true))
  await view.findByText(paper.title)
  const requests = () => fetcher.mock.calls.filter(([url]) => url === 'nexus/papers/translate')
  expect(requests()).toHaveLength(0)
  fireEvent.click(view.getByRole('button', { name: t('papers.translatePage') }))
  await view.findByText('Test translation')
  expect(requests()).toHaveLength(1)
  expect(JSON.parse(String(requests()[0]?.[1]?.body))).toEqual({ items: [paper] })
})

it('collects the open paper into a chosen project and refreshes a previously opened shelf', async () => {
  const project = { id: 'a'.repeat(32), title: 'Evidence review', status: 'active', revision: 3 }
  const paper = { id: 'research-1', title: 'Indexed evidence', abstract: 'Evidence excerpt.' }
  const shelfUrl = `nexus/api/research-projects/${project.id}/papers`
  let revision = 3
  let collected = false
  let body: unknown
  const fetcher = async (input: string | URL, init?: RequestInit): Promise<Response> => {
    const url = String(input)
    if (url === 'nexus/status') return statusResponse()
    if (url === 'nexus/api/research-projects') return Response.json({ projects: [{ ...project, revision }] })
    if (url === `${shelfUrl}?include_removed=true`) return Response.json({ shelf: {
      project_id: project.id, project_status: 'active', revision, library_state: 'ok', items: collected ? [{
        paper_id: paper.id, title: paper.title, reading_status: 'unread', state: 'active', paper_state: 'available', note: '',
      }] : [],
    } })
    if (url === `${shelfUrl}/changes`) {
      body = JSON.parse(String(init?.body))
      collected = true
      revision++
      return Response.json({ receipt: { ...body as object, project_id: project.id } })
    }
    if (url.startsWith('nexus/api/papers?')) return Response.json({ papers: [paper] })
    if (url === `nexus/api/papers/${paper.id}`) return Response.json(paper)
    return Response.json({ translations: {}, today_todos: [], jobs: [] })
  }
  const view = render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  const nav = within(view.getByRole('navigation', { name: t('title') }))
  fireEvent.click(nav.getByRole('button', { name: t('tab.projects') }))
  fireEvent.click(await view.findByRole('button', { name: t('shelf.title') }))
  await view.findByText(t('shelf.empty'))
  fireEvent.click(nav.getByRole('button', { name: t('tab.papers') }))
  await view.findByText(paper.title)
  fireEvent.click(view.getByRole('button', { name: t('papers.detailShow') }))
  fireEvent.click(view.getByRole('button', { name: t('shelf.add') }))
  await view.findByRole('option', { name: project.title })
  fireEvent.change(view.getByRole('combobox', { name: t('shelf.collectProject') }), { target: { value: project.id } })
  fireEvent.click(view.getByRole('button', { name: t('shelf.collectConfirm') }))
  await view.findByText(t('shelf.collectedToProject', { title: project.title }))
  expect(body).toEqual({ paper_id: paper.id, action: 'add', revision: 3, request_id: expect.stringMatching(/^[\da-f]{32}$/) })
  fireEvent.click(nav.getByRole('button', { name: t('tab.projects') }))
  const shelf = within(view.getByRole('region', { name: t('shelf.title') }))
  expect(await shelf.findByText(paper.title)).toBeTruthy()
})
