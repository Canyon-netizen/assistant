import { describe, expect, it } from 'vitest'
import { resolveAllowedBackendPath } from '../src/proxy.ts'

describe('paper reading proxy', () => {
  it('supports legacy arXiv identifiers and limits each action to its intended verb', () => {
    expect(resolveAllowedBackendPath('GET', '/papers/hep-th%2F9901001v2'))
      .toEqual({ ok: true, targetPath: '/api/papers/hep-th/9901001v2' })
    expect(resolveAllowedBackendPath('GET', '/paper-reading/pdf-page'))
      .toEqual({ ok: true, targetPath: '/api/paper-reading/pdf-page' })
    expect(resolveAllowedBackendPath('POST', '/paper-reading/notes'))
      .toEqual({ ok: true, targetPath: '/api/paper-reading/notes' })
    expect(resolveAllowedBackendPath('POST', '/paper-reading/claims/check'))
      .toEqual({ ok: true, targetPath: '/api/paper-reading/claims/check' })
    expect(resolveAllowedBackendPath('GET', '/paper-reading/notes/generate')).toMatchObject({ ok: false, status: 405 })
    expect(resolveAllowedBackendPath('POST', '/paper-reading/pdf-page')).toMatchObject({ ok: false, status: 405 })
    expect(resolveAllowedBackendPath('GET', '/paper-reading/project-notes'))
      .toEqual({ ok: true, targetPath: '/api/paper-reading/project-notes' })
    expect(resolveAllowedBackendPath('POST', '/paper-reading/project-notes'))
      .toEqual({ ok: true, targetPath: '/api/paper-reading/project-notes' })
    expect(resolveAllowedBackendPath('GET', '/paper-reading/project-note-version'))
      .toEqual({ ok: true, targetPath: '/api/paper-reading/project-note-version' })
    expect(resolveAllowedBackendPath('POST', '/paper-reading/project-note-version')).toMatchObject({ ok: false, status: 405 })
    expect(resolveAllowedBackendPath('POST', '/paper-reading/project-session'))
      .toEqual({ ok: true, targetPath: '/api/paper-reading/project-session' })
    expect(resolveAllowedBackendPath('GET', '/paper-reading/project-session')).toMatchObject({ ok: false, status: 405 })
  })
})
