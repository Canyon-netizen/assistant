import { describe, expect, it } from 'vitest'
import { resolveAllowedBackendPath } from '../src/proxy.ts'

describe('project task runtime', () => {
  it('exposes a read for valid project IDs', () => {
    const path = '/superagent/project-runtime/' + 'f'.repeat(32)
    expect(resolveAllowedBackendPath('GET', path)).toEqual({ ok: true, targetPath: '/api' + path })
    expect(resolveAllowedBackendPath('POST', path)).toMatchObject({ ok: false, status: 405 })
    expect(resolveAllowedBackendPath('GET', path + '/approvals')).toMatchObject({ ok: false })
    expect(resolveAllowedBackendPath('GET', path.replace('f'.repeat(32), 'unscoped'))).toMatchObject({ ok: false })
  })
})
