// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import type { ComponentProps } from 'react'
import { ProjectsTab } from '../src/client/tabs/ProjectsTab.tsx'
import type { Fetcher } from '../src/client/api.ts'
import { en } from '../src/client/locales.ts'

afterEach(cleanup)

const t = ((key: keyof typeof en) => en[key]) as ComponentProps<typeof ProjectsTab>['t']
const noop = () => undefined
const projectId = 'a'.repeat(32)
const projectsRoute = 'nexus/api/research-projects'
const draftRoute = projectsRoute + '/objective-draft'
const proposal = {
  status: 'ok', objective: 'Compare the two calibration procedures.\nMeasure repeatability.',
  highlights: ['Define the reference instrument.'], provider: 'ollama', model: 'demo-model',
}

function open(fetcher: Fetcher) {
  return render(<ProjectsTab fetcher={fetcher} t={t} onExplore={noop} onStartChat={noop} />)
}

it('previews a generated objective, and creates a project only after explicit adoption and submission', async () => {
  const fetcher = vi.fn<Fetcher>(async (input, init) => {
    if (String(input) === draftRoute) return Response.json(proposal)
    if (String(input) === projectsRoute && init?.method === 'POST') return Response.json({
      project: { id: projectId, title: 'Calibration comparison' },
    }, { status: 201 })
    return Response.json({ projects: [] })
  })
  const view = open(fetcher)
  fireEvent.change(view.getByRole('textbox', { name: en['projects.newTitlePlaceholder'] }), {
    target: { value: 'Calibration comparison' },
  })
  const objective = view.getByRole('textbox', { name: 'Research objective' }) as HTMLTextAreaElement
  fireEvent.click(view.getByRole('button', { name: 'Draft with AI' }))
  await view.findByText('Define the reference instrument.')
  expect(objective.value).toBe('')
  expect(fetcher.mock.calls.filter(([input, init]) => String(input) === projectsRoute && init?.method === 'POST')).toHaveLength(0)
  const draftRequest = fetcher.mock.calls.find(([input]) => String(input) === draftRoute)
  expect(JSON.parse(String(draftRequest?.[1]?.body))).toEqual({
    draft_text: 'Calibration comparison', title: 'Calibration comparison', stage: 'literature',
  })
  fireEvent.click(view.getByRole('button', { name: 'Use draft in form' }))
  expect(objective.value).toBe(proposal.objective)
  expect(document.activeElement).toBe(objective)
  fireEvent.click(view.getByRole('button', { name: en['projects.createBtn'] }))
  const saved = fetcher.mock.calls.find(([input, init]) => String(input) === projectsRoute && init?.method === 'POST')
  expect(JSON.parse(String(saved?.[1]?.body))).toMatchObject({ objective: proposal.objective })
  await view.findByText(en['projects.empty'])
})

it('isolates the result from changed input and keeps manual text on failure', async () => {
  let finish!: (response: Response) => void
  const pending = new Promise<Response>(resolve => { finish = resolve })
  let drafts = 0
  const fetcher = vi.fn<Fetcher>(async input => {
    if (String(input) === draftRoute) {
      return ++drafts === 1 ? pending : Response.json({ detail: 'Model unavailable' }, { status: 503 })
    }
    return Response.json({ projects: [] })
  })
  const view = open(fetcher)
  const objective = view.getByRole('textbox', { name: 'Research objective' }) as HTMLTextAreaElement
  fireEvent.change(objective, { target: { value: 'Initial idea' } })
  fireEvent.click(view.getByRole('button', { name: 'Draft with AI' }))
  const draftRequest = fetcher.mock.calls.find(([input]) => String(input) === draftRoute)
  fireEvent.change(objective, { target: { value: 'Revised manually' } })
  await act(async () => finish(Response.json(proposal)))
  expect(draftRequest?.[1]?.signal?.aborted).toBe(true)
  expect(view.queryByText('Define the reference instrument.')).toBeNull()
  fireEvent.click(view.getByRole('button', { name: 'Draft with AI' }))
  await view.findByText('Model unavailable')
  expect(objective.value).toBe('Revised manually')
})

it('uses the existing project context and saves only the accepted text at its revision', async () => {
  const project = { id: projectId, title: 'Lab study', objective: 'Original notes', stage: 'idea', status: 'active', revision: 7 }
  const fetcher = vi.fn<Fetcher>(async (input, init) => {
    if (String(input) === draftRoute) return Response.json(proposal)
    if (init?.method === 'PATCH') return Response.json({ project })
    return Response.json({ projects: [project] })
  })
  const view = open(fetcher)
  const article = (await view.findByRole('heading', { name: 'Lab study' })).closest('article')!
  const card = within(article)
  fireEvent.click(card.getByRole('button', { name: 'Edit objective' }))
  fireEvent.click(card.getByRole('button', { name: 'Draft with AI' }))
  await card.findByText('Define the reference instrument.')
  const draftRequest = fetcher.mock.calls.find(([input]) => String(input) === draftRoute)
  expect(JSON.parse(String(draftRequest?.[1]?.body))).toMatchObject({
    draft_text: 'Original notes', title: 'Lab study', stage: 'idea', project_id: projectId,
  })
  expect(fetcher.mock.calls.some(([, init]) => init?.method === 'PATCH')).toBe(false)
  fireEvent.click(card.getByRole('button', { name: 'Use draft in form' }))
  fireEvent.click(card.getByRole('button', { name: 'Save objective' }))
  const patch = fetcher.mock.calls.find(([, init]) => init?.method === 'PATCH')
  expect(patch?.[0]).toBe(projectsRoute + '/' + projectId)
  expect(JSON.parse(String(patch?.[1]?.body))).toEqual({ objective: proposal.objective, revision: 7 })
  await card.findByRole('button', { name: 'Edit objective' })
})
