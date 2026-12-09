import { describe, expect, it } from 'vitest'
import { resolveAllowedBackendPath } from '../src/proxy.ts'

describe('research proposal proxy', () => {
  it('proxies proposal reads and explicit generation, adoption, and synthesis writes', () => {
    const id = '1234567890abcdef'
    for (const [method, path] of [
      ['GET', '/proposals/presets'], ['GET', '/proposals/history'], ['GET', `/proposals/${id}`],
      ['POST', '/proposals/generate'], ['POST', `/proposals/${id}/select`], ['POST', `/proposals/${id}/synthesize`],
    ]) {
      expect(resolveAllowedBackendPath(method!, path!)).toEqual({ ok: true, targetPath: `/api${path}` })
    }
    expect(resolveAllowedBackendPath('GET', '/proposals/generate')).toMatchObject({ ok: false, status: 405 })
    expect(resolveAllowedBackendPath('POST', `/proposals/${id}/delete`)).toMatchObject({ ok: false, status: 403 })
  })
})
