// @vitest-environment jsdom
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { en } from '../src/client/locales.ts'
import { HomeTasksTab, type HomeTasksTabProps } from '../src/client/tabs/HomeTasksTab.tsx'

afterEach(cleanup)

const t = ((key: keyof typeof en) => en[key]) as HomeTasksTabProps['t']
const taskId = 'f'.repeat(32)
const title = 'Verify the source text'
const path = `nexus/api/proactive/task-reminders/${taskId}`
const dueAt = new Date(2026, 11, 10, 18)

it('completes a task using the existing reminder endpoint and reloads its state', async () => {
  const send = vi.fn()
  let taskStatus = 'pending'
  const fetcher: HomeTasksTabProps['fetcher'] = async (input, init) => {
    if (input === path && init?.method === 'PATCH') {
      send(JSON.parse(String(init.body)))
      taskStatus = 'completed'
      return Response.json({ status: 'ok' })
    }
    if (input === 'nexus/api/daily-todos') {
      return Response.json({ status: 'ok', today_todos: [{ id: taskId, title, task_status: taskStatus }] })
    }
    return Response.json({ status: 'ok', jobs: [] })
  }
  const view = render(<HomeTasksTab fetcher={fetcher} t={t} />)
  fireEvent.click(await view.findByRole('button', { name: `${en['home.todoComplete']} ${title}` }))

  expect(send).toHaveBeenCalledExactlyOnceWith({ status: 'completed' })
  expect(await view.findByText(en['home.todoCompleted'])).toBeTruthy()
  expect(await view.findByText(en['projectTasks.state.completed'])).toBeTruthy()
  expect(view.queryByRole('button', { name: `${en['home.todoComplete']} ${title}` })).toBeNull()
})

it('keeps the selected deadline on error and retries the same timestamp with its timezone', async () => {
  const send = vi.fn()
  const newDeadline = '2026-12-11T10:35'
  let requestCount = 0
  let tasks = [{ id: taskId, title, task_status: 'pending', due_at: dueAt.getTime() / 1000 }]
  const fetcher: HomeTasksTabProps['fetcher'] = async (input, init) => {
    if (input === path && init?.method === 'PATCH') {
      send(JSON.parse(String(init.body)))
      requestCount++
      if (requestCount === 1) return Response.json({}, { status: 503 })
      tasks = []
      return Response.json({ status: 'ok' })
    }
    if (input === 'nexus/api/daily-todos') return Response.json({ status: 'ok', today_todos: tasks })
    return Response.json({ status: 'ok', jobs: [] })
  }
  const view = render(<HomeTasksTab fetcher={fetcher} t={t} />)
  fireEvent.click(await view.findByRole('button', { name: `${en['home.todoReschedule']} ${title}` }))
  const input = view.getByLabelText(en['home.todoDeadline'])
  const save = view.getByRole('button', { name: en['home.todoSaveDeadline'] })
  expect(input).toHaveProperty('value', '2026-12-10T18:00')
  expect(document.activeElement).toBe(input)
  fireEvent.change(input, { target: { value: newDeadline } })
  fireEvent.click(save)

  expect((await view.findByText(en['home.todoUpdateFailed'])).getAttribute('role')).toBe('alert')
  expect(input).toHaveProperty('value', newDeadline)
  await waitFor(() => expect(save).toHaveProperty('disabled', false))
  fireEvent.click(save)
  expect(await view.findByText(en['home.todoRescheduled'])).toBeTruthy()
  expect(await view.findByText(en['home.todosEmpty'])).toBeTruthy()
  expect(send).toHaveBeenNthCalledWith(1, { due_at: new Date(newDeadline).toISOString() })
  expect(send).toHaveBeenNthCalledWith(2, { due_at: new Date(newDeadline).toISOString() })
})
