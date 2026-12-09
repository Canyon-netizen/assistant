// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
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
