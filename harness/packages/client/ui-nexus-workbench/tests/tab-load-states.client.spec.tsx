// @vitest-environment jsdom
import { cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Fetcher } from '../src/client/api.ts'
import { en } from '../src/client/locales.ts'
import { HomeTasksTab } from '../src/client/tabs/HomeTasksTab.tsx'
import { IdeasTab } from '../src/client/tabs/IdeasTab.tsx'
import { ImBotTab } from '../src/client/tabs/ImBotTab.tsx'
import { ProjectsTab } from '../src/client/tabs/ProjectsTab.tsx'
import { StudioTab } from '../src/client/tabs/StudioTab.tsx'

afterEach(cleanup)
const t = ((key: keyof typeof en) => en[key]) as React.ComponentProps<typeof HomeTasksTab>['t']
const noop = () => undefined

describe('workbench loading and empty states', () => {
  it.each([
    { name: 'home', empty: en['home.todosEmpty'], panel: (fetcher: Fetcher) => <HomeTasksTab fetcher={fetcher} t={t} /> },
    { name: 'projects', empty: en['projects.empty'], panel: (fetcher: Fetcher) => <ProjectsTab fetcher={fetcher} onExplore={() => undefined} t={t} onStartChat={noop} /> },
    { name: 'ideas', empty: en['ideas.mapsEmpty'], panel: (fetcher: Fetcher) => <IdeasTab fetcher={fetcher} t={t} onStartChat={noop} /> },
    { name: 'studio', empty: en['studio.manuscriptsEmpty'], panel: (fetcher: Fetcher) => <StudioTab fetcher={fetcher} t={t} onStartChat={noop} onOpenImTab={noop} /> },
    { name: 'IM', empty: en['im.eventsEmpty'], panel: (fetcher: Fetcher) => <ImBotTab fetcher={fetcher} t={t} /> },
  ])('shows loading, distinguishes failure from empty, and retries in $name', async ({ name, empty, panel }) => {
    let finishLoad: () => void = () => undefined
    const loadGate = new Promise<void>(resolve => { finishLoad = resolve })
    let failing = true
    const fetcher = vi.fn(async () => {
      await loadGate
      return new Response('{}', { status: failing ? 503 : 200, headers: { 'content-type': 'application/json' } })
    })
    const view = render(panel(fetcher))
    expect(view.getByText(en['tabLoad.loading'])).toBeTruthy()
    expect(view.queryByText(empty)).toBeNull()
    finishLoad()
    expect(await view.findByText(en['tabLoad.failed'])).toBeTruthy()
    expect(view.queryByText(empty)).toBeNull()
    if (name === 'IM') {
      expect(view.getByRole('button', { name: en['im.saveBtn'] }).hasAttribute('disabled')).toBe(true)
    }

    failing = false
    const refreshLabel = name === 'studio' ? en['studio.refresh'] : en['action.refresh']
    fireEvent.click(view.getByRole('button', { name: refreshLabel }))
    expect(await view.findByText(empty)).toBeTruthy()
    expect(view.queryByText(en['tabLoad.failed'])).toBeNull()
    if (name === 'IM') {
      expect(view.getByRole('button', { name: en['im.saveBtn'] }).hasAttribute('disabled')).toBe(false)
    }
  })
})
