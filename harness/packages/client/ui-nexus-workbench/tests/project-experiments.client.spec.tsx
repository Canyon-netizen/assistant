// @vitest-environment jsdom
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ProjectExperimentPanel } from '../src/client/tabs/ProjectExperimentPanel.tsx'
import { TopicPilotHandoff } from '../src/client/tabs/TopicPilotHandoff.tsx'
import { confirmationFields, type ExperimentCard } from '../src/client/experiment-api.ts'
import { en } from '../src/client/locales.ts'

afterEach(cleanup)
const t = ((key: keyof typeof en) => en[key]) as React.ComponentProps<typeof ProjectExperimentPanel>['t']
const pid = 'a'.repeat(32)
const source = 'b'.repeat(32)
const draftProtocol: ExperimentCard['protocol'] = {
  question: 'Defined question', hypothesis: 'Defined hypothesis',
  data_and_split: 'Use the same fixed split.', baseline_and_controls: 'Compare both split strategies.',
  primary_metric: 'Absolute frequency gap', budget: 'Within one CPU minute.',
  advance: 'Advance if the gap falls.', stop: 'Stop if the baseline gap is zero.',
  inconclusive: 'Repeat if the results are inconsistent.', follow_up: 'Repeat on a second dataset.',
  data_version: '', code_version: '', baseline_command: '', variant_command: '', metric_name: '', metric_unit: '',
  steps: ['Baseline', 'Variant'], repetitions: null,
}

function response(data: object, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { 'content-type': 'application/json' } })
}

it('retries saving the same assessed topic to the same active project with its original request ID', async () => {
  const requests: Record<string, unknown>[] = []
  const fetcher = vi.fn(async (_input: URL | string, init?: RequestInit) => {
    if (!init?.method) return response({ projects: [
      { id: pid, title: 'Pilot project', status: 'active' },
      { id: 'c'.repeat(32), title: 'Archived', status: 'archived' },
    ] })
    requests.push(JSON.parse(String(init.body)))
    return requests.length === 1 ? response({ detail: 'Network error' }, 503) : response({ project_id: pid }, 201)
  })
  const view = render(<TopicPilotHandoff fetcher={fetcher} explorationId={source} t={t} />)
  fireEvent.click(view.getByRole('button', { name: en['experiment.createFromTopic'] }))
  const selector = await view.findByRole('combobox')
  expect(view.queryByRole('option', { name: 'Archived' })).toBeNull()
  fireEvent.change(selector, { target: { value: pid } })
  fireEvent.click(view.getByRole('button', { name: en['experiment.createFromTopic'] }))
  expect(await view.findByRole('alert')).toBeTruthy()
  fireEvent.click(view.getByRole('button', { name: en['experiment.createFromTopic'] }))
  expect(await view.findByText(en['experiment.created'])).toBeTruthy()
  expect(requests[0]).toMatchObject({ exploration_id: source })
  expect(requests[0]?.request_id).toMatch(/^[a-f0-9]{32}$/)
  expect(requests[1]).toEqual(requests[0])
})

it('keeps drafts scoped and confirms only with the run details filled in', async () => {
  const card: ExperimentCard = {
    id: 'd'.repeat(32), project_id: pid, exploration_id: source, state: 'draft', revision: 1,
    protocol: draftProtocol, evidence: [{ evidence_id: 'P1', quote: 'Both arms use the same input.', section: 'Method',
      scope: 'direct', paper: { title: 'Evaluation paper' } }],
  }
  const fetcher = vi.fn(async (input: URL | string, init?: RequestInit) => {
    expect(String(input)).toContain('/research-projects/' + pid + '/experiments')
    if (init?.method === 'PATCH') {
      const patch = JSON.parse(String(init.body))
      expect(patch).toMatchObject({ state: 'confirmed', revision: 1, protocol: { repetitions: 3 } })
      return response({ ...card, ...patch, revision: 2 })
    }
    return response({ cards: [card], read_only: false })
  })
  const view = render(<ProjectExperimentPanel fetcher={fetcher} projectId={pid} t={t} />)
  fireEvent.click(await view.findByText(/Defined question · Draft/))
  const confirm = view.getByRole('button', { name: en['experiment.confirm'] }) as HTMLButtonElement
  expect(confirm.disabled).toBe(true)
  for (const field of confirmationFields) {
    fireEvent.change(view.getByLabelText(en[('experiment.' + field) as keyof typeof en]), { target: { value: 'Verified ' + field } })
  }
  fireEvent.change(view.getByLabelText(en['experiment.repetitions']), { target: { value: '3' } })
  expect(confirm.disabled).toBe(false)
  fireEvent.click(confirm)
  await waitFor(() => expect(view.queryByRole('button', { name: en['experiment.confirm'] })).toBeNull())
  expect(view.getByText(/Defined question · Confirmed/)).toBeTruthy()
})
