// @vitest-environment jsdom
import { cleanup, fireEvent, render, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import type { NexusWorkflowApproval, NexusWorkflowRunItem } from '@nexus/dsh-host-nexus-bridge/shared'
import type { Fetcher } from '../src/client/api.ts'
import { en } from '../src/client/locales.ts'
import { OrchestrationTab, type OrchestrationTabProps } from '../src/client/tabs/OrchestrationTab.tsx'

afterEach(cleanup)

const t = ((key: keyof typeof en, args: Record<string, string> = {}) =>
  en[key].replace(/\{([^}]+)\}/g, (_match, name: string) => args[name] ?? '')) as OrchestrationTabProps['t']

const review: NexusWorkflowApproval = {
  state: 'waiting', request_id: 'req-1', step_id: 'review', expires_at: 4_102_444_800,
  preview: {
    state: 'partial', redacted: true,
    value: { prompt: 'Review the measurement', params: { sample: 0.25, key: '[redacted]' } },
  },
}
const active: NexusWorkflowRunItem = { run_id: 'run-1', name: 'review_lab', status: 'running' }

function viewWorkflows(fetcher: Fetcher) {
  const view = render(<OrchestrationTab fetcher={fetcher} t={t} />)
  fireEvent.click(view.getByRole('button', { name: 'Workflows' }))
  return view
}

function unreachableHistory(path: string): Response | undefined {
  if (/\/workflows\/runs(?:\?|$)/.test(path)) {
    return Response.json({ detail: 'Run history is unavailable' }, { status: 503 })
  }
}

it('starts a run with human approval and follows the live receipt even when history cannot be saved', async () => {
  const historyStatus = { state: 'unavailable', reason: 'History could not be saved.' }
  let snapshot: NexusWorkflowRunItem = { ...active, approval: review, history_status: historyStatus }
  let submission: unknown
  const decisions: unknown[] = []
  const fetcher: Fetcher = vi.fn(async (input, init) => {
    const path = String(input)
    if (path.endsWith('/workflows/review_lab/run')) {
      submission = JSON.parse(String(init?.body))
      return Response.json({ status: 'accepted', run_id: active.run_id, name: active.name, history_status: historyStatus })
    }
    if (path.endsWith('/workflows/runs/run-1/approval')) {
      const decision = JSON.parse(String(init?.body))
      decisions.push(decision)
      snapshot = decision.request_id === 'req-1'
        ? { ...active, approval: { ...review, request_id: 'req-2', step_id: 'second_review' } }
        : { ...active, status: 'ok', approval: null, steps: [{ id: 'report', status: 'ok' }] }
      return Response.json({ status: 'decision_received', run_id: active.run_id })
    }
    if (path.endsWith('/workflows/runs/run-1')) return Response.json(snapshot)
    if (path.endsWith('/workflows')) return Response.json({ templates: [{ name: active.name, title: 'Review workflow' }] })
    return unreachableHistory(path) ?? Response.json({})
  })

  const view = viewWorkflows(fetcher)
  fireEvent.click(await view.findByRole('button', { name: 'Run Workflow' }))
  const card = within(await view.findByRole('article', { name: 'review_lab' }))
  const approve = await card.findByRole('button', { name: 'Approve and continue' })
  expect(submission).toEqual({ params: { topic: 'Review workflow' }, async: true, interactive_human: true })
  expect(card.getByText('History could not be saved.')).toBeTruthy()
  expect(card.getByText(/Review the measurement/)).toBeTruthy()
  expect(card.getByText('Sensitive fields are hidden in the preview.')).toBeTruthy()
  expect(decisions).toHaveLength(0)
  fireEvent.click(approve)
  await card.findByText('Review the inputs for step second_review')
  expect(decisions).toEqual([{ step_id: 'review', request_id: 'req-1', approved: true }])
  expect(card.getByText('Decision received. Checking the run status.')).toBeTruthy()
  fireEvent.click(card.getByRole('button', { name: 'Approve and continue' }))
  await waitFor(() => expect(card.queryByRole('button', { name: 'Approve and continue' })).toBeNull())
  await card.findByText('Step details')
  expect(decisions).toEqual([
    { step_id: 'review', request_id: 'req-1', approved: true },
    { step_id: 'second_review', request_id: 'req-2', approved: true },
  ])
})

it('finds an older active run, blocks approval when the preview is blocked, and supports rejection', async () => {
  let snapshot: NexusWorkflowRunItem = {
    ...active, approval: { ...review, preview: { ...review.preview!, blocked_reason: 'Missing source evidence.' } },
  }
  const decisions: unknown[] = []
  const fetcher: Fetcher = vi.fn(async (input, init) => {
    const path = String(input)
    if (path.endsWith('/workflows/runs?status=running&limit=100')) return Response.json({ runs: [active] })
    if (/\/workflows\/runs(?:\?|$)/.test(path)) return Response.json({ runs: [] })
    if (path.endsWith('/workflows/runs/run-1/approval')) {
      decisions.push(JSON.parse(String(init?.body)))
      snapshot = { ...active, status: 'failed', approval: null, steps: [{ id: 'review', status: 'failed' }] }
      return Response.json({ status: 'decision_received', run_id: active.run_id })
    }
    if (path.endsWith('/workflows/runs/run-1')) return Response.json(snapshot)
    return Response.json({})
  })

  const view = viewWorkflows(fetcher)
  const card = within(await view.findByRole('article', { name: 'review_lab' }))
  const approve = await card.findByRole('button', { name: 'Approve and continue' })
  expect(approve.hasAttribute('disabled')).toBe(true)
  expect(card.getByText('Missing source evidence.')).toBeTruthy()
  fireEvent.click(approve)
  expect(decisions).toHaveLength(0)
  fireEvent.click(card.getByRole('button', { name: 'Reject and end run' }))
  await card.findByText('Step details')
  expect(decisions).toEqual([{ step_id: 'review', request_id: 'req-1', approved: false }])
  expect(card.queryByRole('button', { name: 'Reject and end run' })).toBeNull()
})

it('removes a stale approval after a conflict and shows a read failure without submitting again', async () => {
  let lost = false
  let submitted = 0
  const fetcher: Fetcher = vi.fn(async input => {
    const path = String(input)
    if (path.endsWith('/workflows/runs/run-1/approval')) {
      submitted += 1
      lost = true
      return Response.json({ detail: 'Approval changed' }, { status: 409 })
    }
    if (path.endsWith('/workflows/runs/run-1')) {
      return lost ? Response.json({ detail: 'Unavailable' }, { status: 503 }) : Response.json({ ...active, approval: review })
    }
    if (path.endsWith('/workflows/runs')) return Response.json({ runs: [active] })
    return Response.json({})
  })

  const view = viewWorkflows(fetcher)
  const card = within(await view.findByRole('article', { name: 'review_lab' }))
  fireEvent.click(await card.findByRole('button', { name: 'Approve and continue' }))
  expect(await card.findByRole('alert')).toHaveProperty('textContent', 'Approval changed')
  expect(await card.findByText('The current run status is temporarily unavailable.')).toBeTruthy()
  expect(card.queryByRole('button', { name: 'Approve and continue' })).toBeNull()
  expect(submitted).toBe(1)
})
