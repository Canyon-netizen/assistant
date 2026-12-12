// @vitest-environment jsdom
import { cleanup, fireEvent, render, waitFor, within } from '@testing-library/react'
import { useState, type ComponentProps } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { en } from '../src/client/locales.ts'
import { TaskReviewPanel } from '../src/client/TaskReviewPanel.tsx'
import { WorkflowRunCard } from '../src/client/tabs/WorkflowRunCard.tsx'
import { emptyReviewDraft, type ReviewSubmission } from '../src/client/task-review-api.ts'
import type { Fetcher } from '../src/client/api.ts'

afterEach(cleanup)

const t = ((key: keyof typeof en) => en[key]) as ComponentProps<typeof TaskReviewPanel>['t']
const taskId = 'a'.repeat(32)
const base = '/proactive/task-reminders/' + taskId
const oldRun = { run_id: 'older-partial', name: 'calibration', status: 'partial', started_ts: 1700000000 }
const newerRun = { ...oldRun, run_id: 'newer-failed', status: 'failed', started_ts: 1700000900 }
const evidence = [{
  key: 'analysis:output', step_id: 'analysis', kind: 'output', state: 'ready', sha256: 'b'.repeat(64),
  size: 38, path: '/workflows/run with a #/report.md', reason: '',
}, {
  key: 'analysis:bundle', step_id: 'analysis', kind: 'bundle', state: 'missing', sha256: null,
  size: null, path: '/workflows/run with a #/bundle.zip', reason: 'File removed',
}]

function json(body: object, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

function fixture(options: { loseReply?: boolean; conflict?: boolean; planned?: boolean } = {}) {
  const bodies: string[] = []
  const receipts: string[] = []
  const prepareBodies: unknown[] = []
  let review: object | undefined
  const approved = 'Compare the reference sample'
  const fetcher = vi.fn(async (input: string | URL, init?: RequestInit) => {
    const url = new URL(input, 'https://local.test')
    const path = url.pathname.replace('/nexus/api', '')
    if (path === base) return json({ task: {
      id: taskId, title: 'Calibration task', task_status: 'pending',
      plan_context: options.planned ? { objective: 'Standardize calibration', step: { acceptance: approved } } : null,
    } })
    if (path === base + '/runs') {
      const offset = url.searchParams.get('offset')
      const runs = offset === '0' ? [newerRun] : [oldRun]
      return json({ task_id: taskId, runs: runs.map(run => ({ ...run, task_context: { id: taskId } })),
        next_offset: offset === '0' ? 20 : null })
    }
    if (path === base + '/reviews/prepare') {
      const body = JSON.parse(String(init?.body))
      prepareBodies.push(body)
      return json({ prepared: {
        task_id: taskId, task_version: 'c'.repeat(64), review_revision: 0, context_digest: 'd'.repeat(64),
        criteria: body.criteria, run: oldRun, evidence, warnings: ['One step was partial.'],
      } })
    }
    if (path === base + '/reviews' && init?.method === 'POST') {
      const raw = String(init.body)
      bodies.push(raw)
      if (options.conflict) return json({ detail: 'Evidence changed before submission.' }, 409)
      if (options.loseReply && bodies.length === 1) return json({ detail: 'Unavailable' }, 503)
      const body = JSON.parse(raw) as ReviewSubmission
      review = {
        ...body, task_id: taskId, author: 'human', created_at: 1700007200, sequence: 1, run: oldRun,
        evidence: body.evidence_keys.length ? [evidence[0]] : [], warnings: ['One step was partial.'],
      }
      return json({ review })
    }
    if (path.startsWith(base + '/reviews/requests/')) {
      receipts.push(path.split('/').at(-1)!)
      return review ? json({ review }) : json({ detail: 'Receipt unknown' }, 404)
    }
    if (path === base + '/reviews') return json({
      task_id: taskId, total: review ? 1 : 0, reviews: review ? [review] : [], current: review ? {
        newer_run: true, task_state: 'unchanged', run_state: 'unchanged', evidence: [{ key: evidence[0]!.key, state: 'changed' }],
      } : null,
    })
    throw new Error('Unexpected request ' + path)
  })
  return { fetcher, bodies, receipts, prepareBodies, approved }
}

function Harness({ fetcher, onSaved }: { readonly fetcher: Fetcher; readonly onSaved: () => void }) {
  const [draft, setDraft] = useState(emptyReviewDraft)
  const [open, setOpen] = useState(true)
  return open ? <TaskReviewPanel taskId={taskId} t={t} draft={draft} fetcher={fetcher}
    onChange={patch => setDraft(current => ({ ...current, ...patch }))}
    onSaved={onSaved} onBusy={() => {}} onClose={() => setOpen(false)} />
    : <button type="button" onClick={() => setOpen(true)}>Reopen</button>
}

async function prepare(panel: ReturnType<typeof render>, planned = false): Promise<void> {
  const run = await panel.findByLabelText(en['review.run'])
  expect(within(run).queryByRole('option', { name: /older-partial/ })).toBeNull()
  fireEvent.click(panel.getByRole('button', { name: en['review.moreRuns'] }))
  await within(run).findByRole('option', { name: /Partially completed.*older-partial/ })
  fireEvent.change(run, { target: { value: oldRun.run_id } })
  if (!planned) fireEvent.change(panel.getByLabelText(en['review.criteria']), { target: { value: '  Check reference sample  ' } })
  fireEvent.click(panel.getByRole('button', { name: en['review.prepare'] }))
  await panel.findByLabelText(en['review.decision'])
}

describe('Human review of a finished research run', () => {
  it('checks older task evidence and requires evidence and acknowledgement before acceptance', async () => {
    const { fetcher, bodies, prepareBodies } = fixture()
    const onSaved = vi.fn()
    const panel = render(<Harness fetcher={fetcher} onSaved={onSaved} />)
    await prepare(panel)
    expect(prepareBodies).toEqual([{ run_id: oldRun.run_id, criteria: 'Check reference sample' }])
    expect(bodies).toEqual([])
    const link = panel.getByRole('link', { name: en['review.download'] })
    expect(new URL(link.getAttribute('href')!, 'https://local.test').searchParams.get('path')).toBe(evidence[0]!.path)
    expect((panel.getByRole('checkbox', { name: /bundle.zip/ }) as HTMLInputElement).disabled).toBe(true)
    fireEvent.change(panel.getByLabelText(en['review.decision']), { target: { value: 'accepted' } })
    fireEvent.change(panel.getByLabelText(en['review.notes']), { target: { value: 'Verified the saved report.' } })
    const save = panel.getByRole('button', { name: en['review.save'] }) as HTMLButtonElement
    expect(save.disabled).toBe(true)
    fireEvent.click(panel.getByRole('checkbox', { name: /report.md/ }))
    expect(save.disabled).toBe(true)
    fireEvent.click(panel.getByLabelText(en['review.acknowledge']))
    expect(save.disabled).toBe(false)
    fireEvent.click(save)
    expect(await panel.findByText(en['review.saved'])).toBeTruthy()
    expect(JSON.parse(bodies[0]!)).toMatchObject({
      run_id: oldRun.run_id, evidence_keys: [evidence[0]!.key], acknowledge_limits: true, complete_task: false,
    })
    expect(onSaved).toHaveBeenCalledTimes(1)
    expect(await panel.findByText(en['review.newerRun'])).toBeTruthy()
    expect(panel.getByText(/analysis:output · Differs from the reviewed version/)).toBeTruthy()
  })

  it('keeps the exact pending submission after closing, reopening, and finding no receipt', async () => {
    const { fetcher, bodies, receipts, prepareBodies, approved } = fixture({ loseReply: true, planned: true })
    const onSaved = vi.fn()
    const panel = render(<Harness fetcher={fetcher} onSaved={onSaved} />)
    await prepare(panel, true)
    const criteria = panel.getByLabelText(en['review.planCriteria']) as HTMLTextAreaElement
    expect(criteria.readOnly).toBe(true)
    expect(prepareBodies).toEqual([{ run_id: oldRun.run_id, criteria: approved }])
    fireEvent.change(panel.getByLabelText(en['review.decision']), { target: { value: 'needs_work' } })
    fireEvent.change(panel.getByLabelText(en['review.notes']), { target: { value: 'Re-run the missing measurement.' } })
    fireEvent.click(panel.getByRole('button', { name: en['review.save'] }))
    expect(await panel.findByText(en['review.unknown'])).toBeTruthy()
    fireEvent.click(panel.getByRole('button', { name: en['review.close'] }))
    fireEvent.click(panel.getByRole('button', { name: 'Reopen' }))
    fireEvent.click(panel.getByRole('button', { name: en['review.checkReceipt'] }))
    await waitFor(() => expect(receipts).toEqual([JSON.parse(bodies[0]!).request_id]))
    const retry = await panel.findByRole('button', { name: en['review.retrySubmission'] })
    expect(bodies).toHaveLength(1)
    fireEvent.click(retry)
    expect(await panel.findByText(en['review.saved'])).toBeTruthy()
    expect(bodies).toEqual([bodies[0], bodies[0]])
    expect(onSaved).toHaveBeenCalledTimes(1)
  })

  it('keeps the notes but requires a fresh evidence check after a definite conflict', async () => {
    const { fetcher, bodies } = fixture({ conflict: true })
    const panel = render(<Harness fetcher={fetcher} onSaved={vi.fn()} />)
    await prepare(panel)
    fireEvent.change(panel.getByLabelText(en['review.decision']), { target: { value: 'insufficient_evidence' } })
    fireEvent.change(panel.getByLabelText(en['review.notes']), { target: { value: 'Need more measurements.' } })
    fireEvent.click(panel.getByRole('button', { name: en['review.save'] }))
    expect(await panel.findByText('Evidence changed before submission.')).toBeTruthy()
    expect(panel.queryByRole('button', { name: en['review.save'] })).toBeNull()
    expect(panel.queryByRole('button', { name: en['review.retrySubmission'] })).toBeNull()
    fireEvent.click(panel.getByRole('button', { name: en['review.prepare'] }))
    expect((await panel.findByLabelText(en['review.notes']) as HTMLTextAreaElement).value).toBe('Need more measurements.')
    expect(bodies).toHaveLength(1)
  })

  it('opens human review from a finished workflow run card with task context', () => {
    const onReviewTask = vi.fn()
    const fetcher = vi.fn(async () => json({})) as unknown as Fetcher
    const card = render(
      <WorkflowRunCard
        run={{ run_id: oldRun.run_id, name: oldRun.name, status: 'partial', task_context: { id: taskId } }}
        fetcher={fetcher}
        t={t}
        onReviewTask={onReviewTask}
        onFinished={vi.fn()}
      />,
    )
    fireEvent.click(card.getByRole('button', { name: en['review.open'] }))
    expect(onReviewTask).toHaveBeenCalledWith(taskId, oldRun.run_id)
  })
})
