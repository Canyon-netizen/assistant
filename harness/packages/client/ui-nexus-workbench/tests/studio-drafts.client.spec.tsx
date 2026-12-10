// @vitest-environment jsdom
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import type { NexusManuscriptItem } from '@nexus/dsh-host-nexus-bridge/shared'
import { afterEach, expect, it } from 'vitest'
import type { Fetcher } from '../src/client/api.ts'
import { en } from '../src/client/locales.ts'
import type { ManuscriptDraft } from '../src/client/tabs/manuscript-draft.ts'
import { StudioTab } from '../src/client/tabs/StudioTab.tsx'

afterEach(cleanup)

const t = ((key: keyof typeof en, values: Readonly<Record<string, string>> = {}) =>
  en[key].replace(/\{(\w+)\}/gu, (match, arg: string) => values[arg] ?? match)) as React.ComponentProps<typeof StudioTab>['t']
const manuscript: NexusManuscriptItem = {
  id: 'ms_test',
  title: 'Manuscript under review',
  revision: 1,
  sections: { abstract: 'Original abstract', introduction: 'Original introduction' },
}
const listPath = '/nexus/api/paper-studio/manuscripts'
const detailPath = listPath + '/' + manuscript.id
const noop = () => undefined

function studio(fetcher: Fetcher, manuscriptDrafts: Map<string, ManuscriptDraft>) {
  return <StudioTab fetcher={fetcher} manuscriptDrafts={manuscriptDrafts} onStartChat={noop} onOpenImTab={noop} t={t} />
}

it('keeps unsaved text when the editor is collapsed and the Studio is remounted', async () => {
  const fetcher: Fetcher = async (input) => {
    const path = new URL(input, 'http://localhost').pathname
    if (path === listPath) return Response.json({ manuscripts: [manuscript] })
    if (path === detailPath) return Response.json({ manuscript })
    return Response.json({})
  }
  const drafts = new Map<string, ManuscriptDraft>()
  const view = render(studio(fetcher, drafts))
  fireEvent.click(await view.findByRole('button', { name: en['studio.editBtn'] }))
  const editor = await view.findByRole('textbox', { name: 'Edit abstract' })
  fireEvent.change(editor, { target: { value: 'An unsaved abstract' } })
  expect(view.getByText(en['studio.unsavedDraft'])).toBeTruthy()
  fireEvent.click(view.getByRole('button', { name: en['studio.closeEditorBtn'] }))
  fireEvent.click(view.getByRole('button', { name: en['studio.resumeDraft'] }))
  expect(await view.findByRole('textbox', { name: 'Edit abstract' })).toHaveProperty('value', 'An unsaved abstract')

  view.rerender(<div />)
  view.rerender(studio(fetcher, drafts))
  fireEvent.click(await view.findByRole('button', { name: en['studio.resumeDraft'] }))
  expect(await view.findByRole('textbox', { name: 'Edit abstract' })).toHaveProperty('value', 'An unsaved abstract')
})

it('requires review of a concurrent update before saving retained changes against the latest revision', async () => {
  let current = manuscript
  const writes: Array<{ expected_revision: number; sections: Record<string, string> }> = []
  const fetcher: Fetcher = async (input, init) => {
    const path = new URL(input, 'http://localhost').pathname
    if (path === listPath) return Response.json({ manuscripts: [current] })
    if (path !== detailPath) return Response.json({})
    if (init?.method === 'PUT') {
      const change = JSON.parse(String(init.body)) as typeof writes[number]
      writes.push(change)
      if (change.expected_revision !== current.revision) return Response.json({ detail: 'Revision conflict' }, { status: 409 })
      current = { ...current, revision: 3, sections: change.sections }
    }
    return Response.json({ manuscript: current })
  }
  const drafts = new Map<string, ManuscriptDraft>()
  const view = render(studio(fetcher, drafts))
  fireEvent.click(await view.findByRole('button', { name: en['studio.editBtn'] }))
  fireEvent.change(await view.findByRole('textbox', { name: 'Edit abstract' }), { target: { value: 'My abstract' } })
  current = { ...current, revision: 2, sections: { abstract: 'Other abstract', introduction: 'Other introduction' } }
  fireEvent.click(view.getByRole('button', { name: en['studio.saveMsBtn'] }))
  expect((await view.findByRole('alert')).textContent).toBe(en['studio.saveConflict'])
  expect(view.getByRole('textbox', { name: 'Edit abstract' })).toHaveProperty('value', 'My abstract')
  expect(view.getByRole('button', { name: en['studio.saveMsBtn'] })).toHaveProperty('disabled', true)
  expect(await view.findByText('View saved abstract (v2)')).toBeTruthy()
  fireEvent.click(view.getByRole('button', { name: en['studio.continueDraft'] }))
  fireEvent.click(view.getByRole('button', { name: en['studio.saveMsBtn'] }))

  await waitFor(() => expect(writes.map(write => write.expected_revision)).toEqual([1, 2]))
  expect(writes[1]?.sections).toEqual({ abstract: 'My abstract', introduction: 'Other introduction' })
  await waitFor(() => expect(view.queryByText(en['studio.unsavedDraft'])).toBeNull())
  view.rerender(<div />)
  view.rerender(studio(fetcher, drafts))
  fireEvent.click(await view.findByRole('button', { name: en['studio.editBtn'] }))
  expect(await view.findByRole('textbox', { name: 'Edit abstract' })).toHaveProperty('value', 'My abstract')
})
