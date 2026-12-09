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
