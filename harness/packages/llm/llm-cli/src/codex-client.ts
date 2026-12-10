import { spawn, type ChildProcess } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { brandString } from '@deepseek-ai/dsh-brand'
import type { GenerateOptions, StreamChunk, TokenUsage, ToolCallId } from '@deepseek-ai/dsh-llm'
import { appendLoopbackNoProxy, sanitizeCliSubprocessEnv } from './detect.ts'
import {
  extractSystemAndTranscript,
  extractTrailingToolResults,
  toCodexDynamicToolsWithMap,
} from './transcript.ts'

export interface JsonRpcMessage {
  readonly id?: number | string
  readonly method?: string
  readonly params?: Record<string, unknown>
  readonly result?: Record<string, unknown>
  readonly error?: { readonly code?: number; readonly message?: string }
}

function redactProviderLine(line: string): string {
  return line
    .replace(/Bearer\s+[a-z0-9._-]+/gi, 'Bearer [REDACTED]')
    .replace(/\bsk-[A-Za-z0-9_-]{8,}/g, 'sk-[REDACTED]')
}

/**
 * Newline-delimited JSON-RPC 2.0 subprocess wrapper for `codex app-server`.
 * Uses an isolated temp working directory and an async message queue.
 */
export class JsonRpcLineProcess {
  readonly tempDir: string
  private readonly child: ChildProcess
  private readonly exited: Promise<void>
  private closing?: Promise<void>
  private readonly queue: Array<JsonRpcMessage | null> = []
  private readonly waiters: Array<(msg: JsonRpcMessage | null) => void> = []
  private readonly stderrLines: string[] = []
  private stderrTotalChars = 0
  private closed = false
  private nextId = 0

  constructor(binary: string, args: readonly string[], env?: Record<string, string>) {
    this.tempDir = mkdtempSync(path.join(os.tmpdir(), 'nexus-cli-'))
    const baseEnv = env ?? process.env
    this.child = spawn(binary, [...args], {
      cwd: this.tempDir,
      env: {
        ...baseEnv,
        NO_PROXY: appendLoopbackNoProxy(baseEnv.NO_PROXY),
        no_proxy: appendLoopbackNoProxy(baseEnv.no_proxy),
      },
      stdio: ['pipe', 'pipe', 'pipe'],
    })
    let buffer = ''
    this.child.stdout?.on('data', (chunk: Buffer) => {
      buffer += chunk.toString('utf8')
      let newlineIdx = buffer.indexOf('\n')
      while (newlineIdx !== -1) {
        const line = buffer.slice(0, newlineIdx).trim()
        buffer = buffer.slice(newlineIdx + 1)
        if (line.length > 0) {
          try {
            const parsed = JSON.parse(line) as JsonRpcMessage
            if (typeof parsed === 'object' && parsed !== null) this.push(parsed)
          } catch { /* ignore malformed stdout lines */ }
        }
        newlineIdx = buffer.indexOf('\n')
      }
    })
    let stderrBuffer = ''
    this.child.stderr?.on('data', (chunk: Buffer) => {
      stderrBuffer += chunk.toString('utf8')
      let newlineIdx = stderrBuffer.indexOf('\n')
      while (newlineIdx !== -1) {
        this.pushStderrLine(stderrBuffer.slice(0, newlineIdx))
        stderrBuffer = stderrBuffer.slice(newlineIdx + 1)
        newlineIdx = stderrBuffer.indexOf('\n')
      }
    })
    this.child.stderr?.on('end', () => {
      if (stderrBuffer.trim().length > 0) {
        this.pushStderrLine(stderrBuffer)
        stderrBuffer = ''
      }
    })
    this.exited = new Promise((resolve) => {
      const finish = (): void => {
        this.push(null)
        resolve()
      }
      this.child.once('exit', finish)
      this.child.on('error', () => {
        if (this.child.pid === undefined) finish()
      })
    })
    this.child.stdin?.on('error', () => this.push(null))
  }

  private pushStderrLine(rawLine: string): void {
    const trimmed = redactProviderLine(rawLine.trim())
    if (trimmed.length === 0) return
    const bounded = trimmed.length > 256 ? `${trimmed.slice(0, 253)}...` : trimmed
    this.stderrLines.push(bounded)
    this.stderrTotalChars += bounded.length
    while (this.stderrLines.length > 8 || this.stderrTotalChars > 1024) {
      const removed = this.stderrLines.shift()
      if (removed === undefined) break
      this.stderrTotalChars -= removed.length
    }
  }

  getStderrTail(): string {
    return this.stderrLines.join(' | ')
  }

  private push(msg: JsonRpcMessage | null): void {
    const waiter = this.waiters.shift()
    if (waiter !== undefined) {
      waiter(msg)
      return
    }
    this.queue.push(msg)
  }

  send(payload: Record<string, unknown>): void {
    if (this.closed || !this.child.stdin || this.child.stdin.destroyed) return
    this.child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', ...payload })}\n`)
  }

  nextMessage(deadlineMs: number, signal?: AbortSignal): Promise<JsonRpcMessage | null> {
    if (this.queue.length > 0) {
      return Promise.resolve(this.queue.shift() ?? null)
    }
    if (this.closed) return Promise.resolve(null)
    if (signal?.aborted) return Promise.resolve(null)

    return new Promise((resolve) => {
      const remaining = Math.max(1, deadlineMs - Date.now())
      let settled = false
      const finish = (msg: JsonRpcMessage | null): void => {
        if (settled) return
        settled = true
        clearTimeout(timer)
        signal?.removeEventListener('abort', onAbort)
        const idx = this.waiters.indexOf(onMessage)
        if (idx >= 0) this.waiters.splice(idx, 1)
        resolve(msg)
      }
      const onMessage = (msg: JsonRpcMessage | null): void => finish(msg)
      const onAbort = (): void => finish(null)
      const timer = setTimeout(() => finish(null), remaining)
      this.waiters.push(onMessage)
      signal?.addEventListener('abort', onAbort, { once: true })
    })
  }

  async request(
    method: string,
    params: Record<string, unknown>,
    deadlineMs: number,
    signal?: AbortSignal,
    deferred?: JsonRpcMessage[],
  ): Promise<Record<string, unknown>> {
    signal?.throwIfAborted()
    this.nextId += 1
    const id = this.nextId
    this.send({ id, method, params })
    while (Date.now() < deadlineMs && !signal?.aborted) {
      const msg = await this.nextMessage(deadlineMs, signal)
      if (msg === null) break
      if (msg.method === undefined && msg.id === id) {
        if (msg.error) {
          throw new Error(msg.error.message || `Codex ${method} failed`)
        }
        return msg.result ?? {}
      }
      if (deferred !== undefined && msg.method !== undefined && (msg.id === undefined || msg.method === 'item/tool/call')) {
        deferred.push(msg)
      } else if (msg.method !== undefined && msg.id !== undefined) {
        this.denyServerRequest(msg)
      }
    }
    const tail = this.getStderrTail()
    const suffix = tail.length > 0 ? ` (${tail})` : ''
    throw new Error(`Codex ${method} timed out or disconnected${suffix}`)
  }

  denyServerRequest(msg: JsonRpcMessage): void {
    if (msg.id === undefined) return
    if (msg.method === 'item/commandExecution/requestApproval' || msg.method === 'item/fileChange/requestApproval') {
      this.send({ id: msg.id, result: { decision: 'decline' } })
      return
    }
    this.send({ id: msg.id, error: { code: -32601, message: 'unauthorized' } })
  }

  /**
   * Stop the JSON-RPC child and release its pipes and working directory.
   * @returns completion after the child exits and cleanup settles.
   */
  close(): Promise<void> {
    if (this.closing !== undefined) return this.closing
    this.closed = true
    while (this.waiters.length > 0) {
      this.waiters.shift()?.(null)
    }
    let forceTimer: ReturnType<typeof setTimeout> | undefined
    if (this.child.exitCode === null && this.child.signalCode === null) {
      try { this.child.kill('SIGTERM') } catch { /* ignore */ }
      forceTimer = setTimeout(() => {
        if (this.child.exitCode === null && this.child.signalCode === null) {
          try { this.child.kill('SIGKILL') } catch { /* ignore */ }
        }
      }, 1000)
      forceTimer.unref()
    }
    this.closing = this.exited.then(() => {
      clearTimeout(forceTimer)
      this.child.stdin?.destroy()
      this.child.stdout?.destroy()
      this.child.stderr?.destroy()
      try { rmSync(this.tempDir, { recursive: true, force: true }) } catch { /* ignore */ }
    })
    return this.closing
  }
}

export interface CodexReasoningEffortSpec {
  readonly id: string
  readonly name: string
  readonly description?: string | undefined
}

export interface CodexModelMetadata {
  readonly id: string
  readonly displayName: string
  readonly description?: string | undefined
  readonly supportedReasoningEfforts: readonly CodexReasoningEffortSpec[]
  readonly defaultReasoningEffort?: string | undefined
  readonly inputModalities?: readonly ('text' | 'image')[] | undefined
  readonly isDefault?: boolean | undefined
}

export type CodexAuthState = 'ready' | 'sign-in-required' | 'unverified'

export interface CodexProbeResult {
  readonly authState: CodexAuthState
  readonly accountType?: string | undefined
  readonly planType?: string | undefined
  readonly models: readonly string[]
  readonly modelDetails: readonly CodexModelMetadata[]
  readonly configuredModel?: string | undefined
  readonly configuredReasoningEffort?: string | undefined
}

const EFFORT_LABELS: Readonly<Record<string, string>> = {
  none: 'None',
  minimal: 'Minimal',
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  xhigh: 'Extra High',
  max: 'Max',
  ultra: 'Ultra',
}

export function formatEffortLabel(id: string): string {
  const known = EFFORT_LABELS[id]
  if (known !== undefined) return known
  return id.length > 0 ? `${id.slice(0, 1).toUpperCase()}${id.slice(1)}` : id
}

function parseEffortSpecs(raw: unknown): CodexReasoningEffortSpec[] {
  if (!Array.isArray(raw)) return []
  const efforts: CodexReasoningEffortSpec[] = []
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue
    const rec = item as { reasoningEffort?: unknown; description?: unknown }
    const id = typeof rec.reasoningEffort === 'string' ? rec.reasoningEffort.trim() : ''
    if (!id) continue
    const description = typeof rec.description === 'string' && rec.description.length > 0
      ? rec.description
      : undefined
    efforts.push({ id, name: formatEffortLabel(id), description })
  }
  return efforts
}

function parseModalities(raw: unknown): readonly ('text' | 'image')[] | undefined {
  if (!Array.isArray(raw)) return undefined
  const out: Array<'text' | 'image'> = []
  for (const m of raw) {
    if (m === 'text' || m === 'image') out.push(m)
  }
  return out.length > 0 ? out : undefined
}

/**
 * Query local `codex app-server` for account plan type (never email/token),
 * available models + reasoning capabilities via `model/list`, and non-secret
 * active CLI defaults via `config/read`.
 * @param binary - path to the local Codex executable.
 * @param timeoutMs - total time budget for account and model discovery after spawn.
 * @returns readiness, non-secret CLI defaults, and discovered models.
 */
export async function readCodexAccountAndModels(
  binary: string,
  // Codex gives workspace routing 15 seconds during account/read. Allow for
  // that work, the initialize handshake, and the model discovery requests.
  timeoutMs = 20_000,
): Promise<CodexProbeResult> {
  const cleanEnv = await sanitizeCliSubprocessEnv()
  const proc = new JsonRpcLineProcess(binary, ['app-server', '--listen', 'stdio://'], cleanEnv)
  const deadline = Date.now() + timeoutMs
  try {
    await proc.request('initialize', {
      clientInfo: { name: 'nexus-dsh', version: '1.0' },
      capabilities: { experimentalApi: true },
    }, deadline)
    proc.send({ method: 'initialized' })

    let authState: CodexAuthState = 'unverified'
    let accountType: string | undefined
    let planType: string | undefined
    try {
      const result = await proc.request('account/read', { refreshToken: false }, deadline)
      const account = result.account as { type?: unknown; planType?: unknown } | null | undefined
      if (typeof account?.type === 'string' && account.type.length > 0) accountType = account.type
      if (typeof account?.planType === 'string') planType = account.planType
      if (accountType !== undefined || result.requiresOpenaiAuth === false) authState = 'ready'
      else if (account === null && result.requiresOpenaiAuth === true) authState = 'sign-in-required'
    } catch { /* An unavailable account probe leaves readiness unverified. */ }
    if (authState !== 'ready') return { authState, models: [], modelDetails: [] }

    let configuredModel: string | undefined
    let configuredReasoningEffort: string | undefined
    try {
      const cfgRes = await proc.request('config/read', {}, Math.min(deadline, Date.now() + 3000))
      const cfg = (cfgRes.config ?? {}) as { model?: unknown; model_reasoning_effort?: unknown }
      if (typeof cfg.model === 'string' && cfg.model.trim().length > 0) {
        configuredModel = cfg.model.trim()
      }
      if (typeof cfg.model_reasoning_effort === 'string' && cfg.model_reasoning_effort.trim().length > 0) {
        configuredReasoningEffort = cfg.model_reasoning_effort.trim()
      }
    } catch { /* config/read optional */ }

    const models: string[] = []
    const modelDetails: CodexModelMetadata[] = []
    const seenCursors = new Set<string>()
    let cursor: string | undefined
    while (Date.now() < deadline) {
      const listRes = await proc.request('model/list', cursor ? { cursor } : {}, deadline)
      const data = Array.isArray(listRes.data) ? listRes.data : []
      for (const entry of data) {
        if (entry && typeof entry === 'object') {
          const item = entry as {
            id?: unknown
            model?: unknown
            displayName?: unknown
            description?: unknown
            supportedReasoningEfforts?: unknown
            defaultReasoningEffort?: unknown
            inputModalities?: unknown
            isDefault?: unknown
          }
          const id = typeof item.id === 'string' ? item.id : (typeof item.model === 'string' ? item.model : '')
          if (id.length > 0 && !models.includes(id)) {
            models.push(id)
            modelDetails.push({
              id,
              displayName: typeof item.displayName === 'string' && item.displayName.length > 0 ? item.displayName : id,
              description: typeof item.description === 'string' && item.description.length > 0 ? item.description : undefined,
              supportedReasoningEfforts: parseEffortSpecs(item.supportedReasoningEfforts),
              defaultReasoningEffort: typeof item.defaultReasoningEffort === 'string' && item.defaultReasoningEffort.length > 0
                ? item.defaultReasoningEffort
                : undefined,
              inputModalities: parseModalities(item.inputModalities),
              isDefault: item.isDefault === true ? true : undefined,
            })
          }
        }
      }
      const nextCursor = typeof listRes.nextCursor === 'string' ? listRes.nextCursor : ''
      if (!nextCursor || seenCursors.has(nextCursor)) break
      seenCursors.add(nextCursor)
      cursor = nextCursor
    }

    return {
      authState,
      accountType,
      planType,
      models,
      modelDetails,
      configuredModel,
      configuredReasoningEffort,
    }
  } finally {
    await proc.close()
  }
}

interface PendingToolCall {
  readonly requestId: number | string
  readonly callId: string
}

interface SuspendedCodexTurn {
  readonly proc: JsonRpcLineProcess
  readonly threadId: string
  readonly turnId: string
  readonly deadlineMs: number
  readonly pendingRequests: Map<string, PendingToolCall>
  readonly codexToDsh: ReadonlyMap<string, string>
  readonly deferred: JsonRpcMessage[]
  blockIndex: number
  lastActivityAt: number
  reportedTotal?: CodexTokenCounts
  detachSuspensionAbort?: (() => void) | undefined
}

interface CodexTokenCounts {
  input: number
  output: number
  cacheRead: number
  cacheWrite: number
  reasoning: number
}

interface CodexUsageSample {
  total?: CodexTokenCounts
  last?: CodexTokenCounts
  contextWindow?: number
}

function tokenCount(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : undefined
}

function parseCounts(value: unknown): CodexTokenCounts | undefined {
  if (!value || typeof value !== 'object') return undefined
  const counts = value as Record<string, unknown>
  const prompt = tokenCount(counts.inputTokens)
  const output = tokenCount(counts.outputTokens)
  if (prompt === undefined || output === undefined || !Number.isSafeInteger(prompt + output)) return undefined
  const cacheRead = tokenCount(counts.cachedInputTokens) ?? 0
  const cacheWrite = tokenCount(counts.cacheWriteInputTokens) ?? 0
  const reasoning = tokenCount(counts.reasoningOutputTokens) ?? 0
  if (cacheRead + cacheWrite > prompt || reasoning > output) return undefined
  return { input: prompt - cacheRead - cacheWrite, output, cacheRead, cacheWrite, reasoning }
}

function parseTokenUsage(payload: unknown): CodexUsageSample | undefined {
  if (!payload || typeof payload !== 'object') return undefined
  const stats = payload as Record<string, unknown>
  const total = parseCounts(stats.total)
  const last = parseCounts(stats.last)
  if (total === undefined && last === undefined) return undefined
  const contextWindow = tokenCount(stats.modelContextWindow)
  return {
    ...total === undefined ? {} : { total },
    ...last === undefined ? {} : { last },
    ...contextWindow ? { contextWindow } : {},
  }
}

function promptTokens(counts: CodexTokenCounts): number {
  return counts.input + counts.cacheRead + counts.cacheWrite
}

/** Account for the unseen suffix of this thread when its stream yields to Nexus. */
function usageSinceLastStep(turn: SuspendedCodexTurn, sample: CodexUsageSample | undefined): TokenUsage | undefined {
  if (sample === undefined) return undefined
  const counts = sample.total ?? sample.last
  if (counts === undefined) return undefined
  const previous = sample.total === undefined ? undefined : turn.reportedTotal
  const delta = {
    input: counts.input - (previous?.input ?? 0),
    output: counts.output - (previous?.output ?? 0),
    cacheRead: counts.cacheRead - (previous?.cacheRead ?? 0),
    cacheWrite: counts.cacheWrite - (previous?.cacheWrite ?? 0),
    reasoning: counts.reasoning - (previous?.reasoning ?? 0),
  }
  if (Object.values(delta).some(count => count < 0) || delta.reasoning > delta.output) return undefined
  if (previous !== undefined && promptTokens(delta) + delta.output === 0) return undefined
  if (sample.total !== undefined) turn.reportedTotal = sample.total
  const context = sample.last === undefined ? null : {
    inputTokens: promptTokens(sample.last),
    totalTokens: promptTokens(sample.last) + sample.last.output,
    ...sample.contextWindow === undefined ? {} : { contextWindow: sample.contextWindow },
  }
  return {
    inputTokens: delta.input,
    outputTokens: delta.output,
    totalTokens: promptTokens(delta) + delta.output,
    cacheReadTokens: delta.cacheRead,
    cacheWriteTokens: delta.cacheWrite,
    reasoningTokens: delta.reasoning,
    context,
  }
}

const VALID_CODEX_EFFORTS = new Set(['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'])

function mapEffort(effort: string | undefined): string | undefined {
  if (!effort) return undefined
  const trimmed = effort.trim().toLowerCase()
  return VALID_CODEX_EFFORTS.has(trimmed) ? trimmed : undefined
}

const CODEX_ABORTED = {
  type: 'finish',
  reason: { kind: 'aborted', failure: { code: 'ABORTED', message: 'Codex request aborted' } },
} as const satisfies StreamChunk

/**
 * Manages live `codex app-server` turns, including suspending on `item/tool/call`
 * so DSH can run tools (including Nexus MCP tools) and resuming the exact turn
 * when DSH calls `stream()` back with the trailing `ToolResultMessage`s.
 */
export class CodexLiveSessionManager {
  private readonly pendingByCallId = new Map<string, SuspendedCodexTurn>()
  private readonly processes = new Set<JsonRpcLineProcess>()
  private readonly disposal = new AbortController()
  private readonly reapTimer: ReturnType<typeof setInterval>

  constructor() {
    this.reapTimer = setInterval(() => this.reapExpired(), 60_000)
    this.reapTimer.unref()
  }

  private reapExpired(): void {
    const cutoff = Date.now() - 5 * 60_000
    for (const turn of this.pendingByCallId.values()) {
      if (turn.lastActivityAt < cutoff) void this.cleanupTurn(turn)
    }
  }

  private async closeProcess(proc: JsonRpcLineProcess): Promise<void> {
    await proc.close()
    this.processes.delete(proc)
  }

  private async cleanupTurn(turn: SuspendedCodexTurn): Promise<void> {
    turn.detachSuspensionAbort?.()
    for (const id of turn.pendingRequests.keys()) {
      this.pendingByCallId.delete(id)
    }
    turn.pendingRequests.clear()
    await this.closeProcess(turn.proc)
  }

  private watchSuspendedTurn(turn: SuspendedCodexTurn, signal: AbortSignal): void {
    const onAbort = (): void => { void this.cleanupTurn(turn) }
    turn.detachSuspensionAbort = () => { signal.removeEventListener('abort', onAbort) }
    if (signal.aborted) onAbort()
    else signal.addEventListener('abort', onAbort, { once: true })
  }

  /**
   * Disallow new turns and stop every active or suspended Codex child.
   * @returns completion after all owned children exit.
   */
  async disposeAll(): Promise<void> {
    clearInterval(this.reapTimer)
    this.disposal.abort()
    await Promise.all([...this.processes].map(proc => this.closeProcess(proc)))
  }

  async *streamTurn(
    binary: string,
    options: GenerateOptions,
    timeoutMs: number,
  ): AsyncGenerator<StreamChunk> {
    const signal = options.signal === undefined
      ? this.disposal.signal
      : AbortSignal.any([options.signal, this.disposal.signal])
    if (signal.aborted) {
      yield CODEX_ABORTED
      return
    }
    const trailingTools = extractTrailingToolResults(options.messages)
    let turn: SuspendedCodexTurn | undefined

    for (const item of trailingTools) {
      const found = this.pendingByCallId.get(item.callId)
      if (found) {
        turn = found
        break
      }
    }

    if (turn !== undefined) {
      turn.detachSuspensionAbort?.()
      turn.detachSuspensionAbort = undefined
      turn.lastActivityAt = Date.now()
      for (const item of trailingTools) {
        const req = turn.pendingRequests.get(item.callId)
        if (!req) continue
        turn.pendingRequests.delete(item.callId)
        this.pendingByCallId.delete(item.callId)
        turn.proc.send({
          id: req.requestId,
          result: {
            success: !item.isError,
            contentItems: [{ type: 'inputText', text: item.text || '(empty)' }],
          },
        })
      }
    } else {
      const deadlineMs = Date.now() + timeoutMs
      const cleanEnv = await sanitizeCliSubprocessEnv()
      if (signal.aborted) {
        yield CODEX_ABORTED
        return
      }
      const { systemPrompt, userPrompt } = extractSystemAndTranscript(options)
      const { dynamicTools, codexToDsh } = toCodexDynamicToolsWithMap(options.tools)
      const threadParams: Record<string, unknown> = {
        ephemeral: true,
        approvalPolicy: 'never',
        sandbox: 'read-only',
        baseInstructions: systemPrompt,
      }
      if (options.model) threadParams.model = options.model
      if (dynamicTools.length > 0) threadParams.dynamicTools = dynamicTools

      const proc = new JsonRpcLineProcess(binary, ['app-server', '--listen', 'stdio://'], cleanEnv)
      this.processes.add(proc)
      try {
        await proc.request('initialize', {
          clientInfo: { name: 'nexus-dsh', version: '1.0' },
          capabilities: { experimentalApi: true },
        }, deadlineMs, signal)
        proc.send({ method: 'initialized' })

        const threadRes = await proc.request('thread/start', threadParams, deadlineMs, signal)
        const threadObj = threadRes.thread as { id?: unknown } | undefined
        const threadId = typeof threadObj?.id === 'string' ? threadObj.id : ''
        if (!threadId) throw new Error('Codex did not return thread id')

        const turnParams: Record<string, unknown> = {
          threadId,
          input: [{ type: 'text', text: userPrompt }],
          summary: 'auto',
        }
        const effort = mapEffort(options.reasoningEffort ? String(options.reasoningEffort) : undefined)
        if (effort) turnParams.effort = effort

        const deferred: JsonRpcMessage[] = []
        const turnRes = await proc.request('turn/start', turnParams, deadlineMs, signal, deferred)
        const turnObj = turnRes.turn as { id?: unknown } | undefined
        const turnId = typeof turnObj?.id === 'string' ? turnObj.id : ''
        if (!turnId) throw new Error('Codex did not return turn id')

        turn = {
          proc,
          threadId,
          turnId,
          deadlineMs,
          pendingRequests: new Map(),
          codexToDsh,
          deferred,
          blockIndex: 0,
          lastActivityAt: Date.now(),
        }
      } catch (err) {
        await this.closeProcess(proc)
        if (signal.aborted) {
          yield CODEX_ABORTED
          return
        }
        yield {
          type: 'finish',
          reason: {
            kind: 'error',
            failure: { code: 'PROVIDER_ERROR', message: err instanceof Error ? err.message : String(err) },
          },
        }
        return
      }
    }

    let openKind: 'reasoning' | 'text' | null = null
    let openIndex = -1
    let openText = ''
    let emittedText = false
    let latestUsage: CodexUsageSample | undefined
    let suspended = false
    let reconnecting = false

    const closeOpenBlock = (): StreamChunk | null => {
      if (openKind === null) return null
      const block = openKind === 'reasoning'
        ? { type: 'reasoning' as const, text: openText }
        : { type: 'text' as const, text: openText }
      const chunk: StreamChunk = { type: 'block-end', index: openIndex, block }
      openKind = null
      openText = ''
      return chunk
    }

    try {
      while (true) {
        const msg = turn.deferred.length > 0
          ? (turn.deferred.shift() ?? null)
          : await turn.proc.nextMessage(turn.deadlineMs, signal)
        if (signal.aborted) {
          turn.proc.send({ id: 999_999, method: 'turn/interrupt', params: { threadId: turn.threadId, turnId: turn.turnId } })
          const closed = closeOpenBlock()
          if (closed) yield closed
          yield CODEX_ABORTED
          return
        }
        if (msg === null) {
          const closed = closeOpenBlock()
          if (closed) yield closed
          const tail = turn.proc.getStderrTail()
          const suffix = tail.length > 0 ? ` (${tail})` : ''
          const failure = Date.now() >= turn.deadlineMs ? 'timed out' : 'disconnected'
          yield {
            type: 'finish',
            reason: { kind: 'error', failure: { code: 'PROVIDER_ERROR', message: `Codex App Server ${failure}${suffix}` } },
          }
          return
        }

        const method = msg.method
        const params = msg.params ?? {}
        if (msg.id !== undefined && method !== undefined) {
          if (method === 'item/tool/call') {
            const closed = closeOpenBlock()
            if (closed) yield closed
            const callId = typeof params.callId === 'string' && params.callId.length > 0
              ? params.callId
              : `codex_call_${String(msg.id)}`
            const rawToolName = typeof params.tool === 'string' ? params.tool : 'unknown'
            const toolName = turn.codexToDsh.get(rawToolName) ?? rawToolName
            const argsStr = typeof params.arguments === 'string'
              ? params.arguments
              : JSON.stringify(params.arguments ?? {})
            const toolIdx = turn.blockIndex++
            const brandedId = brandString<ToolCallId>(callId)
            yield { type: 'block-start', index: toolIdx, blockType: 'tool-call' }
            yield { type: 'tool-call-delta', index: toolIdx, id: brandedId, name: toolName, argumentsDelta: argsStr }
            yield {
              type: 'block-end',
              index: toolIdx,
              block: { type: 'tool-call', id: brandedId, name: toolName, arguments: argsStr },
            }
            turn.pendingRequests.set(callId, { requestId: msg.id, callId })
            this.pendingByCallId.set(callId, turn)
            turn.lastActivityAt = Date.now()
            suspended = true
            this.watchSuspendedTurn(turn, signal)
            const usage = usageSinceLastStep(turn, latestUsage)
            if (usage !== undefined) yield { type: 'usage', usage }
            yield { type: 'finish', reason: { kind: 'tool-calls' } }
            return
          }
          turn.proc.denyServerRequest(msg)
          continue
        }

        if (method === 'error') {
          if (params.threadId !== turn.threadId || params.turnId !== turn.turnId) continue
          if (params.willRetry === true) {
            if (!reconnecting) {
              reconnecting = true
              options.onProviderReconnecting?.()
            }
          } else if (params.willRetry === false) {
            const closed = closeOpenBlock()
            if (closed) yield closed
            const error = params.error as { message?: unknown } | undefined
            const message = typeof error?.message === 'string'
              ? redactProviderLine(error.message).slice(0, 512).trim() : ''
            yield {
              type: 'finish',
              reason: { kind: 'error', failure: { code: 'PROVIDER_ERROR', message: message || 'Codex turn failed' } },
            }
            return
          }
          continue
        }

        if (method === 'item/reasoning/summaryTextDelta' || method === 'item/reasoning/textDelta') {
          const delta = typeof params.delta === 'string' ? params.delta : ''
          if (delta.length === 0) continue
          reconnecting = false
          if (openKind !== 'reasoning') {
            const closed = closeOpenBlock()
            if (closed) yield closed
            openKind = 'reasoning'
            openIndex = turn.blockIndex++
            openText = ''
            yield { type: 'block-start', index: openIndex, blockType: 'reasoning' }
          }
          openText += delta
          yield { type: 'reasoning-delta', index: openIndex, text: delta }
          continue
        }

        if (method === 'item/agentMessage/delta') {
          const delta = typeof params.delta === 'string' ? params.delta : ''
          if (delta.length === 0) continue
          reconnecting = false
          if (openKind !== 'text') {
            const closed = closeOpenBlock()
            if (closed) yield closed
            openKind = 'text'
            openIndex = turn.blockIndex++
            openText = ''
            yield { type: 'block-start', index: openIndex, blockType: 'text' }
          }
          emittedText = true
          openText += delta
          yield { type: 'text-delta', index: openIndex, text: delta }
          continue
        }

        if (method === 'thread/tokenUsage/updated') {
          if ((params.threadId === undefined || params.threadId === turn.threadId)
            && (params.turnId === undefined || params.turnId === turn.turnId)) {
            latestUsage = parseTokenUsage(params.tokenUsage) ?? latestUsage
          }
          continue
        }

        if (method === 'turn/completed') {
          const turnObj = (params.turn ?? {}) as { status?: unknown; error?: { message?: unknown }; items?: unknown[] }
          const status = typeof turnObj.status === 'string' ? turnObj.status : ''
          if (status === 'interrupted' || status === 'cancelled') {
            const closed = closeOpenBlock()
            if (closed) yield closed
            yield {
              type: 'finish',
              reason: { kind: 'aborted', failure: { code: 'ABORTED', message: 'Codex turn interrupted' } },
            }
            return
          }
          if (status !== 'completed' || turnObj.error) {
            const closed = closeOpenBlock()
            if (closed) yield closed
            const errMsg = typeof turnObj.error?.message === 'string' ? turnObj.error.message : 'Codex turn failed'
            yield {
              type: 'finish',
              reason: { kind: 'error', failure: { code: 'PROVIDER_ERROR', message: errMsg } },
            }
            return
          }
          if (!emittedText && Array.isArray(turnObj.items)) {
            for (const item of turnObj.items) {
              if (item && typeof item === 'object' && (item as { type?: unknown }).type === 'agentMessage') {
                const txt = (item as { text?: unknown }).text
                if (typeof txt === 'string' && txt.length > 0) {
                  const idx = turn.blockIndex++
                  yield { type: 'block-start', index: idx, blockType: 'text' }
                  yield { type: 'text-delta', index: idx, text: txt }
                  yield { type: 'block-end', index: idx, block: { type: 'text', text: txt } }
                }
              }
            }
          }
          const closed = closeOpenBlock()
          if (closed) yield closed
          const usage = usageSinceLastStep(turn, latestUsage)
          if (usage !== undefined) yield { type: 'usage', usage }
          yield { type: 'finish', reason: { kind: 'stop' } }
          return
        }
      }
    } finally {
      if (!suspended) {
        await this.cleanupTurn(turn)
      }
    }
  }
}
