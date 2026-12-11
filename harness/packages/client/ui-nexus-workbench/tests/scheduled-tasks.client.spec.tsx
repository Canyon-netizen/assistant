// @vitest-environment jsdom
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import type { HomeTasksTabProps } from '../src/client/tabs/HomeTasksTab.tsx'
import { HomeTasksTab } from '../src/client/tabs/HomeTasksTab.tsx'
import { en } from '../src/client/locales.ts'

afterEach(cleanup)

const t = ((key: keyof typeof en) => en[key]) as HomeTasksTabProps['t']
const scheduleUrl = 'nexus/api/scheduled-tasks'
const actions = [
  { id: 'generate_report', label: 'Research report' },
  { id: 'broadcast_reminder', label: 'Research reminder' },
]

it('creates a daily job using the backend contract and displays the schedule', async () => {
  const job = {
    id: 'job_1', name: 'Daily report', action_kind: 'generate_report',
    action_label: 'Research report', enabled: true, schedule_summary: '每天 08:30',
    next_run_at: '2026-12-11T08:30:00+08:00',
  }
  let created = false
  const send = vi.fn()
  const fetcher: HomeTasksTabProps['fetcher'] = async (input, init) => {
    if (input !== scheduleUrl) return Response.json({ status: 'ok', today_todos: [] })
    if (init?.method === 'POST') {
      send(JSON.parse(String(init.body)))
      created = true
      return Response.json({ status: 'ok', job })
    }
    return Response.json({ status: 'ok', jobs: created ? [job] : [], action_catalog: actions })
  }
  const view = render(<HomeTasksTab fetcher={fetcher} t={t} />)
  await view.findByText(en['home.jobsEmpty'])
  fireEvent.change(view.getByPlaceholderText(en['home.jobNamePlaceholder']), { target: { value: ' Daily report ' } })
  fireEvent.change(view.getByLabelText(en['home.jobDailyAt']), { target: { value: '08:30' } })
  fireEvent.click(view.getByRole('button', { name: en['home.jobCreate'] }))

  expect(await view.findByText(en['home.jobCreated'])).toBeTruthy()
  expect(send).toHaveBeenCalledExactlyOnceWith({
    name: 'Daily report', action_kind: 'generate_report', schedule_kind: 'daily', time_of_day: '08:30',
  })
  expect(await view.findByText('Daily report')).toBeTruthy()
  expect(view.getByText(/Research report · 每天 08:30/)).toBeTruthy()
})

it('requires action details and keeps the form available after a failed submission', async () => {
  const send = vi.fn()
  let reply: (response: Response) => void = () => undefined
  const request = new Promise<Response>(resolve => { reply = resolve })
  const fetcher: HomeTasksTabProps['fetcher'] = async (input, init) => {
    if (input !== scheduleUrl) return Response.json({ status: 'ok', today_todos: [] })
    if (init?.method === 'POST') {
      send(JSON.parse(String(init.body)))
      return request
    }
    return Response.json({ status: 'ok', jobs: [], action_catalog: actions })
  }
  const view = render(<HomeTasksTab fetcher={fetcher} t={t} />)
  await view.findByText(en['home.jobsEmpty'])
  const title = view.getByPlaceholderText(en['home.jobNamePlaceholder'])
  const time = view.getByLabelText(en['home.jobDailyAt'])
  const create = view.getByRole('button', { name: en['home.jobCreate'] })
  fireEvent.change(title, { target: { value: 'Review this week' } })
  fireEvent.change(time, { target: { value: '16:05' } })
  fireEvent.change(view.getByLabelText(en['home.jobAction']), { target: { value: 'broadcast_reminder' } })
  expect(create).toHaveProperty('disabled', true)
  const message = view.getByPlaceholderText(en['home.jobMessage'])
  fireEvent.change(message, { target: { value: ' Read the report ' } })
  fireEvent.click(create)

  expect(view.getByText(en['home.jobWorking'])).toBeTruthy()
  expect(create).toHaveProperty('disabled', true)
  reply(Response.json({ detail: 'Scheduling unavailable' }, { status: 422 }))
  expect((await view.findByText(en['home.jobCreateFailed'])).getAttribute('role')).toBe('alert')
  await waitFor(() => expect(create).toHaveProperty('disabled', false))
  expect(title).toHaveProperty('value', 'Review this week')
  expect(time).toHaveProperty('value', '16:05')
  expect(message).toHaveProperty('value', ' Read the report ')
  expect(send).toHaveBeenCalledExactlyOnceWith({
    name: 'Review this week', action_kind: 'broadcast_reminder', schedule_kind: 'daily', time_of_day: '16:05',
    action_params: { message: 'Read the report' },
  })
})
