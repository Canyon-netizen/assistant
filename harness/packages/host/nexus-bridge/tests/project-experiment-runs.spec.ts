import { expect, it } from 'vitest'
import { resolveAllowedBackendPath } from '../src/proxy.ts'

it('permits scoped experiment card changes and read or link operations on runs', () => {
  const card = '/research-projects/' + 'a'.repeat(32) + '/plans/' + 'b'.repeat(32) + '/experiment'
  const runs = card + '/runs'
  for (const method of ['GET', 'POST', 'PATCH']) {
    expect(resolveAllowedBackendPath(method, card)).toEqual({ ok: true, targetPath: '/api' + card })
  }
  for (const method of ['GET', 'POST']) {
    expect(resolveAllowedBackendPath(method, runs)).toEqual({ ok: true, targetPath: '/api' + runs })
  }
  expect(resolveAllowedBackendPath('PATCH', runs)).toMatchObject({ ok: false, status: 405 })
  expect(resolveAllowedBackendPath('DELETE', card)).toMatchObject({ ok: false, status: 405 })
  expect(resolveAllowedBackendPath('GET', runs.replace('b'.repeat(32), 'unscoped'))).toMatchObject({ ok: false })
})
