/**
 * Local CLI LLM Adapter (`@nexus/dsh-llm-cli`):
 * - `codex-cli`: Official `codex app-server --listen stdio://` with live
 *   `model/list`, `config/read` reasoning effort sync, reasoning/text streaming,
 *   real token usage, and suspend-resume `dynamicTools` bridging.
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
import {
  CodexLiveSessionManager,
  formatEffortLabel,
  readCodexAccountAndModels,
  type CodexAuthState,
  type CodexModelMetadata,
  type CodexReasoningEffortSpec,
} from './codex-client.ts'
import { findCliBinary, type CliProviderSnapshot } from './detect.ts'
import { streamMinimaxAcpTurn } from './minimax-client.ts'

export {
  findCliBinary,
  parseLoopbackProxyEndpoint,
  sanitizeCliSubprocessEnv,
  type CliProviderSnapshot,
} from './detect.ts'
export {
  CodexLiveSessionManager,
  formatEffortLabel,
  readCodexAccountAndModels,
  type CodexModelMetadata,
  type CodexProbeResult,
  type CodexReasoningEffortSpec,
} from './codex-client.ts'
export { streamMinimaxAcpTurn } from './minimax-client.ts'
export {
  extractSystemAndTranscript,
  extractTrailingToolResults,
  toCodexDynamicTools,
  toCodexDynamicToolsWithMap,
} from './transcript.ts'

export const CODEX_CLI_PROVIDER = 'codex-cli'
export const MINIMAX_CLI_PROVIDER = 'minimax-cli'

const CODEX_FALLBACK_EFFORTS: readonly CodexReasoningEffortSpec[] = [
  { id: 'low', name: 'Low', description: 'Fast responses with lighter reasoning' },
  { id: 'medium', name: 'Medium', description: 'Balances speed and reasoning depth for everyday tasks' },
  { id: 'high', name: 'High', description: 'Greater reasoning depth for complex problems' },
  { id: 'xhigh', name: 'Extra High', description: 'Extra high reasoning depth for complex problems' },
  { id: 'max', name: 'Max', description: 'Maximum reasoning depth for the hardest problems' },
  { id: 'ultra', name: 'Ultra', description: 'Maximum reasoning with automatic task delegation' },
]

const CODEX_FALLBACK_CATALOG: readonly CodexModelMetadata[] = [
  {
    id: 'gpt-6.2-sol',
    displayName: 'GPT-6.2-Sol',
    supportedReasoningEfforts: CODEX_FALLBACK_EFFORTS,
    defaultReasoningEffort: 'low',
    inputModalities: ['text', 'image'],
    isDefault: true,
  },
  {
    id: 'gpt-6.2-astra',
    displayName: 'GPT-6.2-Astra',
    supportedReasoningEfforts: CODEX_FALLBACK_EFFORTS,
    defaultReasoningEffort: 'low',
    inputModalities: ['text', 'image'],
  },
  {
    id: 'gpt-6.1-sol',
    displayName: 'GPT-6.1-Sol',
    supportedReasoningEfforts: CODEX_FALLBACK_EFFORTS,
    defaultReasoningEffort: 'low',
    inputModalities: ['text', 'image'],
  },
]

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
  /** Path to an executable Codex CLI, with discovery when empty. */
  readonly codexBinary: string
  /** Path to an executable MiniMax Code CLI, with discovery when empty. */
  readonly minimaxBinary: string
  /** Register the Codex route when a Codex executable is detected. */
  readonly enableCodex: boolean
  /** Register the on-demand MiniMax route when a MiniMax Code executable is detected. */
  readonly enableMinimax: boolean
  /** Time budget in milliseconds for a CLI model turn. */
  readonly timeoutMs: number
}

export const Config: z<Config> = z.object({
  codexBinary: z.string().default(''),
  minimaxBinary: z.string().default(''),
  enableCodex: z.boolean().default(true),
  enableMinimax: z.boolean().default(true),
  timeoutMs: z.number().step(1).min(5_000).max(600_000).default(240_000),
})

interface CliAdapterState {
  codexBin?: string | undefined
  minimaxBin?: string | undefined
  codexAuth: CodexAuthState | 'checking'
  codexCatalog: readonly CodexModelMetadata[]
  codexPlan?: string | undefined
  codexConfiguredModel?: string | undefined
  codexConfiguredEffort?: string | undefined
  codexLastProbeAt: number
}

function orderCodexCatalog(
  catalog: readonly CodexModelMetadata[],
  configuredModel: string | undefined,
): CodexModelMetadata[] {
  if (!configuredModel) return [...catalog]
  return [...catalog].sort((a, b) => {
    const aRank = a.id === configuredModel ? 0 : (a.isDefault ? 1 : 2)
    const bRank = b.id === configuredModel ? 0 : (b.isDefault ? 1 : 2)
    return aRank - bRank
  })
}

class CliLlmAdapter extends LlmAdapter {
  constructor(
    private readonly state: CliAdapterState,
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

  override preferredModel(provider: string): string | undefined {
    if (provider !== CODEX_CLI_PROVIDER || this.state.codexAuth !== 'ready') return undefined
    const { codexCatalog, codexConfiguredModel } = this.state
    return (codexCatalog.find(entry => entry.id === codexConfiguredModel)
      ?? codexCatalog.find(entry => entry.isDefault)
      ?? codexCatalog[0])?.id
  }

  override async listModels(provider: string): Promise<readonly LlmModelInfo[]> {
    if (provider === CODEX_CLI_PROVIDER) {
      await this.refreshCodexFn()
      if (this.state.codexAuth !== 'ready') return []
      const ordered = orderCodexCatalog(this.state.codexCatalog, this.state.codexConfiguredModel)
      return ordered.map((entry, idx) => ({
        provider: CODEX_CLI_PROVIDER,
        id: entry.id,
        name: entry.displayName || entry.id,
        ...(entry.description === undefined ? {} : { description: entry.description }),
        ...(entry.inputModalities === undefined ? {} : { inputModalities: entry.inputModalities }),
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
      await this.refreshCodexFn()
      const meta = this.state.codexCatalog.find(entry => entry.id === model)
      const effortSpecs = meta && meta.supportedReasoningEfforts.length > 0
        ? meta.supportedReasoningEfforts
        : CODEX_FALLBACK_EFFORTS
      const efforts = effortSpecs.map(item => ({
        id: brandString<ReasoningEffortId>(item.id),
        name: item.name || formatEffortLabel(item.id),
        ...(item.description === undefined ? {} : { description: item.description }),
      }))

      const configured = this.state.codexConfiguredEffort
      const modelDefault = meta?.defaultReasoningEffort
      let defaultId: string | undefined
      if (configured && effortSpecs.some(e => e.id === configured)) {
        defaultId = configured
      } else if (modelDefault && effortSpecs.some(e => e.id === modelDefault)) {
        defaultId = modelDefault
      } else {
        defaultId = effortSpecs[0]?.id
      }

      return {
        provider,
        id: model,
        name: meta?.displayName ?? model,
        ...(meta?.description === undefined ? {} : { description: meta.description }),
        ...(meta?.inputModalities === undefined ? {} : { inputModalities: meta.inputModalities }),
        reasoning: {
          efforts,
          ...(defaultId === undefined ? {} : { defaultEffort: brandString<ReasoningEffortId>(defaultId) }),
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
      await this.refreshCodexFn()
      if (this.state.codexAuth === 'sign-in-required') {
        yield {
          type: 'finish',
          reason: { kind: 'error', failure: { code: 'MISSING_CREDENTIAL', message: 'Sign in to Codex to use this model' } },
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

  const state: CliAdapterState = {
    codexBin,
    minimaxBin,
    codexAuth: codexBin ? 'checking' : 'unverified',
    codexCatalog: CODEX_FALLBACK_CATALOG,
    codexLastProbeAt: 0,
  }

  let refreshing: Promise<void> | undefined
  let disposed = false

  const refreshCodex = async (): Promise<void> => {
    const bin = state.codexBin
    if (!bin || disposed) return
    if (refreshing !== undefined) return refreshing
    const ttl = state.codexAuth === 'ready' ? 5 * 60_000 : 15_000
    if (state.codexLastProbeAt !== 0 && Date.now() - state.codexLastProbeAt <= ttl) return
    const task = (async () => {
      try {
        const res = await readCodexAccountAndModels(bin)
        state.codexAuth = res.authState
        state.codexCatalog = res.modelDetails.length > 0 ? res.modelDetails : CODEX_FALLBACK_CATALOG
        state.codexPlan = [res.accountType, res.planType].filter(Boolean).join(' · ') || undefined
        state.codexConfiguredModel = res.configuredModel
        state.codexConfiguredEffort = res.configuredReasoningEffort
      } catch {
        state.codexAuth = 'unverified'
        state.codexPlan = undefined
      } finally {
        state.codexLastProbeAt = Date.now()
        refreshing = undefined
        if (!disposed) ctx.emit('llm/models-updated', CODEX_CLI_PROVIDER)
      }
    })()
    refreshing = task
    return task
  }

  const activeProviders: string[] = []
  if (codexBin) activeProviders.push(CODEX_CLI_PROVIDER)
  if (minimaxBin) activeProviders.push(MINIMAX_CLI_PROVIDER)

  if (activeProviders.length > 0) {
    const codexSessions = new CodexLiveSessionManager()
    const adapter = new CliLlmAdapter(state, codexSessions, refreshCodex, config.timeoutMs)
    const reg = ctx.llm.registerAdapter(activeProviders, adapter)
    ctx.effect(() => () => {
      reg()
      return codexSessions.disposeAll()
    }, 'llm-cli: adapter registration')
  }

  if (codexBin) {
    void refreshCodex()
  }

  const service: NexusCliLlmService = {
    refreshCodex,
    getSnapshot: (): readonly CliProviderSnapshot[] => {
      const codexDefault = state.codexConfiguredModel ?? state.codexCatalog[0]?.id ?? 'gpt-6.2-sol'
      const effortSuffix = state.codexConfiguredEffort
        ? `（默认推理：${state.codexConfiguredEffort}）`
        : ''
      return [
        {
          id: CODEX_CLI_PROVIDER,
          displayName: 'Codex CLI (本机订阅)',
          installed: codexBin !== undefined,
          binary: codexBin,
          ready: state.codexAuth === 'ready',
          status: state.codexAuth,
          accountSummary: state.codexPlan,
          modelsCount: state.codexAuth === 'ready' ? state.codexCatalog.length : 0,
          defaultModel: codexDefault,
          note: codexBin ? `官方 codex app-server 直连${effortSuffix}` : '未检测到 codex 命令',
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
      ]
    },
  }

  const disposeProvider = ctx.provide('nexusCliLlm', service)
  ctx.effect(() => () => {
    disposed = true
    void disposeProvider()
  }, 'llm-cli: service')
}
