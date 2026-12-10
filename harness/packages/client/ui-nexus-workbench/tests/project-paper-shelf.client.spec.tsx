// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { en } from '../src/client/locales.ts'
import type { CollectProjectPaperRequest, ProjectShelfItem } from '../src/client/project-papers-api.ts'
import { ProjectPaperShelfPanel } from '../src/client/tabs/ProjectPaperShelfPanel.tsx'
import { ProjectsTab } from '../src/client/tabs/ProjectsTab.tsx'

afterEach(cleanup)

const t = ((key: keyof typeof en) => en[key]) as React.ComponentProps<typeof ProjectsTab>['t']
const paper = { id: 'hep-th/9901001v2', title: 'A baseline for local testing', title_zh: '' }
const removed: ProjectShelfItem = {
  paper_id: paper.id,
  title: paper.title,
  title_at_add: paper.title,
  note: 'Existing project note',
  state: 'removed',
  reading_status: 'reading',
  paper_state: 'available',
}

function reply(value: object, status = 200): Response {
  return new Response(JSON.stringify(value), { status, headers: { 'content-type': 'application/json' } })
}

function shelf(id: string, revision: number, items: readonly ProjectShelfItem[] = []): Response {
  return reply({ status: 'ok', shelf: {
    project_id: id, project_status: 'active', revision, items, library_state: 'ok',
  } })
}

function search(id: string, query: string, papers = [paper]): Response {
  return reply({ status: 'ok', project_id: id, query, offset: 0, limit: 20, total: papers.length, papers })
}

function runSearch(panel: ReturnType<typeof within>, term: string): void {
  fireEvent.change(panel.getByRole('searchbox', { name: en['shelf.searchLabel'] }), { target: { value: term } })
  fireEvent.click(panel.getByRole('button', { name: en['shelf.search'], exact: true }))
}

describe('project paper shelf', () => {
  it('collects locally into one project and reads the saved entry when reopened', async () => {
    let collected = false
    const writes: CollectProjectPaperRequest[] = []
    const fetcher = vi.fn(async (input: string | URL, init?: RequestInit) => {
      const url = new URL(input, 'http://localhost')
      if (url.pathname.endsWith('/research-projects')) {
        return reply({ projects: [{ id: 'a', title: 'Project A' }, { id: 'b', title: 'Project B' }] })
      }
      const id = url.pathname.includes('/a/') ? 'a' : 'b'
      if (url.pathname.endsWith('/papers/search')) {
        return search(id, url.searchParams.get('q') || '')
      }
      if (init?.method === 'POST') {
        const request = JSON.parse(String(init.body)) as CollectProjectPaperRequest
        writes.push(request)
        collected = true
        return reply({ receipt: { ...request, project_id: id } })
      }
      return id === 'a' && collected
        ? shelf(id, 5, [{ ...removed, state: 'active', reading_status: 'unread', note: '' }])
        : shelf(id, 4)
    })
    const view = render(<ProjectsTab fetcher={fetcher} onExplore={() => undefined} onStartChat={() => undefined} t={t} />)
    const projectA = within((await view.findByText('Project A')).closest('article')!)
    const projectB = within(view.getByText('Project B').closest('article')!)
    fireEvent.click(projectA.getByRole('button', { name: en['shelf.title'] }))
    expect(await projectA.findByText(en['shelf.empty'])).toBeTruthy()

    const panel = within(projectA.getByRole('region', { name: en['shelf.title'] }))
    runSearch(panel, 'baseline & local')
    const collect = await panel.findByRole('button', { name: en['shelf.add'] })
    fireEvent.click(collect)
    fireEvent.click(collect)
    expect(await panel.findByText(en['shelf.collected'])).toBeTruthy()
    expect(writes).toEqual([{ action: 'add', paper_id: paper.id, revision: 4, request_id: expect.stringMatching(/^[a-f0-9]{32}$/u) }])
    expect(fetcher.mock.calls.some(([url]) => new URL(url, 'http://localhost').searchParams.get('q') === 'baseline & local')).toBe(true)

    fireEvent.click(projectB.getByRole('button', { name: en['shelf.title'] }))
    expect(await projectB.findByText(en['shelf.empty'])).toBeTruthy()
    expect(projectA.queryByRole('region', { name: en['shelf.title'] })).toBeNull()
    expect(projectB.queryByText(paper.title)).toBeNull()

    fireEvent.click(projectA.getByRole('button', { name: en['shelf.title'] }))
    expect(await projectA.findByText(paper.title)).toBeTruthy()
    expect(projectA.getByText(en['shelf.reading.unread'])).toBeTruthy()
  })

  it('reloads an outdated revision and restores a removed paper with its saved note', async () => {
    let revision = 9
    let saved: ProjectShelfItem = removed
    const writes: CollectProjectPaperRequest[] = []
    const fetcher = vi.fn(async (input: string | URL, init?: RequestInit) => {
      const url = new URL(input, 'http://localhost')
      if (url.pathname.endsWith('/papers/search')) return search('a', 'baseline')
      if (init?.method === 'POST') {
        const request = JSON.parse(String(init.body)) as CollectProjectPaperRequest
        writes.push(request)
        if (revision === 9) {
          revision += 1
          return reply({ detail: 'Revision conflict' }, 409)
        }
        saved = { ...saved, state: 'active' }
        revision += 1
        return reply({ receipt: { ...request, project_id: 'a' } })
      }
      expect(url.searchParams.get('include_removed')).toBe('true')
      return shelf('a', revision, [saved])
    })
    const view = render(<ProjectPaperShelfPanel id="shelf-a" projectId="a" fetcher={fetcher} t={t} />)
    await view.findByText(en['shelf.empty'])
    runSearch(view, 'baseline')
    fireEvent.click(await view.findByRole('button', { name: en['shelf.restore'] }))
    expect((await view.findByRole('alert')).textContent).toBe(en['shelf.save.conflict'])
    await waitFor(() => expect((view.getByRole('button', { name: en['shelf.restore'] }) as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(view.getByRole('button', { name: en['shelf.restore'] }))
    expect(await view.findByText('Existing project note')).toBeTruthy()
    expect(view.getByText(en['shelf.reading.reading'])).toBeTruthy()
    expect(writes.map(({ revision: used, action }) => [used, action])).toEqual([[9, 'restore'], [10, 'restore']])
  })

  it('reuses a receipt request ID when retrying an unconfirmed addition', async () => {
    const writes: CollectProjectPaperRequest[] = []
    const fetcher = vi.fn(async (url: string | URL, init?: RequestInit) => {
      if (String(url).includes('/papers/search?')) return search('a', 'baseline')
      if (init?.method === 'POST') {
        const request = JSON.parse(String(init.body)) as CollectProjectPaperRequest
        writes.push(request)
        if (writes.length === 1) throw new Error('Connection lost')
        return reply({ receipt: { ...request, project_id: 'a' } })
      }
      return writes.length === 2 ? shelf('a', 6, [{ ...removed, state: 'active' }]) : shelf('a', 5)
    })
    const view = render(<ProjectPaperShelfPanel id="shelf-a" projectId="a" fetcher={fetcher} t={t} />)
    await view.findByText(en['shelf.empty'])
    runSearch(view, 'baseline')
    fireEvent.click(await view.findByRole('button', { name: en['shelf.add'] }))
    expect((await view.findByRole('alert')).textContent).toBe(en['shelf.save.failed'])
    await waitFor(() => expect((view.getByRole('button', { name: en['shelf.add'] }) as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(view.getByRole('button', { name: en['shelf.add'] }))
    expect(await view.findByText(en['shelf.collected'])).toBeTruthy()
    expect(writes).toHaveLength(2)
    expect(writes[0]).toEqual(writes[1])
  })

  it('distinguishes a shelf error, a missing source, and an empty successful search', async () => {
    let attempt = 0
    const fetcher = vi.fn(async (url: string | URL) => {
      if (String(url).includes('/papers/search?')) return search('a', 'no match', [])
      attempt += 1
      return attempt === 1
        ? reply({ detail: 'Offline' }, 503)
        : shelf('a', 4, [{ ...removed, title: null, state: 'active', paper_state: 'missing' }])
    })
    const view = render(<ProjectPaperShelfPanel id="shelf-a" projectId="a" fetcher={fetcher} t={t} />)
    const alert = await view.findByRole('alert')
    expect(alert.textContent).toBe(en['tabLoad.failed'])
    expect(view.queryByText(en['shelf.empty'])).toBeNull()
    fireEvent.click(view.getByRole('button', { name: en['action.refresh'] }))
    expect(await view.findByText(paper.title)).toBeTruthy()
    expect(view.getByText(new RegExp(en['shelf.source.missing']))).toBeTruthy()
    runSearch(view, 'no match')
    expect(await view.findByText(en['shelf.noMatches'])).toBeTruthy()
    expect(view.queryByRole('alert')).toBeNull()
  })

  it('ignores a superseded search that finishes after the newer search', async () => {
    let first: ((reply: Response) => void) | undefined
    const slow = new Promise<Response>(resolve => { first = resolve })
    const fetcher = vi.fn(async (input: string | URL) => {
      const url = new URL(input, 'http://localhost')
      const query = url.searchParams.get('q')
      if (query === 'old') return slow
      return query === 'new' ? search('a', query, []) : shelf('a', 2)
    })
    const view = render(<ProjectPaperShelfPanel id="shelf-a" projectId="a" fetcher={fetcher} t={t} />)
    await view.findByText(en['shelf.empty'])
    runSearch(view, 'old')
    runSearch(view, 'new')
    expect(await view.findByText(en['shelf.noMatches'])).toBeTruthy()
    await act(async () => { first?.(search('a', 'old')) })
    expect(view.queryByText(paper.title)).toBeNull()
  })
})
