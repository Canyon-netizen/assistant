// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, within } from '@testing-library/react'
import type { ComponentProps } from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import { en } from '../src/client/locales.ts'
import type { Fetcher } from '../src/client/api.ts'
import { HomeTasksTab } from '../src/client/tabs/HomeTasksTab.tsx'
import { ProjectsTab } from '../src/client/tabs/ProjectsTab.tsx'

afterEach(cleanup)

const t = ((key: keyof typeof en) => en[key]) as ComponentProps<typeof HomeTasksTab>['t']
const project = { id: 'a'.repeat(32), title: 'Calibration A', revision: 1, stage: 'literature' }
const other = { ...project, id: 'b'.repeat(32), title: 'Calibration B' }
const oldRun = 'r'.repeat(150)
const oldReport = {
  run_id: oldRun, workflow: 'experiment_report', run_status: 'partial', started_ts: 1796900000,
  step_id: 'report', step_status: 'ok', kind: 'output_path', path: '/tmp/dataset/report #1.md',
  filename: 'report #1.md', accept_declared: true, accept: null, warning: null,
  task_id: 'c'.repeat(32), task_title: 'Prepare report',
  file: { state: 'available', reason: '' },
  review: { state: 'recorded', reason: '', summary: { run_id: 'different-run', label: 'Other run accepted' } },
}

function page(items: unknown[], scope: typeof project | null = null, next: string | null = null) {
  return Response.json({
    status: 'ok', scope: 'registered_terminal_artifacts_current_files', notice: 'Current file observation',
    project: scope, items, next_cursor: next,
  })
}

function handle(input: string | URL): URL {
  return new URL(String(input), 'http://localhost/')
}

const noop = () => undefined

it('finds a saved report from the home page and reads its original run', async () => {
  const fetcher = vi.fn<Fetcher>(async input => {
    const url = handle(input)
    if (url.pathname === '/nexus/api/research-artifacts') return page([oldReport])
    if (url.pathname === '/nexus/api/workflows/runs/' + oldRun) {
      return Response.json({ name: 'experiment_report', run_id: oldRun, status: 'partial',
        steps: [{ id: 'write_old_report', status: 'ok' }] })
    }
    return Response.json({})
  })
  const view = render(<HomeTasksTab fetcher={fetcher} t={t} />)
  const catalog = within(view.getByRole('region', { name: 'Recent research artifacts' }))
  await catalog.findByText(oldReport.filename)
  expect(catalog.getByText('Run partially completed')).toBeTruthy()
  expect(catalog.getByText('File available')).toBeTruthy()
  expect(catalog.getByText('Machine acceptance not evaluated')).toBeTruthy()
  expect(catalog.getByText('Human review is for another run.')).toBeTruthy()
  expect(catalog.queryByText('Other run accepted')).toBeNull()
  const link = catalog.getByRole('link', { name: 'Download artifact' }).getAttribute('href')
  expect(handle(link!).pathname).toBe('/nexus/api/workflows/output/download')
  expect(handle(link!).searchParams.get('path')).toBe(oldReport.path)
  fireEvent.click(catalog.getByRole('button', { name: 'View original run' }))
  await catalog.findByText('write_old_report')
  expect(fetcher.mock.calls.some(([input]) => handle(input).pathname.endsWith('/' + oldRun))).toBe(true)
})

it('discards late results from another project and keeps unavailable files undownloadable', async () => {
  let deliver!: (value: Response) => void
  const pending = new Promise<Response>(resolve => { deliver = resolve })
  const missing = { ...oldReport, filename: 'unavailable.md', file: { state: 'missing', reason: 'File was removed' } }
  const fetcher = vi.fn<Fetcher>(async input => {
    const url = handle(input)
    if (url.pathname === '/nexus/api/research-projects') return Response.json({ projects: [project, other] })
    if (url.pathname === '/nexus/api/research-artifacts') {
      return url.searchParams.get('project_id') === project.id ? pending : page([missing], other)
    }
    return Response.json({})
  })
  const view = render(<ProjectsTab fetcher={fetcher} t={t} onExplore={noop} onStartChat={noop} />)
  const a = within((await view.findByRole('heading', { name: project.title })).closest('article')!)
  const b = within((await view.findByRole('heading', { name: other.title })).closest('article')!)
  fireEvent.click(a.getByRole('button', { name: 'Research artifacts' }))
  const firstRequest = fetcher.mock.calls.find(([input]) => handle(input).searchParams.get('project_id') === project.id)
  fireEvent.click(b.getByRole('button', { name: 'Research artifacts' }))
  await b.findByText('unavailable.md')
  expect(b.getByText('File missing')).toBeTruthy()
  expect(b.queryByRole('link', { name: 'Download artifact' })).toBeNull()
  await act(async () => deliver(page([oldReport], project)))
  expect(firstRequest?.[1]?.signal?.aborted).toBe(true)
  expect(view.queryByText(oldReport.filename)).toBeNull()
})

it('keeps loaded entries when pagination fails and indicates a successful empty refresh distinctly', async () => {
  let listReads = 0
  const fetcher: Fetcher = async input => {
    const url = handle(input)
    if (url.pathname !== '/nexus/api/research-artifacts') return Response.json({})
    if (url.searchParams.has('cursor')) return Response.json({ detail: 'Cursor expired' }, { status: 422 })
    return ++listReads === 1 ? page([oldReport], null, 'older-cursor') : page([])
  }
  const view = render(<HomeTasksTab fetcher={fetcher} t={t} />)
  const catalog = within(view.getByRole('region', { name: 'Recent research artifacts' }))
  await catalog.findByText(oldReport.filename)
  fireEvent.click(catalog.getByRole('button', { name: 'Load earlier artifacts' }))
  await catalog.findByText('Could not read the artifact catalog. Refresh it or try again.')
  expect(catalog.getByText(oldReport.filename)).toBeTruthy()
  expect(catalog.queryByText('No registered artifacts.')).toBeNull()
  fireEvent.click(catalog.getByRole('button', { name: 'Refresh artifacts' }))
  await catalog.findByText('No registered artifacts.')
  expect(catalog.queryByText(oldReport.filename)).toBeNull()
})
