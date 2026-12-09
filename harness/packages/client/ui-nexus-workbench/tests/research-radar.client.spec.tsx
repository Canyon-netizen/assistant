// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { en, type NexusWorkbenchKey } from '../src/client/locales.ts'
import { ResearchRadarTab } from '../src/client/tabs/ResearchRadarTab.tsx'

afterEach(cleanup)

const t = (key: NexusWorkbenchKey, params?: Record<string, string>): string => {
  let value: string = en[key]
  for (const [name, param] of Object.entries(params ?? {})) value = value.replaceAll(`{${name}}`, param)
  return value
}

it('reads saved direction progress and promotes proposals only on explicit approval', async () => {
  const proposal = { id: 'qp_0123456789ab', title: 'Robustness study', summary: 'Compare two methods.', status: 'pending' }
  const fetcher = vi.fn(async (input: string | URL, init?: RequestInit) => {
    const url = String(input)
    if (init?.method === 'PATCH') return Response.json({ proposal: { ...proposal, status: 'accepted' } })
    if (url.endsWith('/proposals')) return Response.json({ proposals: [proposal] })
    if (url.endsWith('/iterative-directions')) {
      return Response.json({ directions: [{
        id: 'dir_1', title: 'Evidence', thesis: 'Use sources.', status: 'deepening', current_round: 3,
        rounds: [{ round: 3, stage: 'reflection' }],
      }] })
    }
    if (url.endsWith('/versions')) return Response.json({ versions: [] })
    return Response.json({ items: [] })
  })
  render(<ResearchRadarTab fetcher={fetcher} t={t as never} />)

  await screen.findByText(/Evidence · Round 3/)
  expect(fetcher.mock.calls.every(([, options]) => options?.method === undefined)).toBe(true)
  fireEvent.change(screen.getByLabelText('Decision note'), { target: { value: 'Run comparison' } })
  fireEvent.click(screen.getByRole('button', { name: 'Accept and create task' }))
  await waitFor(() => expect(screen.getByText('Accepted')).toBeTruthy())
  expect(fetcher).toHaveBeenCalledWith('nexus/api/quota-center/proposals/qp_0123456789ab', expect.objectContaining({
    method: 'PATCH',
    body: JSON.stringify({
      status: 'accepted', expected_status: 'pending', decision_note: 'Run comparison', promote_to_task: true,
    }),
  }))
})

it('starts a topic exploration and shows the saved pilot with the evidence behind it', async () => {
  const jobId = '1'.repeat(32)
  const reportId = '2'.repeat(32)
  const topic = 'Building energy forecasting'
  const base = 'nexus/api/discovery'
  const jobs = `${base}/topic-explore/jobs`
  const history = `${base}/topic-explorations`
  const report = {
    exploration_id: reportId, title: topic, topic, status: 'pilot', analysis: 'complete',
    online_search: false, queries: ['building energy forecasting'], source_warnings: [],
    papers: [{ evidence_id: 'P1', title: 'Cross-building forecasting', url: 'https://example.org/paper',
      sources: ['library'], year: 2025, abstract: 'We held out entire buildings.' }],
    findings: [{ evidence_id: 'P1', quote: 'We held out entire buildings.', observation: 'The study tested cross-building transfer.',
      section: '', excerpt_type: 'abstract', scope: 'direct' }],
    directions: [{ question: 'Does normalization improve transfer?', hypothesis: 'Normalization helps.',
      competing_explanation: 'Building size explains the difference.', why_now: 'The same public split can test both.',
      evidence_ids: ['P1'] }],
    gaps: ['Check whether the split file is public.'],
    experiment: {
      data_and_split: 'Hold out entire buildings.', baseline_and_controls: 'Use the same training data and compute.',
      primary_metric: 'Use mean absolute error.', steps: ['Run the baseline.', 'Change only normalization.'],
      budget: 'Two hours.', advance: 'Repeatable gain.', stop: 'The baseline matches the new method.',
      inconclusive: 'Repeat if signs disagree.', follow_up: 'Test another season.',
    },
  }
  let polls = 0
  const fetcher = vi.fn(async (input: string | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === jobs && init?.method === 'POST') {
      return Response.json({ job_id: jobId, title: topic, status: 'running', stage: 'queued', progress: 5 })
    }
    if (url === `${jobs}/${jobId}`) {
      if (polls++ === 0) return new Response('', { status: 503 })
      return Response.json({ job_id: jobId, title: topic, status: 'done', report })
    }
    if (url === `${history}/${reportId}`) return Response.json(report)
    if (url.endsWith('/iterative-directions')) return Response.json({ directions: [] })
    if (url.endsWith('/versions')) return Response.json({ versions: [] })
    if (url.endsWith('/proposals')) return Response.json({ proposals: [] })
    return Response.json({ items: [] })
  })
  render(<ResearchRadarTab fetcher={fetcher} t={t as never} />)
  const explorer = within(screen.getByRole('region', { name: 'Explore a new field' }))
  const field = explorer.getByRole('textbox', { name: 'Field or research question' })
  await waitFor(() => expect((field as HTMLTextAreaElement).disabled).toBe(false))
  fireEvent.change(field, { target: { value: topic } })
  fireEvent.click(explorer.getByRole('checkbox', { name: 'Also search OpenAlex and arXiv' }))
  fireEvent.click(explorer.getByRole('button', { name: 'Start exploration' }))
  await explorer.findByRole('button', { name: 'Cancel exploration' })
  expect(fetcher).toHaveBeenCalledWith(jobs, expect.objectContaining({
    method: 'POST', body: JSON.stringify({ topic, constraints: '', online_search: false, use_llm: true }),
  }))
  fireEvent.click(await explorer.findByRole('button', { name: 'Resume checking progress' }, { timeout: 3000 }))
  const result = within(await explorer.findByRole('article', { name: 'Exploration report' }, { timeout: 3000 }))
  expect(result.getByText('Pilot draft')).toBeTruthy()
  expect(result.getByText('The baseline matches the new method.')).toBeTruthy()
  fireEvent.click(result.getByText('Search and sources (1)'))
  expect(result.getByRole('link', { name: 'Cross-building forecasting' })).toBeTruthy()
  expect(result.getByText('We held out entire buildings.')).toBeTruthy()
  fireEvent.click(result.getByRole('button', { name: 'Use as next topic · Does normalization improve transfer?' }))
  expect((field as HTMLTextAreaElement).value).toBe('Does normalization improve transfer?')
  expect(fetcher.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
  fireEvent.click(explorer.getByText('Exploration history'))
  fireEvent.click(explorer.getByRole('button', { name: topic }))
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith(`${history}/${reportId}`, undefined))
})

it('recovers an active exploration and lets the user cancel it after reopening the radar', async () => {
  const topic = 'Building energy forecasting'
  const jobs = 'nexus/api/discovery/topic-explore/jobs'
  const job = { job_id: '1'.repeat(32), title: topic, status: 'running', stage: 'search', progress: 40 }
  const fetcher = vi.fn(async (input: string | URL) => {
    const url = String(input)
    if (url === jobs) return Response.json({ items: [job] })
    if (url === `${jobs}/${job.job_id}/cancel`) return Response.json({ ...job, status: 'cancelled' })
    if (url.endsWith('/iterative-directions')) return Response.json({ directions: [] })
    if (url.endsWith('/versions')) return Response.json({ versions: [] })
    if (url.endsWith('/proposals')) return Response.json({ proposals: [] })
    return Response.json({ items: [] })
  })
  render(<ResearchRadarTab fetcher={fetcher} t={t as never} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Cancel exploration' }))
  expect(await screen.findByText('Exploration cancelled')).toBeTruthy()
  expect(fetcher.mock.calls.filter(([url]) => String(url).endsWith('/cancel'))).toHaveLength(1)
})

it('can limit exploration to the local library and explain that model analysis was disabled', async () => {
  const topic = 'Local energy forecast'
  const route = 'nexus/api/discovery/topic-explore/jobs'
  const explorationId = 'a'.repeat(32)
  const fetcher = vi.fn(async (input: string | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === route && init?.method === 'POST') {
      const report = {
        exploration_id: explorationId, title: topic, topic, constraints: '', status: 'survey',
        queries: [topic], papers: [], source_warnings: [], findings: [], directions: [], gaps: [],
        experiment: null, analysis: 'model_disabled', online_search: false,
      }
      return Response.json({ job_id: 'b'.repeat(32), exploration_id: explorationId, title: topic, stage: 'saving', status: 'done', report })
    }
    if (url.endsWith('/iterative-directions')) return Response.json({ directions: [] })
    if (url.endsWith('/versions')) return Response.json({ versions: [] })
    if (url.endsWith('/proposals')) return Response.json({ proposals: [] })
    return Response.json({ items: [] })
  })
  render(<ResearchRadarTab fetcher={fetcher} t={t as never} />)
  const explorer = within(screen.getByRole('region', { name: 'Explore a new field' }))
  fireEvent.change(explorer.getByRole('textbox', { name: 'Field or research question' }), { target: { value: topic } })
  fireEvent.click(explorer.getByRole('checkbox', { name: 'Also search OpenAlex and arXiv' }))
  fireEvent.click(explorer.getByRole('checkbox', { name: 'Use the configured model' }))
  fireEvent.click(await explorer.findByRole('button', { name: 'Start exploration' }))
  expect(await explorer.findByText('This run only searched the literature. Review the sources and search terms below.')).toBeTruthy()
  expect(fetcher).toHaveBeenCalledWith(route, expect.objectContaining({
    method: 'POST', body: JSON.stringify({ topic, constraints: '', online_search: false, use_llm: false }),
  }))
})
