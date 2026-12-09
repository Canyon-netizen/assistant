import { expect, it } from 'vitest'
import { resolveAllowedBackendPath } from '../src/proxy.ts'

it('allows only version checks and reviewed feedback delivery', () => {
  for (const route of ['/update/version', '/update/check']) {
    expect(resolveAllowedBackendPath('GET', route)).toEqual({ ok: true, targetPath: `/api${route}` })
    expect(resolveAllowedBackendPath('POST', route).ok).toBe(false)
  }
  for (const route of ['/github-issues/preview', '/github-issues/confirm']) {
    expect(resolveAllowedBackendPath('POST', route)).toEqual({ ok: true, targetPath: `/api${route}` })
    expect(resolveAllowedBackendPath('GET', route).ok).toBe(false)
  }
  expect(resolveAllowedBackendPath('POST', '/github-issues').ok).toBe(false)
})
