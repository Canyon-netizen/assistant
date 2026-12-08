// @vitest-environment jsdom
import { Context } from '@deepseek-ai/cordis'
import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render } from '@testing-library/react'
import { SlotRegistry } from '@deepseek-ai/dsh-client-ui-renderer/client'
import { apply, inject } from '../src/client/index.ts'
import { NexusBrandMark, NexusBrandName, NexusHeroMark } from '../src/client/NexusBrand.tsx'
import { apply as hostApply } from '../src/index.ts'

afterEach(() => {
  cleanup()
})

const HOLES = [
  'sidebar.brand.mark',
  'sidebar.brand.name',
  'conversation.hero.brand.mark',
] as const

async function bench() {
  const ctx = new Context()
  await ctx.plugin(SlotRegistry).await()
  const slots = ctx.get('slots') as SlotRegistry
  const disposeHoles = slots.register({
    name: 'root',
    children: Object.fromEntries(HOLES.map(name => [name, { kind: 'single', scope: 'root' }])),
  } as never, () => null)
  return { ctx, slots, disposeHoles }
}

describe('nexus browser-brand plugin', () => {
  it('keeps the host Loader entry inert', () => {
    expect(hostApply).not.toThrow()
  })

  it('declares slots as its only required service', () => {
    expect(inject).toEqual(['slots'])
  })

  it('registers sidebar mark, sidebar name, and hero mark and cleans up on dispose', async () => {
    const { ctx, slots } = await bench()
    const plugin = ctx.plugin({ apply, inject })
    await plugin.await()

    for (const hole of HOLES) {
      expect(slots.entries(hole).length).toBe(1)
    }

    const mark = render(<NexusBrandMark size={24} />)
    expect(mark.container.querySelector('svg')).not.toBeNull()
    const name = render(<NexusBrandName />)
    expect(name.getByText('Nexus')).toBeTruthy()
    expect(name.getByText('Research')).toBeTruthy()
    const hero = render(<NexusHeroMark size={34} />)
    expect(hero.container.querySelector('svg')?.getAttribute('width')).toBe('34')

    await plugin.dispose()
    for (const hole of HOLES) {
      expect(slots.entries(hole).length).toBe(0)
    }
  })
})
