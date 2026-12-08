/**
 * Local CLI LLM Adapter (`@nexus/dsh-llm-cli`):
 * - `codex-cli`: Official `codex app-server --listen stdio://` with live
 *   `model/list`, reasoning/text streaming, real token usage, and suspend-resume
 *   `dynamicTools` bridging.
 * - `minimax-cli`: Official `mcode acp` detected via binary presence only (zero
 *   startup or background probing, honoring off-peak rules) and invoked strictly
 *   on-demand.
 */

import type { Context } from '@deepseek-ai/cordis'
import { brandString } from '@deepseek-ai/dsh-brand'
import {
  LlmAdapter,
  type GenerateOptions,
  type LlmModelInfo,
  type LlmProviderInfo,
  type LlmResolvedModelInfo,
  type ReasoningEffortId,
  type StreamChunk,
} from '@deepseek-ai/dsh-llm'
import z from '@deepseek-ai/schemastery'
import { CodexLiveSessionManager, readCodexAccountAndModels } from './codex-client.ts'
import { findCliBinary, type CliProviderSnapshot } from './detect.ts'
import { streamMinimaxAcpTurn } from './minimax-client.ts'

export { findCliBinary, type CliProviderSnapshot } from './detect.ts'
export { CodexLiveSessionManager, readCodexAccountAndModels } from './codex-client.ts'
export { streamMinimaxAcpTurn } from './minimax-client.ts'
export { extractSystemAndTranscript, extractTrailingToolResults, toCodexDynamicTools } from './transcript.ts'

export const CODEX_CLI_PROVIDER = 'codex-cli'
export const MINIMAX_CLI_PROVIDER = 'minimax-cli'

const CODEX_FALLBACK_MODELS = ['gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-sol'] as const
const MINIMAX_STATIC_MODELS = ['minimax/MiniMax-M3.1-Flash', 'minimax/MiniMax-M4'] as const

export interface NexusCliLlmService {
  getSnapshot(): readonly CliProviderSnapshot[]
  refreshCodex(): Promise<void>
}

declare module '@deepseek-ai/cordis' {
  interface Context {
    nexusCliLlm?: NexusCliLlmService
  }
}

export const name = 'llm-cli'
export const inject = ['llm']

export interface Config {
  readonly codexBinary: string
  readonly minimaxBinary: string
  readonly enableCodex: boolean
  readonly enableMinimax: boolean
  readonly timeoutMs: number
}

export const Config: z<Config> = z.object({
  codexBinary: z.string().default(''),
  minimaxBinary: z.string().default(''),
  enableCodex: z.boolean().default(true),
  enableMinimax: z.boolean().default(true),
  timeoutMs: z.number().step(1).min(5_000).max(600_000).default(240_000),
})

class CliLlmAdapter extends LlmAdapter {
  constructor(
    private readonly state: {
      codexBin?: string | undefined
      minimaxBin?: string | undefined
      codexModels: readonly string[]
      codexPlan?: string | undefined
      codexLastProbeAt: number
    },
    private readonly codexSessions: CodexLiveSessionManager,
    private readonly refreshCodexFn: () => Promise<void>,
    private readonly timeoutMs: number,
  ) {
    super()
  }

  override providerInfo(provider: string): LlmProviderInfo {
    if (provider === CODEX_CLI_PROVIDER) {
      return { id: CODEX_CLI_PROVIDER, name: 'Codex CLI (本机订阅)' }
    }
    if (provider === MINIMAX_CLI_PROVIDER) {
      return { id: MINIMAX_CLI_PROVIDER, name: 'MiniMax Code CLI (mcode)' }
    }
    return { id: provider, name: provider }
  }

  override async listModels(provider: string): Promise<readonly LlmModelInfo[]> {
    if (provider === CODEX_CLI_PROVIDER) {
      if (this.state.codexBin && Date.now() - this.state.codexLastProbeAt > 5 * 60_000) {
        await this.refreshCodexFn()
      }
      return this.state.codexModels.map((id, idx) => ({
        provider: CODEX_CLI_PROVIDER,
        id,
        name: id,
        ...(idx === 0 ? { badge: { text: { en: 'CLI', zh: '本机 CLI' }, tone: 'success' as const } } : {}),
      }))
    }
    if (provider === MINIMAX_CLI_PROVIDER) {
      // Strictly static catalog — never spawn `mcode` during discovery
      return MINIMAX_STATIC_MODELS.map((id, idx) => ({
        provider: MINIMAX_CLI_PROVIDER,
        id,
        name: id,
        ...(idx === 0 ? { badge: { text: { en: 'On-Demand', zh: '按需 CLI' }, tone: 'info' as const } } : {}),
      }))
    }
    return []
  }

  override async resolveModel(provider: string, model: string): Promise<LlmResolvedModelInfo> {
    if (provider === CODEX_CLI_PROVIDER) {
      return {
        provider,
        id: model,
        name: model,
        context: { contextWindow: 272_000 },
        reasoning: {
          efforts: [
            { id: brandString<ReasoningEffortId>('low'), name: 'Low' },
            { id: brandString<ReasoningEffortId>('medium'), name: 'Medium' },
            { id: brandString<ReasoningEffortId>('high'), name: 'High' },
            { id: brandString<ReasoningEffortId>('xhigh'), name: 'Extra High' },
          ],
          defaultEffort: brandString<ReasoningEffortId>('medium'),
        },
      }
    }
    return {
      provider,
      id: model,
      name: model,
      context: { contextWindow: 204_800 },
    }
  }

  override async *stream(options: GenerateOptions): AsyncIterable<StreamChunk> {
    if (options.provider === CODEX_CLI_PROVIDER) {
      if (!this.state.codexBin) {
        yield {
          type: 'finish',
          reason: { kind: 'error', failure: { code: 'NO_ADAPTER', message: 'Codex CLI binary not found' } },
        }
        return
      }
      yield* this.codexSessions.streamTurn(this.state.codexBin, options, this.timeoutMs)
      return
    }
    if (options.provider === MINIMAX_CLI_PROVIDER) {
      if (!this.state.minimaxBin) {
        yield {
          type: 'finish',
          reason: { kind: 'error', failure: { code: 'NO_ADAPTER', message: 'MiniMax CLI (mcode) binary not found' } },
        }
        return
      }
      yield* streamMinimaxAcpTurn(this.state.minimaxBin, options, this.timeoutMs)
      return
    }
    yield {
      type: 'finish',
      reason: { kind: 'error', failure: { code: 'NO_ADAPTER', message: `Unknown CLI provider: ${options.provider}` } },
    }
  }
}

export function apply(ctx: Context, config: Config): void {
  const codexBin = config.enableCodex ? findCliBinary(config.codexBinary, 'CODEX_CLI_BIN', ['codex']) : undefined
  const minimaxBin = config.enableMinimax ? findCliBinary(config.minimaxBinary, 'MINIMAX_CLI_BIN', ['mcode']) : undefined

  const state: {
    codexBin?: string | undefined
    minimaxBin?: string | undefined
    codexModels: readonly string[]
    codexPlan?: string | undefined
    codexLastProbeAt: number
  } = {
    codexBin,
    minimaxBin,
    codexModels: CODEX_FALLBACK_MODELS,
    codexLastProbeAt: 0,
  }

  const codexSessions = new CodexLiveSessionManager()
  let refreshing: Promise<void> | undefined

  const refreshCodex = async (): Promise<void> => {
    const bin = state.codexBin
    if (!bin) return
    if (refreshing !== undefined) return refreshing
    const task = (async () => {
      try {
        const res = await readCodexAccountAndModels(bin)
        if (res.models.length > 0) state.codexModels = res.models
        if (res.planType || res.accountType) {
          state.codexPlan = [res.accountType, res.planType].filter(Boolean).join(' · ')
        }
        state.codexLastProbeAt = Date.now()
        ctx.emit('llm/models-updated', CODEX_CLI_PROVIDER)
      } catch {
        state.codexLastProbeAt = Date.now()
      } finally {
        refreshing = undefined
      }
    })()
    refreshing = task
    return task
  }

  const activeProviders: string[] = []
  if (codexBin) activeProviders.push(CODEX_CLI_PROVIDER)
  if (minimaxBin) activeProviders.push(MINIMAX_CLI_PROVIDER)

  if (activeProviders.length > 0) {
    const adapter = new CliLlmAdapter(state, codexSessions, refreshCodex, config.timeoutMs)
    const reg = ctx.llm.registerAdapter(activeProviders, adapter)
    ctx.effect(() => () => {
      reg()
      codexSessions.disposeAll()
    }, 'llm-cli: adapter registration')
  }

  if (codexBin) {
    void refreshCodex()
  }

  const service: NexusCliLlmService = {
    refreshCodex,
    getSnapshot: (): readonly CliProviderSnapshot[] => [
      {
        id: CODEX_CLI_PROVIDER,
        displayName: 'Codex CLI (本机订阅)',
        installed: codexBin !== undefined,
        binary: codexBin,
        ready: codexBin !== undefined,
        accountSummary: state.codexPlan,
        modelsCount: codexBin ? state.codexModels.length : 0,
        defaultModel: state.codexModels[0] ?? 'gpt-6.2-sol',
        note: codexBin ? '官方 codex app-server 直连（支持流式与工具调用）' : '未检测到 codex 命令',
      },
      {
        id: MINIMAX_CLI_PROVIDER,
        displayName: 'MiniMax Code CLI (mcode)',
        installed: minimaxBin !== undefined,
        binary: minimaxBin,
        ready: minimaxBin !== undefined,
        modelsCount: minimaxBin ? MINIMAX_STATIC_MODELS.length : 0,
        defaultModel: MINIMAX_STATIC_MODELS[0],
        note: minimaxBin ? '按需 ACP 调用（20:00–23:00 零探测避峰）' : '未检测到 mcode 命令',
      },
    ],
  }

  const disposeProvider = ctx.provide('nexusCliLlm', service)
  ctx.effect(() => () => { void disposeProvider() }, 'llm-cli: service')
}
