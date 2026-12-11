// @vitest-environment jsdom
import { cleanup, fireEvent, render, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { NexusWorkbenchPage } from '../src/client/NexusWorkbenchPage.tsx'
import { PaperSearchEvidence } from '../src/client/PaperSearchEvidence.tsx'
import css from '../src/client/NexusWorkbenchPage.module.css'
import { type Fetcher } from '../src/client/api.ts'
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

it('shows the matched section and keeps nearby context distinct from the actual hit', async () => {
  const paper = { id: 'evidence', title: 'Evidence from the original text', abstract: 'The paper abstract.' }
  const passage = '<b>Literal manuscript markup</b>'
  const hit = {
    section: 'Results', text: passage, truncated: true, quotable: false,
    context: { section: 'Discussion', text: 'Readable nearby context.' },
  }
  const fetcher = async (input: string | URL) => {
    const url = new URL(String(input), 'http://localhost/')
    if (url.pathname === '/nexus/status') return statusResponse()
    if (url.pathname === '/nexus/api/papers/stats') return Response.json({ status: 'ok', papers: 1, chunks: 2 })
    if (url.pathname === '/nexus/api/papers' && url.searchParams.has('q')) {
      return Response.json({ status: 'ok', papers: url.searchParams.get('scope') === 'metadata'
        ? [paper] : [{ ...paper, hit }],
      })
    }
    if (url.pathname === '/nexus/api/papers') return Response.json({ status: 'ok', papers: [paper] })
    if (url.pathname === '/nexus/api/papers/evidence') return Response.json(paper)
    return Response.json({ translations: {}, today_todos: [], jobs: [] })
  }
  const view = render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  const nav = within(view.getByRole('navigation', { name: t('title') }))
  fireEvent.click(nav.getByRole('button', { name: t('tab.papers') }))
  await view.findByText(paper.abstract)
  expect(view.queryByText('Search match · Results')).toBeNull()

  fireEvent.change(view.getByRole('searchbox'), { target: { value: 'markup' } })
  fireEvent.click(view.getByRole('button', { name: t('papers.searchButton') }))
  await view.findByText('Search match · Results')
  expect(view.getByText(passage + '…').querySelector('b')).toBeNull()
  expect(view.getByText('Check the original before quoting this excerpt.')).toBeTruthy()
  expect(view.queryByText('Readable nearby context.')).toBeNull()

  fireEvent.click(view.getByRole('button', { name: t('papers.detailShow') }))
  await view.findByText('Nearby text · Discussion')
  expect(view.getByText('Readable nearby context.')).toBeTruthy()
  await view.findByText(paper.abstract)
})

it('shows when the indexed-body total could not be measured', async () => {
  const fetcher: Fetcher = async input => {
    const url = new URL(String(input), 'http://localhost/')
    if (url.pathname === '/nexus/status') return statusResponse()
    if (url.pathname === '/nexus/api/papers/stats') {
      return Response.json({ status: 'ok', papers: 4, chunks: 12, body_grades: null, with_fulltext: 3 })
    }
    if (url.pathname === '/nexus/api/papers') {
      return Response.json({
        status: 'ok', papers: [{ id: 'old-library', title: 'Legacy record', body_grade: null }],
      })
    }
    return Response.json({})
  }
  const view = render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  fireEvent.click(view.getByRole('button', { name: t('tab.papers') }))
  await view.findByText('4 papers · 12 chunks · Indexed body count unavailable')
  const record = (await view.findByRole('heading', { name: 'Legacy record' })).closest('article')!
  expect(within(record).getByText(t('papers.gradeUnknown'))).toBeTruthy()
  expect(within(record).queryByText(t('papers.grade.none'))).toBeNull()
  expect(view.queryByText(/3 full-body indexed/u)).toBeNull()
})

it('does not show a no-matches result when the library cannot be read', async () => {
  const fetcher: Fetcher = async input => {
    const url = new URL(String(input), 'http://localhost/')
    if (url.pathname === '/nexus/status') return statusResponse()
    if (url.pathname === '/nexus/api/papers/stats') {
      return Response.json({ status: 'ok', degraded: true, degraded_kind: 'no_db', papers: 0, chunks: 0 })
    }
    if (url.pathname === '/nexus/api/papers') return Response.json({ status: 'ok', degraded: true, papers: [] })
    return Response.json({})
  }
  const view = render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  fireEvent.click(view.getByRole('button', { name: t('tab.papers') }))
  await view.findByText(t('papers.loadFailed'))
  expect(view.queryByText(t('papers.empty'))).toBeNull()
  expect(view.queryByText(t('papers.partialResults'))).toBeNull()
})

it('hides counts from the old selection while filters update', async () => {
  let resolveFiltered!: (response: Response) => void
  const filtered = new Promise<Response>(resolve => { resolveFiltered = resolve })
  const fetcher: Fetcher = async input => {
    const url = new URL(String(input), 'http://localhost/')
    if (url.pathname === '/nexus/status') return statusResponse()
    if (url.pathname === '/nexus/api/papers') {
      if (url.searchParams.get('added')) return filtered
      return Response.json({
        status: 'ok', papers: [],
        facets: { body_grade: { body: 4, abstract_only: 0, none: 0 }, added: { '2026-12-09': 4 } },
      })
    }
    return Response.json({})
  }
  const view = render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  fireEvent.click(view.getByRole('button', { name: t('tab.papers') }))
  const grades = await view.findByRole('combobox', { name: t('papers.filter.bodyGrade') })
  const oldLabel = t('papers.grade.body') + ' (4)'
  expect(within(grades).getByRole('option', { name: oldLabel })).toBeTruthy()
  expect(within(grades).getByRole('option', { name: t('papers.grade.none') + ' (0)' })).toBeTruthy()
  const date = view.getByRole('combobox', { name: t('papers.filter.added') }) as HTMLSelectElement
  try {
    fireEvent.change(date, { target: { value: '2026-12-09' } })
    expect(view.getByText(t('papers.loading'))).toBeTruthy()
    expect(within(grades).queryByRole('option', { name: oldLabel })).toBeNull()
    expect(date.value).toBe('2026-12-09')
  } finally {
    resolveFiltered(Response.json({
      status: 'ok', papers: [],
      facets: { body_grade: { body: 1, abstract_only: 0, none: 0 }, added: { '2026-12-09': 4 } },
    }))
  }
  await within(grades).findByRole('option', { name: t('papers.grade.body') + ' (1)' })
})

it.each([true, false, undefined])('uses the quote verdict independently of the passage category (%s)', async quotable => {
  const hit = {
    text: 'The reference is discussed here.',
    kind: 'formula',
    ...(quotable === undefined ? {} : { quotable }),
  }
  const view = render(<PaperSearchEvidence hit={hit} expanded={false} t={t as never} />)
  expect(view.getByText(hit.text)).toBeTruthy()
  expect(Boolean(view.queryByText(t('papers.hitCheckOriginal')))).toBe(quotable !== true)
})

it('keeps the backend research ranking, ties and basis when searching the library', async () => {
  const ranked = {
    id: 'ranked', title: 'Ranked paper',
    research: { rank: 2, tied: 7, reasons: ['Official venue evidence'] },
  }
  const unranked = {
    id: 'unranked', title: 'Unranked paper',
    research: { rank: null, tied: 0, reasons: ['No matching research signal'] },
  }
  const fetcher = vi.fn<Fetcher>(async input => {
    const url = new URL(input, 'http://localhost/')
    if (url.pathname === '/nexus/status') return statusResponse()
    if (url.pathname === '/nexus/api/papers/stats') return Response.json({ status: 'ok', papers: 2, chunks: 2 })
    if (url.pathname === '/nexus/api/papers') {
      if (url.searchParams.get('sort') !== 'research') {
        return Response.json({ status: 'ok', papers: [unranked, ranked].map(({ id, title }) => ({ id, title })) })
      }
      const query = url.searchParams.get('q')
      return Response.json({
        status: 'ok', papers: [ranked, unranked], research_focus: ['rl_agents'],
        research_rank: {
          candidates: 10, ranked: 9, unranked: 1, distinct_scores: 3, largest_tie: 7,
          basis_axis_label: query ? 'Alternate evidence basis' : 'Indexed body basis',
          weights: { tag: 0.6, venue: 0.25, basis: query ? 0.2 : 0.15 },
        },
      })
    }
    return Response.json({ translations: {}, today_todos: [], jobs: [] })
  })
  const view = render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  const nav = within(view.getByRole('navigation', { name: t('title') }))
  fireEvent.click(nav.getByRole('button', { name: t('tab.papers') }))
  await view.findByText(unranked.title)

  const sort = view.getByRole('combobox', { name: 'Order' })
  fireEvent.change(sort, { target: { value: 'research' } })
  expect(await view.findByText('Rank 2, tied among 7 papers')).toBeTruthy()
  expect(view.getByText('Unranked')).toBeTruthy()
  expect(view.getByText('Official venue evidence')).toBeTruthy()
  expect(view.getByText('No matching research signal')).toBeTruthy()
  expect(view.getByText(/0.15 × Indexed body basis/)).toBeTruthy()
  expect(view.getByText(/Ranked 9 of 10/)).toBeTruthy()
  expect(view.getByText(/rl_agents/)).toBeTruthy()
  expect(view.getAllByText(/^(Ranked|Unranked) paper$/).map(node => node.textContent))
    .toEqual([ranked.title, unranked.title])

  fireEvent.change(view.getByRole('searchbox'), { target: { value: 'scope example' } })
  fireEvent.click(view.getByRole('button', { name: t('papers.searchButton') }))
  expect(await view.findByText(/0.2 × Alternate evidence basis/)).toBeTruthy()
  const urls = fetcher.mock.calls.map(([input]) => new URL(input, 'http://localhost/'))
  expect(urls.filter(url => url.pathname === '/nexus/api/papers' && url.searchParams.get('sort') === 'research')
    .map(url => url.searchParams.get('scope'))).toEqual(['combined', 'combined'])

  fireEvent.change(sort, { target: { value: '' } })
  await waitFor(() => expect(view.queryByText(/Alternate evidence basis/)).toBeNull())
})

it('explains which matches the full-text index excluded even when metadata finds the paper', async () => {
  const paper = { id: 'metadata-paper', title: 'Paper matched by its title' }
  const fetcher = vi.fn<Fetcher>(async input => {
    const url = new URL(input, 'http://localhost/')
    if (url.pathname === '/nexus/status') return statusResponse()
    if (url.pathname === '/nexus/api/papers/stats') return Response.json({ status: 'ok', papers: 1, chunks: 2 })
    if (url.pathname === '/nexus/api/papers') {
      const query = url.searchParams.get('q')
      if (!query) return Response.json({ papers: [paper] })
      if (url.searchParams.get('scope') === 'metadata') {
        return Response.json({ papers: query === 'title' ? [paper] : [] })
      }
      const hit_summary = query === 'legacy'
        ? { refs_only: 0, body_filter: 'missing test index columns' }
        : { refs_only: 1, body_filter: 'on' }
      return Response.json({ status: 'ok', papers: [], hit_summary })
    }
    return Response.json({ translations: {}, today_todos: [], jobs: [] })
  })
  const view = render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  const nav = within(view.getByRole('navigation', { name: t('title') }))
  fireEvent.click(nav.getByRole('button', { name: t('tab.papers') }))
  await view.findByText(paper.title)

  const search = (query: string) => {
    fireEvent.change(view.getByRole('searchbox'), { target: { value: query } })
    fireEvent.click(view.getByRole('button', { name: t('papers.searchButton') }))
  }
  const excluded = 'The full-text search excluded papers that matched only in references or citation entries (1).'
  const unavailable = 'This index cannot filter references and citation entries from full-text results.'
  search('title')
  expect(await view.findByText(excluded)).toBeTruthy()
  expect(view.getByText(paper.title)).toBeTruthy()
  search('citation-only')
  expect(await view.findByText(t('papers.empty'))).toBeTruthy()
  expect(view.getByText(excluded)).toBeTruthy()
  search('legacy')
  expect(await view.findByText(unavailable)).toBeTruthy()
  expect(view.queryByText(excluded)).toBeNull()
  search('')
  expect(await view.findByText(paper.title)).toBeTruthy()
  expect(view.queryByText(unavailable)).toBeNull()
})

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

it('shows each paper vector state without warning for references skipped by policy', async () => {
  const cases = [
    {
      title: 'References skipped', vector: { state: 'partial', semantic_ok: true, what: 'Body vectors are complete' },
      label: 'Vectors indexed', warning: false,
    },
    {
      title: 'Incomplete body', vector: { state: 'partial', semantic_ok: false, what: 'One body chunk has no vectors' },
      label: 'Some vectors missing', warning: true,
    },
    {
      title: 'Legacy partial state', vector: { state: 'partial' },
      label: 'Some vectors missing', warning: true,
    },
    { title: 'All chunks indexed', vector: { state: 'ok' }, label: 'Vectors indexed', warning: false },
    { title: 'No embeddings', vector: { state: 'none' }, label: 'No vectors indexed', warning: true },
    { title: 'Paper without chunks', vector: { state: 'empty' }, label: 'No text chunks', warning: false },
    { title: 'Unreadable index', vector: { state: 'missing' }, label: 'Vector coverage unknown', warning: false },
    { title: 'Legacy paper without coverage', vector: undefined, label: undefined, warning: false },
  ]
  const papers = cases.map(({ title, vector }, index) => ({
    id: String(index), title, body_grade: 'body', vector,
  }))
  const fetcher = async (input: string | URL) => {
    const url = String(input)
    if (url === 'nexus/status') return statusResponse()
    if (url.startsWith('nexus/api/papers?')) return Response.json({ status: 'ok', papers })
    if (url === 'nexus/api/papers/stats') return Response.json({ status: 'ok', papers: papers.length, chunks: 20 })
    return Response.json({ translations: {}, today_todos: [], jobs: [] })
  }
  const view = render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  const nav = within(view.getByRole('navigation', { name: t('title') }))
  fireEvent.click(nav.getByRole('button', { name: t('tab.papers') }))
  await view.findByRole('heading', { name: cases[0]!.title })

  for (const { title, vector, label, warning } of cases) {
    const heading = view.getByRole('heading', { name: title })
    const card = within(heading.closest('article')!)
    expect(card.getByText('Indexed full text')).toBeTruthy()
    if (!label) {
      expect(card.queryByText(/vectors|vector coverage|no text chunks/i)).toBeNull()
      continue
    }
    const badge = card.getByText(label)
    expect(badge.classList.contains(css.pillWarn!)).toBe(warning)
    expect(badge.getAttribute('title')).toBe(vector?.what ?? null)
  }
})

it.each([
  [{ status: 'never_scanned', alerts: [] }, 'Daily paper scanning has not run yet.'],
  [{ status: 'error', alerts: [] }, 'Could not load paper alerts. Refresh to try again.'],
  [{ status: 'degraded', scan_status: 'paused', alerts: [] }, 'All paper subscriptions are paused.'],
  [{ status: 'degraded', scan_status: 'no_subscription', alerts: [] }, 'No paper subscriptions are configured.'],
  [{ status: 'degraded', scan_status: 'stopped', alerts: [{ id: 'retained', title: 'A retained result' }] },
    'The last paper scan was stopped.'],
  [{ status: 'degraded', alerts: [] }, 'The last paper scan did not complete.'],
  [{ status: 'ok', partial: true, alerts: [{ id: 'partial-hit', title: 'A real partial result' }] },
    'Some search or analysis steps did not complete.'],
  [{ status: 'unrecognized', alerts: [] }, 'The paper alert status is unrecognized. Refresh to try again.'],
])('keeps a non-success alert state visible and refreshable (%j)', async (firstResponse, notice) => {
  let recovered = false
  const fetcher = async (input: string | URL) => {
    const url = String(input)
    if (url === 'nexus/status') return statusResponse()
    if (url === 'nexus/api/proactive/paper-alerts') {
      return Response.json(recovered ? { status: 'ok', alerts: [] } : firstResponse)
    }
    if (url === 'nexus/api/papers/stats') return Response.json({ status: 'ok', papers: 0, chunks: 0 })
    return Response.json({ papers: [], today_todos: [], jobs: [] })
  }
  const view = render(<NexusWorkbenchPage fetcher={fetcher} onStartChat={vi.fn()} t={t as never} />)
  const nav = within(view.getByRole('navigation', { name: t('title') }))
  fireEvent.click(nav.getByRole('button', { name: t('tab.papers') }))
  fireEvent.click(view.getByRole('button', { name: t('papers.sub.alerts') }))
  await view.findByText(notice)
  for (const alert of firstResponse.alerts) await view.findByText(alert.title)
  expect(view.queryByText('No new papers in the last scan.')).toBeNull()

  recovered = true
  fireEvent.click(view.getByRole('button', { name: t('papers.alertsRefresh') }))
  await view.findByText('No new papers in the last scan.')
  expect(view.queryByText(notice)).toBeNull()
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
