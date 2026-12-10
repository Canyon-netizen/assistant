import type { TokenUsage } from '@deepseek-ai/dsh-llm/types'

/** Provider ID carried by Codex CLI request records. */
export const CODEX_CLI_PROVIDER = 'codex-cli'

/**
 * Identify Codex records written before the adapter distinguished request
 * context from cumulative thread usage.
 * @param usage - recorded sample.
 * @param provider - provider of the sampled request.
 * @returns whether the record lacks enough data for exact accounting.
 */
export function isLegacyCodexUsage(usage: TokenUsage, provider: string | undefined): boolean {
  return provider === CODEX_CLI_PROVIDER && usage.context === undefined
}
