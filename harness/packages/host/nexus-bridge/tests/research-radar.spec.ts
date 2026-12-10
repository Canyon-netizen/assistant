import { expect, it } from 'vitest'
import { resolveAllowedBackendPath } from '../src/proxy.ts'

it('allows saved radar reads and an exact proposal approval route', () => {
  const paths = [
    '/proactive/blog-recommendations', '/quota-center/iterative-directions', '/harness/versions',
    '/discovery/seed-expansions', '/discovery/idea-validations', '/quota-center/proposals',
  ]
  for (const path of paths) {
    expect(resolveAllowedBackendPath('GET', path)).toEqual({ ok: true, targetPath: `/api${path}` })
    expect(resolveAllowedBackendPath('POST', path).ok).toBe(false)
  }
  const proposal = '/quota-center/proposals/qp_123456789abc'
  expect(resolveAllowedBackendPath('PATCH', proposal)).toEqual({ ok: true, targetPath: `/api${proposal}` })
  expect(resolveAllowedBackendPath('PATCH', `${proposal}/extra`).ok).toBe(false)
})

it('limits topic exploration to job creation, progress, cancellation and saved reports', () => {
  const jobs = '/discovery/topic-explore/jobs'
  const id = 'a'.repeat(32)
  const allowed = [
    ['GET', jobs], ['POST', jobs], ['GET', `${jobs}/${id}`], ['POST', `${jobs}/${id}/cancel`],
    ['GET', '/discovery/topic-explorations'], ['GET', `/discovery/topic-explorations/${id}`],
  ] as const
  for (const [method, path] of allowed) {
    expect(resolveAllowedBackendPath(method, path)).toEqual({ ok: true, targetPath: `/api${path}` })
  }
  expect(resolveAllowedBackendPath('POST', `${jobs}/${id}`).ok).toBe(false)
  expect(resolveAllowedBackendPath('GET', `${jobs}/bad-id`).ok).toBe(false)
  expect(resolveAllowedBackendPath('POST', `/discovery/topic-explorations/${id}`).ok).toBe(false)
})

it('allows exact exploration handoff, download, plan review, and outcome routes', () => {
  const report = `/discovery/topic-explorations/${'a'.repeat(32)}`
  const plans = `/research-projects/${'b'.repeat(32)}/plans`
  const plan = `${plans}/${'c'.repeat(32)}`
  const task = `${plan}/tasks/${'d'.repeat(32)}`
  const allowed = [
    ['GET', `${report}/export`], ['POST', `${report}/project-plan`],
    ['GET', plans], ['GET', plan], ['PATCH', plan], ['POST', `${plan}/approve`],
    ['POST', `${plan}/stop`], ['PUT', `${plan}/outcome`], ['PATCH', task],
  ] as const
  for (const [method, path] of allowed) {
    expect(resolveAllowedBackendPath(method, path)).toEqual({ ok: true, targetPath: `/api${path}` })
    expect(resolveAllowedBackendPath(method, `${path}/extra`).ok).toBe(false)
  }
  expect(resolveAllowedBackendPath('GET', `${report}/project-plan`).ok).toBe(false)
  expect(resolveAllowedBackendPath('DELETE', plan).ok).toBe(false)
  expect(resolveAllowedBackendPath('POST', `${plan}/outcome`).ok).toBe(false)
  expect(resolveAllowedBackendPath('PATCH', `${plan}/tasks/invalid`).ok).toBe(false)
})
