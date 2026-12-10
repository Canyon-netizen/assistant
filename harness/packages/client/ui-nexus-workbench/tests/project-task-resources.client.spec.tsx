// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, within } from '@testing-library/react'
import type { ComponentProps } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { en } from '../src/client/locales.ts'
import { ProjectsTab } from '../src/client/tabs/ProjectsTab.tsx'

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

const projectId = 'a'.repeat(32)
const taskId = 'b'.repeat(32)
const task = {
  task_id: taskId,
  title_at_link: 'Verify benchmark output',
  state: 'available',
  task: { title: 'Verify benchmark output', due_at: 1893456000, task_status: 'in_progress', status: 'upcoming' },
}
const t = ((key: keyof typeof en, params?: { channels?: string }) => {
  return en[key].replace('{channels}', params?.channels ?? '')
}) as ComponentProps<typeof ProjectsTab>['t']

function json(body: object, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

function fixture(options: {
  readonly stage?: string
  readonly watchdog: () => Response
  readonly im: () => Response
}) {
  const projects = [{ id: projectId, title: 'Benchmark study', stage: options.stage ?? 'experiment' }]
  return vi.fn(async (input: string | URL, init?: RequestInit) => {
    expect(init?.method ?? 'GET').toBe('GET')
    const path = new URL(input, 'http://localhost').pathname
    if (path.endsWith('/research-projects')) return json({ projects })
    if (path.endsWith('/research-projects/' + projectId)) return json({ project: { tasks: [task] } })
    if (path.endsWith('/gpu-cluster/watchdog')) return options.watchdog()
    if (path.endsWith('/im-bot/connectors/status')) return options.im()
    throw new Error('Unexpected request ' + path)
  })
}

function checkedAt(time: number): Response {
  return json({ status: 'ok', config: { interval_seconds: 60 }, runtime: { last_check_at: time / 1000 } })
}

describe('Project todo resources', () => {
  it('shows disconnected messaging and stale telemetry without losing the selected todo', async () => {
    const stamp = Date.now() - 150_000
    const fetcher = fixture({
      watchdog: () => checkedAt(stamp),
      im: () => json({ status: 'ok', connectors: { feishu: { state: 'stopped', active: false } } }),
    })
    const view = render(<ProjectsTab fetcher={fetcher} onExplore={() => undefined} onStartChat={() => undefined} t={t}
      taskFocus={{ projectId, taskId }} />)

    const panel = within(await view.findByRole('region', { name: en['projectTasks.title'] }))
    expect(await panel.findByText(/Data is stale/u)).toBeTruthy()
    expect(panel.getByText(/Feishu and Telegram are disconnected/u)).toBeTruthy()
    const timestamp = panel.getByText(new Date(stamp).toLocaleString(), { selector: 'time' })
    expect(timestamp.getAttribute('datetime')).toBe(new Date(stamp).toISOString())
    expect(panel.getByText('Verify benchmark output')).toBeTruthy()
    expect(panel.getByText(/In progress/u)).toBeTruthy()
    expect(fetcher.mock.calls.some(([url]) => String(url).includes('/cluster-overview'))).toBe(false)
  })

  it('refreshes independent local statuses and expires an observation while the panel stays open', async () => {
    const initialTime = Date.now()
    let unavailable = true
    const fetcher = fixture({
      watchdog: () => unavailable ? json({ detail: 'offline' }, 503) : checkedAt(initialTime),
      im: () => json({ status: 'ok', connectors: { telegram: { state: 'running', active: true } } }),
    })
    const view = render(<ProjectsTab fetcher={fetcher} onExplore={() => undefined} onStartChat={() => undefined} t={t}
      taskFocus={{ projectId, taskId }} />)

    expect(await view.findByText(/Status unavailable/u)).toBeTruthy()
    expect(view.getByText(/Connected to Telegram/u)).toBeTruthy()
    expect(view.getByText('Verify benchmark output')).toBeTruthy()

    unavailable = false
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    vi.setSystemTime(initialTime)
    await act(async () => { fireEvent.click(view.getByRole('button', { name: en['projectTasks.refreshResources'] })) })
    expect(view.getByText(/Checked recently/u)).toBeTruthy()
    await act(async () => { vi.advanceTimersByTime(120_001) })
    expect(view.getByText(/Data is stale/u)).toBeTruthy()
  })

  it('only reads messaging status for projects outside the experiment stage', async () => {
    const fetcher = fixture({
      stage: 'literature',
      watchdog: () => { throw new Error('No GPU request expected') },
      im: () => json({ status: 'ok', connectors: {} }),
    })
    const view = render(<ProjectsTab fetcher={fetcher} onExplore={() => undefined} onStartChat={() => undefined} t={t}
      taskFocus={{ projectId, taskId }} />)

    expect(await view.findByText(/Feishu and Telegram are disconnected/u)).toBeTruthy()
    expect(view.queryByText(en['projectTasks.gpuLabel'])).toBeNull()
    expect(fetcher.mock.calls.some(([url]) => String(url).includes('/gpu-cluster/'))).toBe(false)
  })
})
