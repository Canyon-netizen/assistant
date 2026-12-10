// @vitest-environment jsdom
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { PaperReadingPanel } from '../src/client/tabs/PaperReadingPanel.tsx'
import { en } from '../src/client/locales.ts'

afterEach(cleanup)
const t = ((key: keyof typeof en) => en[key]) as React.ComponentProps<typeof PaperReadingPanel>['t']

function reply(value: object, status = 200): Response {
  return new Response(JSON.stringify(value), { status, headers: { 'content-type': 'application/json' } })
}

describe('paper reading panel', () => {
  it('displays an indexed section, saves a new note version, and checks exact evidence', async () => {
    const writes: object[] = []
    const quotation = 'Baseline evaluation uses three data sets.'
    const fetcher = vi.fn(async (input: string | URL, init?: RequestInit) => {
      const url = new URL(input, 'http://localhost')
      if (url.pathname.endsWith('/fulltext')) {
        expect(url.searchParams.get('paper_id')).toBe('hep-th/9901001v2')
        return reply({ status: 'ok', text: quotation, sections: ['Methods'] })
      }
      if (init?.method === 'POST') writes.push(JSON.parse(String(init.body)))
      if (url.pathname.endsWith('/claims/check')) {
        return reply({ status: 'ok', location: 'located', verdict: 'unknown', quotation })
      }
      if (init?.method === 'POST') return reply({ created_at: 'next' })
      return reply({ status: 'ok', notes: [{ kind: 'deep-dive', content: 'Existing note', created_at: 'original' }] })
    })
    const view = render(<PaperReadingPanel fetcher={fetcher} paperId="hep-th/9901001v2" t={t} />)
    fireEvent.click(view.getByRole('button', { name: 'Indexed text' }))
    expect(await view.findByText(quotation)).toBeTruthy()
    fireEvent.change(view.getByLabelText('Section'), { target: { value: 'Methods' } })
    await waitFor(() => expect(fetcher.mock.calls.some(([url]) => String(url).includes('section=Methods'))).toBe(true))

    fireEvent.click(view.getByRole('button', { name: 'Notes' }))
    fireEvent.change(await view.findByLabelText('Note type'), { target: { value: 'deep-dive' } })
    fireEvent.change(view.getByLabelText('Reading notes'), { target: { value: 'Reviewed note' } })
    fireEvent.click(view.getByRole('button', { name: 'Save note' }))
    expect(await view.findByText('Saved a new version.')).toBeTruthy()
    expect(writes[0]).toMatchObject({ content: 'Reviewed note', base_created_at: 'original' })

    fireEvent.click(view.getByRole('button', { name: 'Evidence review' }))
    fireEvent.change(view.getByLabelText('Claim to review'), { target: { value: 'Three data sets were used.' } })
    fireEvent.change(view.getByLabelText('Exact quotation'), { target: { value: quotation } })
    fireEvent.click(view.getByRole('button', { name: 'Check evidence' }))
    expect(await view.findByText(/The quotation occurs once/)).toBeTruthy()
    expect(writes[1]).toMatchObject({ quotation, review_support: false, section: 'Methods' })
  })

  it.each([
    [en['reading.generate'], en['reading.modelPaused']],
    [en['reading.save'], en['reading.noteConflict']],
  ])('shows the correct conflict message for %s', async (button, message) => {
    const fetcher = vi.fn(async (_input: string | URL, init?: RequestInit) => (
      init?.method === 'POST' ? reply({ detail: 'Conflict' }, 409) : reply({ status: 'ok', notes: [] })
    ))
    const view = render(<PaperReadingPanel fetcher={fetcher} paperId="hep-th/9901001v2" t={t} />)
    fireEvent.click(view.getByRole('button', { name: en['reading.notes'] }))
    fireEvent.click(await view.findByRole('button', { name: button }))
    expect((await view.findByRole('alert')).textContent).toBe(message)
  })

  it.each([[], ['Results']].map(sections => ({ sections })))(
    'recovers the whole paper after the selected section disappears ($sections)',
    async ({ sections }) => {
      const initialText = 'Indexed text before a refresh.'
      const refreshedText = 'Indexed text from the refreshed paper.'
      let wholePaperRequests = 0
      const fetcher = vi.fn(async (input: string | URL) => {
        const url = new URL(input, 'http://localhost')
        if (url.searchParams.get('section') === 'Methods') {
          return reply({ status: 'ok', text: '', section_missing: true, sections })
        }
        expect(url.searchParams.get('section')).toBeFalsy()
        wholePaperRequests += 1
        return reply(wholePaperRequests === 1
          ? { status: 'ok', text: initialText, sections: ['Methods'] }
          : { status: 'ok', text: refreshedText, sections })
      })

      const view = render(<PaperReadingPanel fetcher={fetcher} paperId="hep-th/9901001v2" t={t} />)
      fireEvent.click(view.getByRole('button', { name: 'Indexed text' }))
      expect(await view.findByText(initialText)).toBeTruthy()
      fireEvent.change(view.getByLabelText('Section'), { target: { value: 'Methods' } })
      expect(await view.findByText('The selected section is no longer available.')).toBeTruthy()
      expect(view.queryByText('Indexed full text is unavailable.')).toBeNull()
      expect(view.queryByText(initialText)).toBeNull()
      if (sections.length) {
        expect((view.getByLabelText('Section') as HTMLSelectElement).value).toBe('Methods')
      }
      expect(wholePaperRequests).toBe(1)

      fireEvent.click(view.getByRole('button', { name: 'Read entire paper' }))
      expect(await view.findByText(refreshedText)).toBeTruthy()
      expect(view.queryByText('The selected section is no longer available.')).toBeNull()
      expect(wholePaperRequests).toBe(2)
    },
  )

  it('reports unavailable note history and reloads saved notes on retry', async () => {
    const fetcher = vi.fn()
      .mockResolvedValueOnce(reply({ status: 'unavailable', notes: [] }))
      .mockResolvedValueOnce(reply({ status: 'ok', notes: [{
        kind: 'four-part', content: '', created_at: 'original', content_json: { tldr: 'Saved summary' },
      }] }))
    const view = render(<PaperReadingPanel fetcher={fetcher} paperId="hep-th/9901001v2" t={t} />)
    fireEvent.click(view.getByRole('button', { name: en['reading.notes'] }))
    expect((await view.findByRole('alert')).textContent).toBe(en['reading.notesUnavailable'])
    fireEvent.click(view.getByRole('button', { name: en['reading.reloadNotes'] }))
    expect(await view.findByDisplayValue('Saved summary')).toBeTruthy()
    expect(view.queryByRole('alert')).toBeNull()
  })

  it('keeps a conflicting project draft while loading the current version and reopens its abstract reference', async () => {
    const projectId = 'a'.repeat(32)
    const abstract = 'The abstract describes the evaluation.'
    const source = { kind: 'abstract', sha256: 'a'.repeat(64) }
    const first = { kind: 'deep-dive', content: 'Previous version', created_at: 'first', version: 1, source }
    const second = { ...first, content: 'Other window saved this', created_at: 'second', version: 2 }
    let latest = first
    const writes: object[] = []
    const fetcher = vi.fn(async (input: string | URL, init?: RequestInit) => {
      const url = new URL(input, 'http://localhost')
      if (init?.method === 'POST') {
        const payload = JSON.parse(String(init.body))
        expect(payload).toMatchObject({ project_id: projectId, paper_id: 'hep-th/9901001v2', source })
        writes.push(payload)
        if (payload.base_version !== latest.version) return reply({ detail: 'Stale version' }, 409)
        latest = { ...latest, content: payload.content, version: latest.version + 1 }
        return reply(latest)
      }
      expect(url.searchParams.get('project_id')).toBe(projectId)
      if (url.pathname.endsWith('/fulltext')) {
        return reply({ status: 'unavailable', text: '', sections: [], abstract, abstract_ref: source })
      }
      if (url.pathname.endsWith('/project-note-version')) {
        expect(url.searchParams.get('version')).toBe('1')
        return reply(first)
      }
      expect(url.pathname.endsWith('/project-notes')).toBe(true)
      return reply({ status: 'ok', notes: [latest] })
    })
    const view = render(<PaperReadingPanel fetcher={fetcher} paperId="hep-th/9901001v2" projectId={projectId} t={t} />)
    fireEvent.click(view.getByRole('button', { name: en['reading.notes'] }))
    fireEvent.change(await view.findByLabelText('Note type'), { target: { value: 'deep-dive' } })
    expect(view.getByDisplayValue(first.content)).toBeTruthy()
    fireEvent.change(view.getByLabelText('Reading notes'), { target: { value: 'My unsaved edit' } })
    latest = second
    fireEvent.click(view.getByRole('button', { name: en['reading.save'] }))
    expect((await view.findByRole('alert')).textContent).toBe(en['reading.projectNoteConflict'])
    fireEvent.click(view.getByRole('button', { name: en['reading.reloadKeepDraft'] }))
    expect(await view.findByText(second.content)).toBeTruthy()
    expect(view.getByDisplayValue('My unsaved edit')).toBeTruthy()

    fireEvent.click(view.getByRole('button', { name: en['reading.olderVersion'] }))
    expect(await view.findByText(first.content)).toBeTruthy()
    const history = view.getByRole('region', { name: en['reading.savedVersions'] })
    const sourceButton = [...history.querySelectorAll('button')].find(button =>
      button.textContent === en['reading.openSource'])
    expect(sourceButton).toBeTruthy()
    fireEvent.click(sourceButton!)
    expect(await view.findByText(abstract)).toBeTruthy()
    expect(view.getByText(en['reading.abstractOnly'])).toBeTruthy()

    fireEvent.click(view.getByRole('button', { name: en['reading.notes'] }))
    expect(view.getByDisplayValue('My unsaved edit')).toBeTruthy()
    fireEvent.click(view.getByRole('button', { name: en['reading.save'] }))
    expect(await view.findByText(en['reading.saved'])).toBeTruthy()
    expect(writes).toMatchObject([{ base_version: 1 }, { base_version: 2, content: 'My unsaved edit' }])
  })

  it('opens a verified section in Agent and prevents widening a missing selection', async () => {
    const projectId = 'a'.repeat(32)
    const paperId = 'hep-th/9901001v2'
    const source = { kind: 'indexed', section: 'Methods', sha256: 'c'.repeat(64) }
    const fetcher = vi.fn(async (input: string | URL) => {
      const url = new URL(input, 'http://localhost')
      if (url.searchParams.get('section') === 'Methods') {
        expect(url.searchParams.get('exact_section')).toBe('true')
        return reply({ status: 'ok', text: 'Verified methods passage.', sections: ['Methods', 'Results'], text_ref: source })
      }
      if (url.searchParams.get('section') === 'Results') {
        return reply({ status: 'ok', text: '', sections: [], section_missing: true })
      }
      return reply({ status: 'ok', text: 'Whole paper passage.', sections: ['Methods', 'Results'] })
    })
    const open = vi.fn(async () => {})
    const translate = (key: keyof typeof en, params?: Record<string, string>) =>
      Object.entries(params ?? {}).reduce((value, [name, replacement]) =>
        value.replaceAll('{' + name + '}', replacement), en[key])
    const view = render(<PaperReadingPanel fetcher={fetcher} paperId={paperId} projectId={projectId}
      onOpenReadingSession={open} t={translate as typeof t} />)
    fireEvent.click(view.getByRole('button', { name: 'Indexed text' }))
    await view.findByText('Whole paper passage.')
    fireEvent.change(view.getByLabelText('Section'), { target: { value: 'Methods' } })
    await view.findByText('Verified methods passage.')
    fireEvent.click(view.getByRole('button', { name: 'Read section in Agent' }))
    await waitFor(() => expect(open).toHaveBeenCalledWith({
      fetcher, projectId, paperId, source,
      prompt: expect.stringMatching(/section "Methods".*exact_section set to true/),
    }))

    fireEvent.change(view.getByLabelText('Section'), { target: { value: 'Results' } })
    expect((await view.findByText('The selected section is no longer available.')).getAttribute('role')).toBe('status')
    expect(view.queryByRole('alert')).toBeNull()
    const unavailable = view.getByRole('button', { name: 'Read section in Agent' }) as HTMLButtonElement
    expect(unavailable.disabled).toBe(true)
    expect(open).toHaveBeenCalledTimes(1)
    fireEvent.click(view.getByRole('button', { name: 'Read entire paper' }))
    await view.findByText('Whole paper passage.')
    expect(view.getByRole('button', { name: en['reading.agent'] })).toBeTruthy()
  })

  it('opens Agent reading only with an explicit project and exact paper identity', async () => {
    const projectId = 'a'.repeat(32)
    const paperId = 'hep-th/9901001v2'
    const fetcher = vi.fn()
    const open = vi.fn(async () => {})
    const view = render(<PaperReadingPanel fetcher={fetcher} paperId={paperId} projectId={projectId}
      onOpenReadingSession={open} t={t} />)
    fireEvent.click(view.getByRole('button', { name: en['reading.agent'] }))
    await waitFor(() => expect(open).toHaveBeenCalledWith({
      fetcher, projectId, paperId, prompt: en['reading.agentPrompt'],
    }))
    expect(fetcher).not.toHaveBeenCalled()
    view.rerender(<PaperReadingPanel fetcher={fetcher} paperId={paperId} onOpenReadingSession={open} t={t} />)
    expect(view.queryByRole('button', { name: en['reading.agent'] })).toBeNull()
  })
})
