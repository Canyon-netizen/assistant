import { describe, expect, it } from 'vitest'
import { resolveAllowedBackendPath } from '../src/proxy.ts'

describe('scoped experiment receipts', () => {
  it('permits only reads and links under valid project and card ids', () => {
    const path = '/research-projects/' + 'a'.repeat(32) + '/experiments/' + 'b'.repeat(32) + '/runs'
    expect(resolveAllowedBackendPath('GET', path)).toEqual({ ok: true, targetPath: '/api' + path })
    expect(resolveAllowedBackendPath('POST', path)).toEqual({ ok: true, targetPath: '/api' + path })
    expect(resolveAllowedBackendPath('DELETE', path)).toMatchObject({ ok: false, status: 405 })
    expect(resolveAllowedBackendPath('POST', path.replace('b'.repeat(32), 'unscoped'))).toMatchObject({ ok: false })
  })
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
