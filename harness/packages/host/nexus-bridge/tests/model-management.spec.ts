import { describe, expect, it } from 'vitest'
import { resolveAllowedBackendPath } from '../src/proxy.ts'

describe('model and skill management proxy', () => {
  it.each([
    ['GET', '/llm/models/local'],
    ['GET', '/llm/ollama/status'],
    ['GET', '/llm/pull/suggestions'],
    ['GET', '/llm/pulls'],
    ['GET', '/modelscope/status'],
    ['GET', '/modelscope/models'],
    ['GET', '/modelscope/tasks'],
    ['GET', '/cli-agents/status'],
    ['GET', '/feature-modules'],
    ['GET', '/skills/list'],
    ['POST', '/llm/pull'],
    ['POST', '/llm/pulls/012345abcdef/cancel'],
    ['POST', '/modelscope/install'],
    ['POST', '/modelscope/tasks/abcdef012345/cancel'],
    ['PUT', '/feature-modules'],
  ])('allows %s %s', (method, route) => {
    expect(resolveAllowedBackendPath(method, route)).toEqual({ ok: true, targetPath: `/api${route}` })
  })

  it.each([
    ['POST', '/cli-agents/status', 405],
    ['POST', '/llm/pull/suggestions', 405],
    ['POST', '/cli-agents/run', 403],
    ['POST', '/llm/pulls/not-a-task/cancel', 403],
    ['GET', '/modelscope/install', 405],
    ['PUT', '/skills/list', 405],
    ['DELETE', '/feature-modules', 405],
  ])('rejects %s %s', (method, route, status) => {
    expect(resolveAllowedBackendPath(method, route)).toMatchObject({ ok: false, status })
  })
})
