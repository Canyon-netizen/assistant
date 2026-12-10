// @vitest-environment jsdom
import { cleanup, fireEvent, render, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import type { Fetcher } from '../src/client/api.ts'
import { en } from '../src/client/locales.ts'
import { OrchestrationTab, type OrchestrationTabProps } from '../src/client/tabs/OrchestrationTab.tsx'

afterEach(cleanup)

const t = ((key: keyof typeof en, args?: { count?: string }) =>
  en[key].replace('{count}', args?.count ?? '')) as OrchestrationTabProps['t']

it('shows persisted warnings and failed acceptance without changing clean or failed run states', async () => {
  const fetcher: Fetcher = vi.fn(async input => {
    const path = String(input)
    if (path.endsWith('/workflows/runs')) return Response.json({
      runs: [
        {
          run_id: 'audit-1', name: 'citation_audit', status: 'partial',
          steps: [
            { id: 'lookup', status: 'ok', warning: null },
            { id: 'report', status: 'ok', warning: 'Evidence unavailable' },
            { id: 'verify', status: 'ok', accept: 'failed', accept_detail: 'Minimum input count was not met' },
            { id: 'index', status: 'failed', error: 'Index unavailable', warning: 'Using a cached input' },
          ],
        },
        {
          run_id: 'clean-1', name: 'clean_run', status: 'ok',
          steps: [{ id: 'compile', status: 'ok', warning: null }],
        },
        {
          run_id: 'warned-1', workflow: 'older_run', status: 'ok',
          steps: [{ id: 'render', status: 'ok', warning: 'Output truncated' }],
        },
        { run_id: 'pending-1', status: 'pending' },
      ],
    })
    if (path.endsWith('/workflows')) return Response.json({ templates: [] })
    return Response.json({})
  })

  const view = render(<OrchestrationTab fetcher={fetcher} t={t} />)
  fireEvent.click(view.getByRole('button', { name: 'Workflows' }))

  const audit = within(await view.findByRole('article', { name: 'citation_audit' }))
  expect(audit.getByText('Partially completed')).toBeTruthy()
  expect(audit.getByText('Step details · 2 with warnings').closest('details')?.open).toBe(true)
  const step = (name: string) => within(audit.getByText(name, { exact: true }).closest('li')!)
  expect(step('lookup').getByText('Completed', { exact: true })).toBeTruthy()
  expect(step('report').getByText('Completed with warnings')).toBeTruthy()
  expect(step('report').getByText('Evidence unavailable')).toBeTruthy()
  expect(step('verify').getByText('Acceptance failed')).toBeTruthy()
  expect(step('verify').getByText('Minimum input count was not met')).toBeTruthy()
  expect(step('index').getByText('Failed', { exact: true })).toBeTruthy()
  expect(step('index').getByText('Index unavailable')).toBeTruthy()
  expect(step('index').getByText('Using a cached input')).toBeTruthy()

  const clean = within(view.getByRole('article', { name: 'clean_run' }))
  expect(clean.getByText('Step details', { exact: true }).closest('details')?.open).toBe(false)
  expect(clean.queryByText(/with warnings/)).toBeNull()
  const older = within(view.getByRole('article', { name: 'older_run' }))
  expect(older.getAllByText('Completed with warnings')).toHaveLength(2)
  expect(older.getByText('Step details · 1 with warnings')).toBeTruthy()
  expect(within(view.getByRole('article', { name: 'pending-1' })).getByText('Pending')).toBeTruthy()
})
