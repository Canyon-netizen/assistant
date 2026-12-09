// @vitest-environment jsdom
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { BackendSupervisorCard } from '../src/client/BackendSupervisorCard.tsx'
import { en, type NexusWorkbenchKey } from '../src/client/locales.ts'

afterEach(cleanup)

it('shows which port is occupied and sends a restart only when requested', async () => {
  const fetcher = vi.fn(async () => new Response('{"mode":"occupied","managedBySupervisor":false}'))
  const onRefresh = vi.fn(async () => undefined)
  const t = (key: NexusWorkbenchKey, fields?: Record<string, string>): string => {
    let label: string = en[key]
    for (const [name, value] of Object.entries(fields ?? {})) label = label.replaceAll(`{${name}}`, value)
    return label
  }
  const view = render(
    <BackendSupervisorCard
      backend={{
        url: 'http://127.0.0.1:7867',
        reachable: false,
        supervisor: { mode: 'occupied', managedBySupervisor: false },
      }}
      fetcher={fetcher}
      onRefresh={onRefresh}
      t={t as never}
    />,
  )
  expect(view.getByRole('status').textContent).toContain('7867')
  expect(fetcher).not.toHaveBeenCalled()
  fireEvent.click(view.getByRole('button', { name: en['bridge.backendRestart'] }))
  await waitFor(() => expect(onRefresh).toHaveBeenCalledOnce())
  expect(fetcher).toHaveBeenCalledWith('nexus/backend/restart', expect.objectContaining({ method: 'POST' }))
})
