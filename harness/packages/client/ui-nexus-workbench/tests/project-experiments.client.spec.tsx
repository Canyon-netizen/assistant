// @vitest-environment jsdom
import { cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { confirmationFields, type ExperimentCard, type ExperimentRunReceipt } from '../src/client/experiment-api.ts'
import { en } from '../src/client/locales.ts'
import type { ProjectPlan } from '../src/client/project-plan-api.ts'
import { ProjectEvidencePanel } from '../src/client/tabs/ProjectEvidencePanel.tsx'
import { ProjectPlansPanel } from '../src/client/tabs/ProjectPlansPanel.tsx'

afterEach(cleanup)

const projectId = 'a'.repeat(32)
const planId = 'b'.repeat(32)
const explorationId = 'c'.repeat(32)
const planPath = '/research-projects/' + projectId + '/plans'
const experimentPath = planPath + '/' + planId + '/experiment'
const t = ((key: keyof typeof en, values?: Record<string, string>) =>
  en[key].replace(/\{(\w+)\}/g, (match, name: string) => values?.[name] ?? match)) as React.ComponentProps<typeof ProjectPlansPanel>['t']

const plan: ProjectPlan = {
  id: planId, project_id: projectId, revision: 2, project_revision: 2, state: 'approved',
  project_status: 'active', stale: false, body: null, tasks: [],
  project: { title: 'Stratification', objective: 'Reproduce the split comparison' },
  origin: { exploration: { id: explorationId, direction_index: 0, phase: 'pilot', title: 'Same-task comparison' } },
}

const card: ExperimentCard = {
  id: planId, project_id: projectId, exploration_id: explorationId, state: 'draft', revision: 1, evidence: [],
  protocol: {
    question: 'Compare two group splits', hypothesis: 'Stratification reduces the frequency gap.',
    data_and_split: 'Use the same data', baseline_and_controls: 'Random split with the same group size',
    primary_metric: 'Absolute frequency gap', budget: 'One minute', advance: 'Gap declines',
    stop: 'Baseline gap is zero', inconclusive: 'No recorded metrics', follow_up: 'Repeat on held-out data',
    steps: ['Run baseline', 'Run variant'], data_version: '', code_version: '', baseline_command: '',
    variant_command: '', metric_name: '', metric_unit: '', repetitions: null,
  },
}

function response(data: object, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { 'content-type': 'application/json' } })
}

function open(summary: HTMLElement) {
  const disclosure = summary.parentElement
  if (!(disclosure instanceof HTMLDetailsElement)) throw new Error('Expected a disclosure element')
  disclosure.open = true
  fireEvent(disclosure, new Event('toggle'))
}

it('creates and confirms a card in an approved plan and preserves runs after a failed link', async () => {
  const failed: ExperimentRunReceipt = {
    run_id: 'failed-run', arm: 'variant', repetition: 1, state: 'failed', workflow_status: 'failed',
  }
  let linkAttempts = 0
  const fetcher = vi.fn(async (input: URL | string, init?: RequestInit) => {
    const endpoint = String(input)
    const method = init?.method ?? 'GET'
    if (endpoint.endsWith(planPath)) return response({ plans: [plan] })
    if (endpoint.endsWith(experimentPath)) {
      if (method === 'GET') return response({ card: null, read_only: false })
      if (method === 'POST') return response(card, 201)
      expect(method).toBe('PATCH')
      const patch = JSON.parse(String(init?.body))
      expect(patch).toMatchObject({ state: 'confirmed', revision: 1, protocol: { repetitions: 3 } })
      return response({ ...card, ...patch, revision: 2 })
    }
    expect(endpoint.endsWith(experimentPath + '/runs')).toBe(true)
    if (method === 'POST') {
      expect(JSON.parse(String(init?.body))).toMatchObject({
        arm: 'baseline', revision: 2, run_id: 'measured-run', repetition: 2,
      })
      linkAttempts += 1
      return linkAttempts === 1 ? response({ detail: 'Unavailable' }, 503) : response({}, 201)
    }
    const runs: ExperimentRunReceipt[] = [failed]
    if (linkAttempts === 2) runs.push({
      run_id: 'measured-run', arm: 'baseline', repetition: 2, state: 'measured', workflow_status: 'done',
      metric: { name: 'label_gap', unit: 'pp', value: 100 }, conditions: { dataset: 'fixture-v1', split: 'test' },
      artifact_path: '/fixture/run/metrics.json', execution_environment: 'fixture', code_commit: 'a'.repeat(40),
    })
    return response({ runs, read_only: false })
  })

  const view = render(<ProjectPlansPanel projectId={projectId} fetcher={fetcher} onExplore={vi.fn()}
    onProjectRevision={vi.fn()} t={t} />)
  open(await view.findByText(t('experiment.title')))
  fireEvent.click(await view.findByRole('button', { name: t('experiment.create') }))
  const submit = await view.findByRole('button', { name: t('experiment.confirm') })
  expect(submit.hasAttribute('disabled')).toBe(true)
  for (const field of confirmationFields) {
    fireEvent.change(view.getByLabelText(t(`experiment.${field}`)), { target: { value: 'Recorded ' + field } })
  }
  fireEvent.change(view.getByLabelText(t('experiment.repetitions')), { target: { value: '3' } })
  expect(submit.hasAttribute('disabled')).toBe(false)
  fireEvent.click(submit)
  await view.findByText(t('experiment.confirmedVersion', { version: '2' }))

  open(await view.findByText(t('experiment.runs')))
  expect(await view.findByText(t('experiment.runState.failed'))).toBeTruthy()
  fireEvent.change(view.getByLabelText(t('experiment.runId')), { target: { value: 'measured-run' } })
  fireEvent.change(view.getByLabelText(t('experiment.runRepetition')), { target: { value: '2' } })
  fireEvent.click(view.getByRole('button', { name: t('experiment.linkRun') }))
  expect(await view.findByText(t('experiment.runLinkFailed'))).toBeTruthy()
  expect(view.getByText(t('experiment.runState.failed'))).toBeTruthy()
  fireEvent.click(view.getByRole('button', { name: t('experiment.linkRun') }))
  expect(await view.findByText(t('experiment.runState.measured'))).toBeTruthy()
  expect(view.getByText(/label_gap · 100 pp/)).toBeTruthy()
  expect(view.getByRole('link', { name: t('experiment.openRunArtifact') }).getAttribute('href'))
    .toContain('/workflows/output?')
})

it('keeps an archived approved plan readable and hides mutations', async () => {
  const fetcher = vi.fn(async (input: URL | string, init?: RequestInit) => {
    expect(init?.method).toBeUndefined()
    if (String(input).endsWith(planPath)) return response({ plans: [{ ...plan, project_status: 'archived' }] })
    expect(String(input).endsWith(experimentPath)).toBe(true)
    return response({ card, read_only: true })
  })
  const view = render(<ProjectPlansPanel projectId={projectId} fetcher={fetcher} onExplore={vi.fn()}
    onProjectRevision={vi.fn()} t={t} />)
  open(await view.findByText(t('experiment.title')))
  expect((await view.findByLabelText(t('experiment.question'))).hasAttribute('readonly')).toBe(true)
  expect(view.queryByRole('button', { name: t('experiment.save') })).toBeNull()
  expect(view.queryByRole('button', { name: t('experiment.confirm') })).toBeNull()
})

it('pins an earlier project note version and clears its preview when it is removed', async () => {
  const paper = 'fixture:paper/1'
  const base = '/research-projects/' + projectId
  const confirmedCard: ExperimentCard = {
    ...card, state: 'confirmed', revision: 2, protocol: { ...card.protocol, repetitions: 2 },
  }
  const pin = { paper_id: paper, kind: 'deep-dive', version: 3 }
  const posted: object[] = []
  const fetcher = vi.fn(async (input: URL | string, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost')
    if (url.pathname.endsWith('/evidence-exports/preview')) {
      posted.push(JSON.parse(String(init?.body)))
      return response({ digest: 'saved-selection', manifest: {
        experiment: { id: confirmedCard.id, revision: confirmedCard.revision }, manuscript: null, runs: [],
        reading_notes: [{ ...pin, state: 'stale', excerpt: 'The author annotation.' }],
        issues: [{ kind: 'note_stale', source: paper }],
      } })
    }
    if (url.pathname.endsWith('/paper-reading/project-notes')) {
      expect(url.searchParams.get('project_id')).toBe(projectId)
      expect(url.searchParams.get('paper_id')).toBe(paper)
      return response({ status: 'ok', notes: [{ ...pin, version: 4, content: 'A later annotation.' }] })
    }
    if (url.pathname.endsWith(base + '/papers')) {
      return response({ shelf: { project_id: projectId, items: [
        { paper_id: paper, title: 'Tracked paper', state: 'active' },
        { paper_id: 'withdrawn', title: 'Removed paper', state: 'removed' },
      ] } })
    }
    if (url.pathname.endsWith(base + '/evidence-exports')) return response({ exports: [] })
    if (url.pathname.endsWith('/paper-studio/manuscripts')) return response({ manuscripts: [] })
    throw new Error('Unexpected request ' + url.pathname)
  })
  const view = render(<ProjectEvidencePanel fetcher={fetcher} card={confirmedCard} runs={[]} readOnly={false} t={t} />)
  open(view.getByText(en['evidence.title']))
  open(await view.findByText(en['evidence.notes.title']))
  const picker = await view.findByRole('combobox', { name: en['evidence.notes.paper'] })
  expect(view.queryByRole('option', { name: 'Removed paper' })).toBeNull()
  fireEvent.change(picker, { target: { value: paper } })
  const earlierVersion = await view.findByRole('textbox', { name: /Earlier/ })
  const includeVersion = view.getByRole('button', { name: en['evidence.notes.includeVersion'] })
  fireEvent.change(earlierVersion, { target: { value: '4' } })
  expect(includeVersion.hasAttribute('disabled')).toBe(true)
  fireEvent.change(earlierVersion, { target: { value: String(pin.version) } })
  expect(includeVersion.hasAttribute('disabled')).toBe(false)
  fireEvent.click(includeVersion)
  fireEvent.click(view.getByRole('button', { name: en['evidence.preview'] }))
  expect(await view.findByText('The author annotation.')).toBeTruthy()
  expect(view.getByText(en['evidence.issue.note_stale'], { exact: false })).toBeTruthy()
  expect(posted).toEqual([{ card_id: confirmedCard.id, card_revision: 2, run_ids: [], manuscript: null, reading_notes: [pin] }])

  fireEvent.change(picker, { target: { value: '' } })
  fireEvent.click(await view.findByRole('button', { name: /Remove/ }))
  expect(view.queryByRole('button', { name: en['evidence.save'] })).toBeNull()
  expect(view.queryByText('The author annotation.')).toBeNull()
})
