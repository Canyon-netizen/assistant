import { describe, expect, it } from 'vitest'
import { resolveAllowedBackendPath } from '../src/proxy.ts'

describe('project paper shelf proxy', () => {
  const shelfPath = '/research-projects/project_a-1/papers'

  it.each([
    ['GET', ''],
    ['GET', '/search'],
    ['GET', '/excerpts'],
    ['POST', '/changes'],
  ])('forwards %s on the shelf%s', (method, suffix) => {
    const path = shelfPath + suffix
    expect(resolveAllowedBackendPath(method, path)).toEqual({ ok: true, targetPath: '/api' + path })
  })

  it.each([
    ['POST', '', 405],
    ['POST', '/search', 405],
    ['GET', '/changes', 405],
    ['DELETE', '', 405],
    ['POST', '/batch', 403],
    ['POST', '/excerpts', 405],
  ])('rejects %s on the shelf%s', (method, suffix, status) => {
    expect(resolveAllowedBackendPath(method, shelfPath + suffix)).toMatchObject({ ok: false, status })
  })
})
