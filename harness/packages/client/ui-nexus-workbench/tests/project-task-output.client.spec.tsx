// @vitest-environment jsdom
import { cleanup, fireEvent, render, within } from '@testing-library/react'
import type { ComponentProps } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { en } from '../src/client/locales.ts'
import { ProjectTasksPanel } from '../src/client/tabs/ProjectTasksPanel.tsx'

afterEach(cleanup)

const t = ((key: keyof typeof en) => en[key]) as ComponentProps<typeof ProjectTasksPanel>['t']
const path = '/data/workflow_runs/run saved/0#review.md'
const task = {
  task_id: 'task',
  title_at_link: 'Review archived benchmark',
  state: 'available',
  task: { title: 'Review archived benchmark', task_status: 'in_progress', status: 'upcoming', due_at: 1893456000 },
  latest_run: { status: 'interrupted', steps: [{ output_path: path }, { output_path: '' }] },
}

function json(body: object): Response {
  return new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } })
}

function openOutput(summary: HTMLElement) {
  const details = summary.closest('details')!
  details.open = true
  fireEvent(details, new Event('toggle', { bubbles: true }))
  return within(details)
}

describe('Project todo saved output', () => {
  it('loads the recorded step only when its todo output is opened', async () => {
    const requested: string[] = []
    const text = '<b>Verbatim saved output</b>'
    const fetcher = vi.fn(async (input: string | URL) => {
      const url = new URL(input, 'https://local.test')
      if (url.pathname.endsWith('/research-projects/project')) return json({ project: { tasks: [task] } })
      if (url.pathname.endsWith('/im-bot/connectors/status')) return json({ status: 'ok', connectors: {} })
      if (url.pathname.endsWith('/workflows/output')) {
        requested.push(url.searchParams.get('path') ?? '')
        return json({ status: 'ok', name: '0#review.md', content: text })
      }
      throw new Error('Unexpected request ' + url.pathname)
    })
    const panel = render(<ProjectTasksPanel projectId="project" fetcher={fetcher} targetTaskId="task" t={t} />)
    const summary = await panel.findByText(en['projectTasks.output.open'])
    expect(requested).toEqual([])
    const output = openOutput(summary)
    expect(await output.findByText(text, { selector: 'pre' })).toBeTruthy()
    expect(output.getByText('0#review.md')).toBeTruthy()
    expect(output.queryByText('Verbatim saved output', { selector: 'b' })).toBeNull()
    expect(requested).toEqual([path])
  })

  it('keeps the todo readable when its saved output has been removed', async () => {
    const fetcher = async (input: string | URL) => {
      const url = new URL(input, 'https://local.test')
      if (url.pathname.endsWith('/research-projects/project')) return json({ project: { tasks: [task] } })
      if (url.pathname.endsWith('/im-bot/connectors/status')) return json({ status: 'ok', connectors: {} })
      return json({ status: 'error', error: 'Archived output no longer exists' })
    }
    const panel = render(<ProjectTasksPanel projectId="project" fetcher={fetcher} t={t} />)
    const output = openOutput(await panel.findByText(en['projectTasks.output.open']))
    expect(await output.findByText(en['projectTasks.output.unavailable'])).toBeTruthy()
    expect(panel.getByText(task.task.title)).toBeTruthy()
    expect(panel.getByText(/In progress/u)).toBeTruthy()
  })
})
