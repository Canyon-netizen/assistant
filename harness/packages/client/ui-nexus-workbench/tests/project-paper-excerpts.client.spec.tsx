// @vitest-environment jsdom
import { cleanup, fireEvent, render, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { en } from '../src/client/locales.ts'
import { ProjectPaperExcerptsPanel } from '../src/client/tabs/ProjectPaperExcerptsPanel.tsx'
import { ProjectPaperShelfPanel } from '../src/client/tabs/ProjectPaperShelfPanel.tsx'

afterEach(cleanup)

const t = ((key: keyof typeof en, values: Readonly<Record<string, string | number>> = {}) =>
  en[key].replace(/\{(\w+)\}/gu, (match, arg: string) => String(values[arg] ?? match))) as React.ComponentProps<typeof ProjectPaperShelfPanel>['t']
const projectId = 'a'.repeat(32)
const paperId = 'hep-th/9901001v2'
const quotation = 'Compare the raw evidence <script>content stays text</script>.'

function reply(value: object, status = 200): Response {
  return new Response(JSON.stringify(value), { status, headers: { 'content-type': 'application/json' } })
}

function excerpts(state: 'available' | 'no_chunks' | 'no_match'): Response {
  const items = state === 'available' ? [{
    selection: { chunk_id: 42, start: 4, end: 4 + quotation.length }, section: 'Method', text: quotation, windowed: true,
  }] : []
  return reply({ excerpts: {
    project_id: projectId, paper_id: paperId, query: state === 'no_match' ? 'unmatched' : '',
    limit: 8, offset: 0, total: items.length, items, state,
  } })
}

describe('project paper excerpts', () => {
  it('opens the indexed excerpt from the specific saved paper and shows the raw text, section name, and index offsets', async () => {
    const fetcher = vi.fn(async (input: string | URL) => {
      const url = new URL(input, 'http://localhost')
      if (url.pathname.endsWith('/excerpts')) {
        expect(url.pathname).toContain(`/research-projects/${projectId}/papers/`)
        expect(url.searchParams.get('paper_id')).toBe(paperId)
        return excerpts('available')
      }
      return reply({ shelf: {
        project_id: projectId, project_status: 'active', revision: 4, library_state: 'ok',
        items: [{
          paper_id: paperId, title: 'Paper with evidence', title_at_add: 'Paper with evidence',
          state: 'active', paper_state: 'available', reading_status: 'reading', note: '',
        }],
      } })
    })
    const view = render(<ProjectPaperShelfPanel id="shelf" projectId={projectId} fetcher={fetcher} t={t} />)
    const button = await view.findByRole('button', { name: en['excerpts.open'] })
    fireEvent.click(button)
    const panel = within(view.getByRole('region', { name: en['excerpts.title'] }))
    expect(await panel.findByText(quotation)).toBeTruthy()
    expect(panel.getByText(/Index block 42 · characters 5–/u)).toBeTruthy()
    expect(panel.getByText('Method')).toBeTruthy()
    expect(view.container.querySelector('script')).toBeNull()
    fireEvent.click(button)
    expect(view.queryByRole('region', { name: en['excerpts.title'] })).toBeNull()
  })

  it('distinguishes unavailable source, no index, and no matches', async () => {
    const fetcher = vi.fn()
      .mockResolvedValueOnce(reply({ detail: 'Local source unavailable' }, 503))
      .mockResolvedValueOnce(excerpts('no_chunks'))
      .mockResolvedValueOnce(excerpts('no_match'))
    const view = render(<ProjectPaperExcerptsPanel id="excerpts" projectId={projectId} paperId={paperId} fetcher={fetcher} t={t} />)
    expect((await view.findByRole('alert')).textContent).toBe(en['excerpts.failed'])
    fireEvent.click(view.getByRole('button', { name: en['action.refresh'] }))
    expect(await view.findByText(en['excerpts.no_chunks'])).toBeTruthy()
    fireEvent.change(view.getByRole('searchbox', { name: en['excerpts.filter'] }), { target: { value: 'unmatched' } })
    fireEvent.click(view.getByRole('button', { name: /^Search$/u }))
    expect(await view.findByText(en['excerpts.no_match'])).toBeTruthy()
    const [last] = fetcher.mock.calls.at(-1)!
    expect(new URL(String(last), 'http://localhost').searchParams.get('q')).toBe('unmatched')
  })

  it('reports when the backend rejects an excerpt no longer on the active shelf', async () => {
    const fetcher = vi.fn(async () => reply({ detail: 'Outdated paper' }, 409))
    const view = render(<ProjectPaperExcerptsPanel id="excerpts" projectId={projectId} paperId={paperId} fetcher={fetcher} t={t} />)
    expect((await view.findByRole('alert')).textContent).toBe(en['excerpts.stale'])
    expect(view.queryByText(en['excerpts.no_chunks'])).toBeNull()
  })
})
