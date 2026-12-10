// @vitest-environment jsdom
import { act, cleanup, render } from '@testing-library/react'
import type { ComponentProps } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { en } from '../src/client/locales.ts'
import { ProjectRuntimePanel } from '../src/client/tabs/ProjectRuntimePanel.tsx'

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

const t = ((key: keyof typeof en) => en[key]) as ComponentProps<typeof ProjectRuntimePanel>['t']

describe('Project runtime foreground pause', () => {
  it('shows the pause reason and reads the resumed state without replacing the task', async () => {
    let paused = true
    const fetcher = vi.fn(async () => new Response(JSON.stringify({ tasks: [{
      task_id: 't',
      title: 'Analyze the same experiment',
      status: paused ? 'queued' : 'running',
      pause_reason: paused ? 'foreground_chat' : '',
      current_step: paused ? '' : 'Reading the saved experiment',
      progress_pct: 20,
      channel: 'web_ui',
      error_message: '',
      approval: null,
      runs: [],
    }] }), { headers: { 'content-type': 'application/json' } }))

    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const project = render(<ProjectRuntimePanel projectId={'a'.repeat(32)} fetcher={fetcher} t={t} />)
    await act(async () => {})
    expect(project.getByText(en['runtime.paused'])).toBeTruthy()
    expect(project.getByText(en['runtime.foregroundPause'])).toBeTruthy()
    expect(project.getByText('Analyze the same experiment')).toBeTruthy()

    paused = false
    await act(async () => { vi.advanceTimersByTime(2500) })
    expect(project.getByText(en['runtime.status.running'])).toBeTruthy()
    expect(project.getByText('Reading the saved experiment · 20%')).toBeTruthy()
    expect(project.queryByText(en['runtime.foregroundPause'])).toBeNull()
    expect(fetcher).toHaveBeenCalledTimes(2)
  })
})
