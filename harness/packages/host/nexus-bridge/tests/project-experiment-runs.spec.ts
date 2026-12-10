import { describe, expect, it } from 'vitest'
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

describe('scoped evidence exports', () => {
  it('matches the exact method for preview, save and each supported download', () => {
    const path = '/research-projects/' + 'a'.repeat(32) + '/evidence-exports'
    const download = path + '/' + 'b'.repeat(32)
    for (const [method, route] of [
      ['GET', path], ['POST', path], ['POST', path + '/preview'],
      ['GET', download + '/meeting'], ['GET', download + '/writing'], ['GET', download + '/progress'],
      ['POST', download + '/meeting-template'],
    ] as const) {
      expect(resolveAllowedBackendPath(method, route)).toEqual({ ok: true, targetPath: '/api' + route })
    }
    for (const [method, route] of [
      ['GET', path + '/preview'], ['POST', download + '/writing'], ['DELETE', path],
      ['GET', download + '/meeting-template'], ['POST', path + '/unscoped/meeting-template'],
      ['GET', download + '/raw'], ['GET', path + '/other-project/progress'],
    ] as const) {
      expect(resolveAllowedBackendPath(method, route)).toMatchObject({ ok: false })
    }
  })
})
