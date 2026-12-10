// @vitest-environment jsdom
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Fetcher } from '../src/client/api.ts'
import { en } from '../src/client/locales.ts'
import { StudioTab } from '../src/client/tabs/StudioTab.tsx'

afterEach(cleanup)

const t = ((key: keyof typeof en, values: Readonly<Record<string, string>> = {}) =>
  en[key].replace(/\{(\w+)\}/gu, (match, arg: string) => values[arg] ?? match)) as React.ComponentProps<typeof StudioTab>['t']
const manuscript = {
  id: 'ms_test',
  title: 'Manuscript under review',
  revision: 21,
  sections: { abstract: 'This method proves that the result always holds.' },
}
const listPath = '/nexus/api/paper-studio/manuscripts'
const detailPath = listPath + '/' + manuscript.id

function reply(value: object, status = 200): Response {
  return new Response(JSON.stringify(value), { status, headers: { 'content-type': 'application/json' } })
}

async function renderManuscripts(handle?: (url: URL, method: string) => Response | undefined) {
  const fetcher = vi.fn<Fetcher>(async (input, init) => {
    const url = new URL(input, 'http://localhost')
    const given = handle?.(url, init?.method ?? 'GET')
    if (given) return given
    if (url.pathname === listPath) return reply({ manuscripts: [manuscript] })
    if (url.pathname === detailPath) return reply({ manuscript })
    return reply({})
  })
  const noop = () => undefined
  const view = render(<StudioTab fetcher={fetcher} onStartChat={noop} onOpenImTab={noop} t={t} />)
  await view.findByRole('heading', { name: manuscript.title })
  return view
}

describe('Paper Studio manuscript actions', () => {
  it('requests the ZIP variant from the manuscript export route', async () => {
    const view = await renderManuscripts()
    const link = view.getByRole('link', { name: en['studio.exportZipBtn'] })
    expect(link.getAttribute('href')).toBe('nexus/api/paper-studio/manuscripts/ms_test/export?format=zip')
    expect(link.hasAttribute('download')).toBe(true)
  })

  it('reports the number of critiques returned by offline review', async () => {
    const view = await renderManuscripts((url, method) => {
      if (url.pathname === detailPath + '/redteam' && method === 'POST') {
        return reply({ critiques: [{
          target_excerpt: manuscript.sections.abstract,
          proposed_replacement: 'The results suggest that the method holds under these conditions.',
          reason: 'State which experiments support the claim.',
          diff_text: '--- a/abstract.tex\n+++ b/abstract.tex',
        }] })
      }
    })
    fireEvent.click(view.getByRole('button', { name: en['studio.editBtn'] }))
    fireEvent.click(await view.findByRole('button', { name: en['studio.offlineRedteamBtn'] }))
    expect(await view.findByText('Offline review suggestions for abstract (1)')).toBeTruthy()
  })

  it('deletes the displayed revision and removes the manuscript from the list', async () => {
    const revisions: Array<string | null> = []
    const view = await renderManuscripts((url, method) => {
      if (url.pathname === detailPath && method === 'DELETE') {
        const revision = url.searchParams.get('expected_revision')
        revisions.push(revision)
        return revision === '21' ? reply({ deleted: manuscript.id }) : reply({ detail: 'Expected a revision' }, 422)
      }
    })
    fireEvent.click(view.getByRole('button', { name: en['studio.deleteMsBtn'] }))
    await waitFor(() => expect(view.queryByRole('heading', { name: manuscript.title })).toBeNull())
    expect(revisions).toEqual(['21'])
  })

  it('keeps the manuscript and shows the updated revision when deletion conflicts', async () => {
    let serverRevision = 21
    const view = await renderManuscripts((url, method) => {
      if (url.pathname === listPath) return reply({ manuscripts: [{ ...manuscript, revision: serverRevision }] })
      if (url.pathname === detailPath && method === 'DELETE') {
        serverRevision = 22
        return reply({ detail: 'Revision conflict' }, 409)
      }
    })
    fireEvent.click(view.getByRole('button', { name: en['studio.deleteMsBtn'] }))
    expect((await view.findByRole('alert')).textContent).toContain('This manuscript has changed.')
    expect(await view.findByText(/rev v22/i)).toBeTruthy()
    expect(view.getByRole('heading', { name: manuscript.title })).toBeTruthy()
  })

  it('reports a failed deletion and keeps the manuscript available to retry', async () => {
    const view = await renderManuscripts((url, method) => {
      if (url.pathname === detailPath && method === 'DELETE') return reply({ detail: 'Unavailable' }, 503)
    })
    fireEvent.click(view.getByRole('button', { name: en['studio.deleteMsBtn'] }))
    expect((await view.findByRole('alert')).textContent).toBe('Could not delete the manuscript. Try again.')
    expect(view.getByRole('heading', { name: manuscript.title })).toBeTruthy()
    expect(view.getByRole('button', { name: en['studio.deleteMsBtn'] }).hasAttribute('disabled')).toBe(false)
  })
})
