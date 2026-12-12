import { describe, expect, it } from 'vitest'
import { resolveAllowedBackendPath } from '../src/proxy.ts'

const taskPath = `/proactive/task-reminders/${'f'.repeat(32)}`

describe('today to-do task actions', () => {
  it('allows GET and PATCH for a canonical task ID', () => {
    expect(resolveAllowedBackendPath('PATCH', taskPath)).toEqual({ ok: true, targetPath: `/api${taskPath}` })
    expect(resolveAllowedBackendPath('GET', taskPath)).toEqual({ ok: true, targetPath: `/api${taskPath}` })
    for (const method of ['POST', 'PUT', 'DELETE']) {
      expect(resolveAllowedBackendPath(method, taskPath)).toMatchObject({ ok: false, status: 405 })
    }
  })

  it.each([`${taskPath}/ack`, `${taskPath}/extra`, `${taskPath}f`, taskPath.slice(0, -1), taskPath.replace(/f/g, 'F')])(
    'rejects PATCH for a non-task path %s',
    path => expect(resolveAllowedBackendPath('PATCH', path)).toMatchObject({ ok: false, status: 403 }),
  )
})

describe('research task review routes', () => {
  const receipt = `${taskPath}/reviews/requests/${'e'.repeat(32)}`
  const prepare = `${taskPath}/reviews/prepare`

  it.each([
    ['GET', `${taskPath}/runs`], ['GET', `${taskPath}/reviews`], ['GET', receipt],
    ['POST', `${taskPath}/reviews`], ['POST', prepare],
  ])('forwards %s %s', (method, path) => {
    expect(resolveAllowedBackendPath(method, path)).toEqual({ ok: true, targetPath: `/api${path}` })
  })

  it.each([
    ['POST', `${taskPath}/runs`], ['POST', receipt], ['GET', prepare],
    ['PUT', `${taskPath}/reviews`], ['DELETE', `${taskPath}/reviews`], ['PATCH', receipt],
  ])('blocks %s %s', (method, path) => {
    expect(resolveAllowedBackendPath(method, path)).toMatchObject({ ok: false })
  })

  it.each([receipt.slice(0, -1), receipt + '/extra', `${taskPath}/reviews/other`, prepare.replace(/f/g, 'F')])(
    'rejects a noncanonical review path %s',
    path => expect(resolveAllowedBackendPath('GET', path)).toMatchObject({ ok: false, status: 403 }),
  )
})
