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
