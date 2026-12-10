import { describe, expect, it } from 'vitest'
import { resolveAllowedBackendPath } from '../src/proxy.ts'

const taskPath = `/proactive/task-reminders/${'f'.repeat(32)}`

describe('today to-do task actions', () => {
  it('allows only PATCH for a canonical task ID', () => {
    expect(resolveAllowedBackendPath('PATCH', taskPath)).toEqual({ ok: true, targetPath: `/api${taskPath}` })
    for (const method of ['GET', 'POST', 'PUT', 'DELETE']) {
      expect(resolveAllowedBackendPath(method, taskPath)).toMatchObject({ ok: false, status: 405 })
    }
  })

  it.each([`${taskPath}/ack`, `${taskPath}/extra`, `${taskPath}f`, taskPath.slice(0, -1), taskPath.replace(/f/g, 'F')])(
    'rejects PATCH for a non-task path %s',
    path => expect(resolveAllowedBackendPath('PATCH', path)).toMatchObject({ ok: false, status: 403 }),
  )
})
