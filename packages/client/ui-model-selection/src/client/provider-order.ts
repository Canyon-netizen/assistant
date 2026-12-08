/** Shared provider display order for the composer and command model pickers. */

function providerRank(id: string): number {
  if (id === 'codex-cli') return 0
  if (id === 'minimax-cli') return 1
  if (id === 'deepseek-account') return 2
  if (id === 'deepseek-official') return 3
  return 4
}

/**
 * Put local CLI providers first, then DeepSeek account/official routes, preserving every other relative order.
 * @param groups - Provider groups in catalog order.
 * @returns a sorted copy; model order within each group is unchanged.
 */
export function orderModelProviders<T extends { readonly id: string }>(groups: readonly T[]): T[] {
  return groups.toSorted((left, right) => providerRank(left.id) - providerRank(right.id))
}
