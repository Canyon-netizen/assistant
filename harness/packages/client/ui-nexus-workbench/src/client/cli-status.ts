import type { NexusCliProviderInfo } from '@nexus/dsh-host-nexus-bridge/shared'

/**
 * Select the status copy for one local CLI provider.
 * @param item - installed CLI status supplied by the Host.
 * @returns the locale key for its observed availability.
 */
export function cliStatusLabel(item: NexusCliProviderInfo) {
  if (item.ready) return 'cli.ready'
  if (!item.installed) return 'cli.notInstalled'
  if (item.status === 'checking') return 'cli.checking'
  if (item.status === 'sign-in-required') return 'cli.signInRequired'
  return 'cli.unverified'
}
