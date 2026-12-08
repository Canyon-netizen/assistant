/** Nexus sidebar & home hero brand slot occupants. */
import type { Context as ClientContext } from '@deepseek-ai/cordis'
import type {} from '@deepseek-ai/dsh-client-ui-renderer/client'
import type {} from '@deepseek-ai/dsh-client-ui-sidebar/client'
import type {} from '@deepseek-ai/dsh-client-ui-conversation/client'
import { NexusBrandMark, NexusBrandName, NexusHeroMark } from './NexusBrand.tsx'

/** Required services: the UI slot registry. */
export const inject = ['slots']

/**
 * Register Nexus brand mark, name, and hero mark unconditionally.
 * @param ctx - Client root context.
 */
export function apply(ctx: ClientContext): void {
  ctx.slots.inject('sidebar.brand.mark', () =>
    ctx.slots.inject('sidebar.brand.name', function* () {
      yield ctx.slots.register({ name: 'sidebar.brand.mark' }, NexusBrandMark)
      yield ctx.slots.register({ name: 'sidebar.brand.name' }, NexusBrandName)
    }))
  ctx.slots.inject('conversation.hero.brand.mark', () =>
    ctx.slots.register({ name: 'conversation.hero.brand.mark' }, NexusHeroMark))
}
