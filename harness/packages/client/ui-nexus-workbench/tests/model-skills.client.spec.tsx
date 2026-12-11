// @vitest-environment jsdom
import { cleanup, fireEvent, render, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ModelSkillsTab } from '../src/client/tabs/ModelSkillsTab.tsx'
import { en } from '../src/client/locales.ts'
import { modelEn } from '../src/client/model-locales.ts'

afterEach(cleanup)

function json(value: object, status = 200): Response {
  return new Response(JSON.stringify(value), { status, headers: { 'content-type': 'application/json' } })
}

const copy = { ...en, ...modelEn }
const t = ((key: keyof typeof copy, values?: Record<string, string>) => {
  let text = copy[key]
  for (const [name, value] of Object.entries(values ?? {})) text = text.replaceAll(`{${name}}`, value)
  return text
}) as React.ComponentProps<typeof ModelSkillsTab>['t']

describe('model and skill management', () => {
  it('lists local models, queues a pull, and checks CLI only when requested', async () => {
    const fetcher = vi.fn(async (target: string | URL, init?: RequestInit) => {
      switch (String(target)) {
        case 'nexus/api/llm/models/local': return json({ models: ['example:local'] })
        case 'nexus/api/llm/pulls': return json({ tasks: [] })
        case 'nexus/api/llm/pull/suggestions': return json({ models: [] })
        case 'nexus/api/llm/ollama/status': return json({ installed: true, running: true, version: '0.0.1' })
        case 'nexus/api/llm/pull':
          expect(init?.method).toBe('POST')
          expect(JSON.parse(String(init?.body))).toEqual({ model: 'new:small' })
          return json({ status: 'ok', task: { id: 'aabbccddeeff', model: 'new:small', status: 'queued', percent: 0 } })
        case 'nexus/api/cli-agents/status':
          return json({ agents: [{ provider: 'codex_cli', label: 'Codex CLI', installed: true, version: '9.9.9' }] })
        default: throw new Error(`Unexpected request ${String(target)}`)
      }
    })
    const view = render(<ModelSkillsTab fetcher={fetcher} t={t} />)
    expect(await view.findByText('example:local')).toBeTruthy()
    fireEvent.click(view.getByRole('button', { name: 'Check Ollama service' }))
    expect(await view.findByText(/The Ollama service is running/)).toBeTruthy()
    fireEvent.change(view.getByLabelText('Model name or tag'), { target: { value: 'new:small' } })
    fireEvent.click(view.getByRole('button', { name: 'Pull model' }))
    expect(await view.findByText('Queued')).toBeTruthy()

    fireEvent.click(view.getByRole('button', { name: 'Local CLI' }))
    expect(fetcher.mock.calls.some(([path]) => path === 'nexus/api/cli-agents/status')).toBe(false)
    fireEvent.click(view.getByRole('button', { name: 'Check local CLI' }))
    expect(await view.findByText('Codex CLI')).toBeTruthy()
    expect(fetcher.mock.calls.filter(([path]) => path === 'nexus/api/cli-agents/status')).toHaveLength(1)
  })

  it('shows the backend memory budget and fit, and can fill a model tag without starting a pull', async () => {
    const memoryNote = 'Apple Silicon unified memory is shared by the CPU and GPU.'
    const fetcher = vi.fn(async (target: string | URL) => {
      switch (String(target)) {
        case 'nexus/api/llm/models/local': return json({ models: [] })
        case 'nexus/api/llm/pulls': return json({ tasks: [] })
        case 'nexus/api/llm/pull/suggestions':
          return json({
            memory_model: 'unified', memory_model_note: memoryNote, ram_budget_gb: 16, ram_unknown: false,
            models: [
              { tag: 'fixture:small', fits: true, ram_gb: 5 },
              { tag: 'fixture:large', fits: false, ram_gb: 28 },
            ],
          })
        default: throw new Error(`Unexpected request ${String(target)}`)
      }
    })
    const view = render(<ModelSkillsTab fetcher={fetcher} t={t} />)
    expect(await view.findByText(memoryNote)).toBeTruthy()
    expect(view.getByText('About 16 GB available for models')).toBeTruthy()
    expect(view.getByText('Fits memory budget')).toBeTruthy()
    expect(view.getByText('Exceeds memory budget')).toBeTruthy()
    expect(view.getByText('About 28 GB of memory required')).toBeTruthy()
    fireEvent.click(view.getByRole('button', { name: 'Use fixture:small' }))
    expect((view.getByRole('textbox', { name: 'Model name or tag' }) as HTMLInputElement).value).toBe('fixture:small')
    expect(fetcher.mock.calls.some(([target]) => String(target) === 'nexus/api/llm/pull')).toBe(false)
  })

  it('allows a manual pull when recommendations fail and keeps unknown memory distinct after retry', async () => {
    let attempts = 0
    const wrongMemoryNote = 'This note belongs to a different device.'
    const fetcher = vi.fn(async (target: string | URL, init?: RequestInit) => {
      switch (String(target)) {
        case 'nexus/api/llm/models/local': return json({ models: ['existing:model'] })
        case 'nexus/api/llm/pulls': return json({ tasks: [] })
        case 'nexus/api/llm/pull':
          expect(init?.method).toBe('POST')
          expect(JSON.parse(String(init?.body))).toEqual({ model: 'manual:model' })
          return json({ status: 'ok', task: { id: 'aabbccddeeff', model: 'manual:model', status: 'queued', percent: 0 } })
        case 'nexus/api/llm/pull/suggestions':
          if (++attempts === 1) return json({ detail: 'Unavailable' }, 503)
          return json({
            memory_model: 'discrete', memory_model_note: wrongMemoryNote, ram_budget_gb: null, ram_unknown: true,
            models: [{ tag: 'fixture:unknown', fits: null, ram_gb: 5 }],
          })
        default: throw new Error(`Unexpected request ${String(target)}`)
      }
    })
    const view = render(<ModelSkillsTab fetcher={fetcher} t={t} />)
    expect((await view.findByRole('alert')).textContent).toContain('Model recommendations could not be loaded')
    expect(await view.findByText('existing:model')).toBeTruthy()
    fireEvent.change(view.getByLabelText('Model name or tag'), { target: { value: 'manual:model' } })
    fireEvent.click(view.getByRole('button', { name: 'Pull model' }))
    expect(await view.findByText('Queued')).toBeTruthy()
    fireEvent.click(view.getByRole('button', { name: 'Reload recommendations' }))
    expect(await view.findByText('Memory fit unknown')).toBeTruthy()
    expect(view.queryByText('Fits memory budget')).toBeNull()
    expect(view.queryByText(wrongMemoryNote)).toBeNull()
    expect(view.queryByRole('alert')).toBeNull()
  })

  it('searches ModelScope explicitly and exposes a confirmed cancellation', async () => {
    const modelId = 'demo/fixture-gguf'
    const taskId = '012345abcdef'
    let cancelled = false
    const fetcher = vi.fn(async (target: string | URL, init?: RequestInit) => {
      const url = new URL(target, 'http://localhost')
      switch (url.pathname) {
        case '/nexus/api/llm/models/local': return json({ models: [] })
        case '/nexus/api/llm/pulls': return json({ tasks: [] })
        case '/nexus/api/llm/pull/suggestions': return json({ models: [] })
        case '/nexus/api/modelscope/tasks': return json({ tasks: cancelled ? [{ id: taskId, model_id: modelId, status: 'cancelled' }] : [] })
        case '/nexus/api/modelscope/models':
          expect(url.searchParams.get('q')).toBe('small/gguf')
          return json({ available: true, mode: 'http', models: [{ model_id: modelId, name: 'Fixture GGUF', is_gguf: true, size_gb: 2 }] })
        case '/nexus/api/modelscope/install':
          expect(init?.method).toBe('POST')
          expect(JSON.parse(String(init?.body))).toEqual({ model_id: modelId })
          return json({ ok: true, task_id: taskId, model_id: modelId, status: 'queued' })
        case `/nexus/api/modelscope/tasks/${taskId}/cancel`:
          expect(init?.method).toBe('POST')
          cancelled = true
          return json({ cancelled: true })
        default: throw new Error(`Unexpected request ${url.pathname}`)
      }
    })
    const view = render(<ModelSkillsTab fetcher={fetcher} t={t} />)
    fireEvent.click(view.getByRole('button', { name: 'ModelScope catalog' }))
    expect(await view.findByText('No download tasks yet.')).toBeTruthy()
    expect(fetcher.mock.calls.some(([path]) => String(path).includes('/modelscope/models?'))).toBe(false)
    fireEvent.change(view.getByRole('searchbox', { name: 'Model name or keyword' }), { target: { value: 'small/gguf' } })
    fireEvent.click(view.getByRole('button', { name: 'Search models' }))
    expect(await view.findByText('Fixture GGUF')).toBeTruthy()
    fireEvent.click(view.getByRole('button', { name: 'Install locally' }))
    fireEvent.click(await view.findByRole('button', { name: 'Cancel task' }))
    expect(await view.findByText('Cancelled')).toBeTruthy()
    fireEvent.click(view.getByRole('button', { name: 'Refresh list' }))
    await waitFor(() => expect(fetcher.mock.calls.filter(([path]) => path === 'nexus/api/modelscope/tasks')).toHaveLength(2))
  })

  it('persists module switches and handles a rejected write without changing the switch', async () => {
    let writes = 0
    const fetcher = vi.fn(async (target: string | URL, init?: RequestInit) => {
      switch (String(target)) {
        case 'nexus/api/llm/models/local': return json({ models: [] })
        case 'nexus/api/llm/pulls': return json({ tasks: [] })
        case 'nexus/api/llm/pull/suggestions': return json({ models: [] })
        case 'nexus/api/skills/list?details=true':
          return json({ skills: [{ name: 'paper_search', category: 'research', description: 'Search research papers.' }] })
        case 'nexus/api/feature-modules':
          if (init?.method === 'PUT') {
            writes += 1
            expect(JSON.parse(String(init.body))).toEqual({ modules: { paper_writing: writes === 1 } })
            if (writes === 2) return json({ detail: 'save failed' }, 422)
          }
          return json({ modules: [{ id: 'paper_writing', name: '写作', enabled: writes > 0 }] })
        default: throw new Error(`Unexpected request ${String(target)}`)
      }
    })
    const view = render(<ModelSkillsTab fetcher={fetcher} t={t} />)
    fireEvent.click(view.getByRole('button', { name: 'Research modules and skills' }))
    const toggle = await view.findByRole('checkbox', { name: 'Paper writing and submission' }) as HTMLInputElement
    expect(toggle.checked).toBe(false)
    fireEvent.click(toggle)
    await waitFor(() => expect(toggle.checked).toBe(true))
    fireEvent.click(toggle)
    expect(await view.findByRole('alert')).toBeTruthy()
    expect(toggle.checked).toBe(true)
    expect(within(view.getByText('paper_search').closest('details')!).getByText('Search research papers.')).toBeTruthy()
    fireEvent.change(view.getByRole('searchbox', { name: 'Filter skills by name or category' }), { target: { value: 'no match' } })
    expect(view.getByText('No matching skills.')).toBeTruthy()
  })
})
