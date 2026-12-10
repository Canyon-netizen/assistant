import { chmodSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { createServer, type AddressInfo } from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { Context } from '@deepseek-ai/cordis'
import { brandString } from '@deepseek-ai/dsh-brand'
import LlmRuntime, {
  createToolResultMessage,
  createUserMessage,
  type ReasoningEffortId,
  type StreamChunk,
  type ToolCallId,
} from '@deepseek-ai/dsh-llm'
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import {
  apply, Config, inject, CodexLiveSessionManager,
  extractSystemAndTranscript,
  extractTrailingToolResults,
  readCodexAccountAndModels,
  sanitizeCliSubprocessEnv,
  streamMinimaxAcpTurn,
  toCodexDynamicToolsWithMap,
} from '../src/index.ts'

const tempDirs: string[] = []

function makeFakeExecutable(scriptBody: string): string {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'nexus-llm-cli-test-'))
  tempDirs.push(dir)
  const file = path.join(dir, 'fake-cli.mjs')
  writeFileSync(file, `#!/usr/bin/env node\n${scriptBody}`, 'utf8')
  chmodSync(file, 0o755)
  return file
}

function makeWaitingCodex(wait: 'initialize' | 'text' | 'tool' | 'reconnect'): string {
  return makeFakeExecutable(`
    import { writeFileSync } from 'node:fs'
    import readline from 'node:readline'
    const lines = readline.createInterface({ input: process.stdin })
    const send = value => process.stdout.write(JSON.stringify(value) + '\\n')
    const wait = ${JSON.stringify(wait)}
    for await (const line of lines) {
      const { id, method } = JSON.parse(line)
      if (method === 'initialize') {
        writeFileSync(new URL('./child.pid', import.meta.url), String(process.pid))
        if (wait !== 'initialize') send({ id, result: {} })
      } else if (method === 'thread/start') {
        send({ id, result: { thread: { id: 'live-thread' } } })
      } else if (method === 'turn/start') {
        send({ id, result: { turn: { id: 'live-turn' } } })
        if (wait === 'tool') {
          send({ id: 'tool-rpc', method: 'item/tool/call', params: { callId: 'pending', tool: 'example' } })
        } else if (wait === 'reconnect') {
          send({
            method: 'error',
            params: {
              threadId: 'live-thread',
              turnId: 'live-turn',
              willRetry: true,
              error: { message: 'Temporary connection drop' },
            },
          })
        } else {
          send({ method: 'item/agentMessage/delta', params: { delta: 'In progress' } })
        }
      }
    }
  `)
}

async function waitingCodexPid(binary: string): Promise<number> {
  return vi.waitFor(() => {
    const pid = Number(readFileSync(path.join(path.dirname(binary), 'child.pid'), 'utf8'))
    expect(pid).toBeGreaterThan(0)
    return pid
  }, { timeout: 2_000 })
}

async function expectChildExit(pid: number): Promise<void> {
  await vi.waitFor(() => {
    expect(() => process.kill(pid, 0)).toThrow(expect.objectContaining({ code: 'ESRCH' }))
  }, { timeout: 2_000 })
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const d = tempDirs.pop()
    if (d) rmSync(d, { recursive: true, force: true })
  }
})

describe('llm-cli transcript helpers', () => {
  it('extracts system prompt and direct single-turn user prompt', () => {
    const msg = createUserMessage({ content: [{ type: 'text', text: 'Summarize AWE-bench' }], source: { kind: 'user' } })
    const res = extractSystemAndTranscript({
      provider: 'codex-cli',
      model: 'gpt-6.2-sol',
      system: 'Be concise.',
      messages: [msg],
    })
    expect(res.systemPrompt).toBe('Be concise.')
    expect(res.userPrompt).toBe('Summarize AWE-bench')
  })

  it('collects trailing tool results in order', () => {
    const user = createUserMessage({ content: [{ type: 'text', text: 'Search' }], source: { kind: 'user' } })
    const t1 = createToolResultMessage({
      callId: brandString<ToolCallId>('call-1'),
      content: [{ type: 'text', text: 'paper-1' }],
      isError: false,
    })
    const t2 = createToolResultMessage({
      callId: brandString<ToolCallId>('call-2'),
      content: [{ type: 'text', text: 'err' }],
      isError: true,
    })
    expect(extractTrailingToolResults([user, t1, t2])).toEqual([
      { callId: 'call-1', text: 'paper-1', isError: false },
      { callId: 'call-2', text: 'err', isError: true },
    ])
  })

  it('aliases reserved mcp__ tool names and preserves lossless reverse lookup', () => {
    const { dynamicTools, codexToDsh } = toCodexDynamicToolsWithMap([
      { name: 'bash', description: 'shell', parameters: { type: 'object', properties: {} } },
      { name: 'mcp__nexus_research__directions_get', description: 'dirs', parameters: { type: 'object', properties: {} } },
    ])
    expect(dynamicTools.map(t => t.name)).toEqual([
      'bash',
      'dsh_mcp__nexus_research__directions_get',
    ])
    expect(codexToDsh.get('dsh_mcp__nexus_research__directions_get')).toBe('mcp__nexus_research__directions_get')
  })
})

async function runCodexNotificationFixture(
  afterStart: string,
  onProviderReconnecting: () => void,
  timeoutMs = 5000,
): Promise<StreamChunk[]> {
  const binary = makeFakeExecutable(`
    import readline from 'node:readline'
    const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
    const send = (payload) => process.stdout.write(JSON.stringify({ jsonrpc: '2.0', ...payload }) + '\\n')
    const notify = (willRetry, scope = {}) => send({
      method: 'error',
      params: {
        threadId: 'thread', turnId: 'turn', willRetry,
        error: { message: 'Connection failed with Bearer fixture-token' },
        ...scope,
      },
    })
    rl.on('line', (line) => {
      const msg = JSON.parse(line)
      if (msg.method === 'initialize') send({ id: msg.id, result: {} })
      if (msg.method === 'thread/start') send({ id: msg.id, result: { thread: { id: 'thread' } } })
      if (msg.method === 'turn/start') {
        notify(false, { threadId: 'unrelated' })
        send({ id: msg.id, result: { turn: { id: 'turn' } } })
        ${afterStart}
      }
    })
  `)
  const sessions = new CodexLiveSessionManager()
  const user = createUserMessage({ content: [{ type: 'text', text: 'check' }], source: { kind: 'user' } })
  const chunks: StreamChunk[] = []
  try {
    for await (const chunk of sessions.streamTurn(binary, {
      provider: 'codex-cli', model: 'gpt-6.2-sol', messages: [user], onProviderReconnecting,
    }, timeoutMs)) {
      chunks.push(chunk)
    }
    return chunks
  } finally {
    await sessions.disposeAll()
  }
}

describe('codex app-server adapter', () => {
  it('reports one reconnect per outage and resumes the same Codex turn', async () => {
    let reconnects = 0
    const chunks = await runCodexNotificationFixture(`
      notify(true, { turnId: 'unrelated' })
      notify(true)
      notify(true)
      send({ method: 'item/agentMessage/delta', params: { delta: 'Back' } })
      notify(true)
      send({ method: 'item/agentMessage/delta', params: { delta: ' online' } })
      send({ method: 'turn/completed', params: { turn: { status: 'completed' } } })
    `, () => { reconnects++ })
    expect(reconnects).toBe(2)
    expect(chunks.at(-2)).toMatchObject({ type: 'block-end', block: { text: 'Back online' } })
    expect(chunks.at(-1)).toEqual({ type: 'finish', reason: { kind: 'stop' } })
  })

  it('reports a terminal Codex error without waiting for turn/completed', async () => {
    const chunks = await runCodexNotificationFixture('notify(false)', () => {
      throw new Error('a terminal provider error cannot reconnect')
    })
    expect(chunks).toEqual([{
      type: 'finish',
      reason: {
        kind: 'error',
        failure: { code: 'PROVIDER_ERROR', message: 'Connection failed with Bearer [REDACTED]' },
      },
    }])
  })

  it.each([
    ['process.exit(0)', 'disconnected'],
    ['notify(true)', 'timed out'],
  ])('distinguishes the Codex turn ending with %s', async (script, message) => {
    const chunks = await runCodexNotificationFixture(script, () => {}, 1600)
    expect(chunks.at(-1)).toMatchObject({
      type: 'finish',
      reason: { kind: 'error', failure: { code: 'PROVIDER_ERROR', message: `Codex App Server ${message}` } },
    })
  })

  it('reports an abort during initialization as cancellation', async () => {
    const cli = makeWaitingCodex('initialize')
    const sessions = new CodexLiveSessionManager()
    const controller = new AbortController()
    const stream = sessions.streamTurn(cli, {
      provider: 'codex-cli', model: 'gpt-6.2-sol', messages: [], signal: controller.signal,
    }, 12_000)
    const first = stream.next()
    try {
      const pid = await waitingCodexPid(cli)
      controller.abort()
      await expect(first).resolves.toMatchObject({ value: { type: 'finish', reason: { kind: 'aborted' } } })
      await expectChildExit(pid)
    } finally {
      controller.abort()
      await first
      await stream.return(undefined)
      await sessions.disposeAll()
    }
  })

  it('finishes as aborted when a consumer cancels between streamed chunks', async () => {
    const cli = makeWaitingCodex('text')
    const sessions = new CodexLiveSessionManager()
    const controller = new AbortController()
    const stream = sessions.streamTurn(cli, {
      provider: 'codex-cli', model: 'gpt-6.2-sol', messages: [], signal: controller.signal,
    }, 12_000)
    try {
      await expect(stream.next()).resolves.toMatchObject({ value: { type: 'block-start' } })
      await expect(stream.next()).resolves.toMatchObject({ value: { type: 'text-delta' } })
      controller.abort()
      await expect(stream.next()).resolves.toMatchObject({ value: { type: 'block-end' } })
      await expect(stream.next()).resolves.toMatchObject({ value: { type: 'finish', reason: { kind: 'aborted' } } })
      await expect(stream.next()).resolves.toMatchObject({ done: true })
      await expectChildExit(await waitingCodexPid(cli))
    } finally {
      controller.abort()
      await stream.return(undefined)
      await sessions.disposeAll()
    }
  })

  it('closes a suspended tool turn when the caller cancels without resuming it', async () => {
    const cli = makeWaitingCodex('tool')
    const sessions = new CodexLiveSessionManager()
    const controller = new AbortController()
    const stream = sessions.streamTurn(cli, {
      provider: 'codex-cli', model: 'gpt-6.2-sol', messages: [], signal: controller.signal,
    }, 12_000)
    try {
      const chunks: StreamChunk[] = []
      for await (const chunk of stream) chunks.push(chunk)
      expect(chunks.at(-1)).toMatchObject({ type: 'finish', reason: { kind: 'tool-calls' } })
      controller.abort()
      await expectChildExit(await waitingCodexPid(cli))
    } finally {
      controller.abort()
      await stream.return(undefined)
      await sessions.disposeAll()
    }
  })

  it('awaits active Codex processes on disposal even when their consumers are paused', async () => {
    const cli = makeWaitingCodex('text')
    const sessions = new CodexLiveSessionManager()
    const stream = sessions.streamTurn(cli, { provider: 'codex-cli', model: 'gpt-6.2-sol', messages: [] }, 12_000)
    try {
      await expect(stream.next()).resolves.toMatchObject({ value: { type: 'block-start' } })
      const pid = await waitingCodexPid(cli)
      await sessions.disposeAll()
      expect(() => process.kill(pid, 0)).toThrow(expect.objectContaining({ code: 'ESRCH' }))
    } finally {
      await stream.return(undefined)
      await sessions.disposeAll()
    }
  })

  it('cancels and reaps a Codex process while it is reconnecting', async () => {
    const cli = makeWaitingCodex('reconnect')
    const sessions = new CodexLiveSessionManager()
    const controller = new AbortController()
    let reconnects = 0
    const chunks: StreamChunk[] = []
    try {
      for await (const chunk of sessions.streamTurn(cli, {
        provider: 'codex-cli',
        model: 'gpt-6.2-sol',
        messages: [],
        signal: controller.signal,
        onProviderReconnecting: () => {
          reconnects += 1
          controller.abort()
        },
      }, 12_000)) {
        chunks.push(chunk)
      }
      expect(reconnects).toBe(1)
      expect(chunks).toEqual([{
        type: 'finish',
        reason: { kind: 'aborted', failure: { code: 'ABORTED', message: 'Codex request aborted' } },
      }])
      await expectChildExit(await waitingCodexPid(cli))
    } finally {
      controller.abort()
      await sessions.disposeAll()
    }
  })

  it('disposes a reconnecting Codex process without false terminal failure', async () => {
    const cli = makeWaitingCodex('reconnect')
    const sessions = new CodexLiveSessionManager()
    let reconnecting!: () => void
    const sawReconnect = new Promise<void>((resolve) => { reconnecting = resolve })
    const stream = sessions.streamTurn(cli, {
      provider: 'codex-cli',
      model: 'gpt-6.2-sol',
      messages: [],
      onProviderReconnecting: reconnecting,
    }, 12_000)
    const next = stream.next()
    try {
      await sawReconnect
      const pid = await waitingCodexPid(cli)
      await sessions.disposeAll()
      expect(() => process.kill(pid, 0)).toThrow(expect.objectContaining({ code: 'ESRCH' }))
      await expect(next).resolves.toMatchObject({
        value: { type: 'finish', reason: { kind: 'aborted' } },
      })
    } finally {
      await next
      await stream.return(undefined)
      await sessions.disposeAll()
    }
  })

  it('waits for Codex workspace routing beyond the previous eight-second deadline', { timeout: 35_000 }, async () => {
    const fakeCodex = makeFakeExecutable(`
      import readline from 'node:readline'
      const send = (id, result) => process.stdout.write(JSON.stringify({ id, result }) + '\\n')
      const lines = readline.createInterface({ input: process.stdin })
      lines.on('line', (line) => {
        const { id, method } = JSON.parse(line)
        if (method === 'initialize') send(id, {})
        if (method === 'account/read') {
          setTimeout(() => send(id, { account: { type: 'chatgpt' }, requiresOpenaiAuth: true }), 9000)
        }
        if (method === 'config/read') send(id, { config: { model: 'example-model' } })
        if (method === 'model/list') send(id, { data: [{ id: 'example-model' }] })
      })
    `)

    const probe = await readCodexAccountAndModels(fakeCodex)
    expect(probe.authState).toBe('ready')
    expect(probe.configuredModel).toBe('example-model')
    expect(probe.models).toEqual(['example-model'])
  })

  it('skips model discovery when the account read fails', async () => {
    const fakeCodex = makeFakeExecutable(`
      import readline from 'node:readline'
      const lines = readline.createInterface({ input: process.stdin })
      for await (const line of lines) {
        const { id, method } = JSON.parse(line)
        if (id === undefined) continue
        const response = method === 'account/read'
          ? { error: { code: -32603, message: 'workspace routing discovery timed out' } }
          : { result: { data: [{ id: 'unauthorized-model' }] } }
        process.stdout.write(JSON.stringify({ id, ...response }) + '\\n')
      }
    `)

    const probe = await readCodexAccountAndModels(fakeCodex)
    expect(probe).toEqual({ authState: 'unverified', models: [], modelDetails: [] })
  })

  it('syncs reasoning efforts/config, passes effort verbatim, and reverse-maps mcp__ tool calls', async () => {
    const fakeCodex = makeFakeExecutable(`
      import readline from 'node:readline'
      const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
      const send = (obj) => process.stdout.write(JSON.stringify({ jsonrpc: '2.0', ...obj }) + '\\n')
      const usage = (inputTokens, cachedInputTokens, cacheWriteInputTokens, outputTokens, reasoningOutputTokens) =>
        ({ inputTokens, cachedInputTokens, cacheWriteInputTokens, outputTokens, reasoningOutputTokens, totalTokens: inputTokens + outputTokens })
      const reportUsage = (total, last, threadId = 'thr-1') => send({
        method: 'thread/tokenUsage/updated',
        params: { threadId, turnId: 'turn-1', tokenUsage: { total, last, modelContextWindow: 475000 } },
      })
      let seenEffort = null
      rl.on('line', (line) => {
        if (!line.trim()) return
        const msg = JSON.parse(line)
        if (msg.method === 'initialize') {
          send({ id: msg.id, result: { serverInfo: { name: 'fake-codex' } } })
        } else if (msg.method === 'account/read') {
          send({ id: msg.id, result: { account: { type: 'chatgpt', planType: 'pro', email: 'hidden@example.com' } } })
        } else if (msg.method === 'config/read') {
          send({ id: msg.id, result: { config: { model: 'gpt-6.2-sol', model_reasoning_effort: 'max' } } })
        } else if (msg.method === 'model/list') {
          send({
            id: msg.id,
            result: {
              data: [
                {
                  id: 'gpt-6.2-sol',
                  displayName: 'GPT-6.2-Sol',
                  defaultReasoningEffort: 'low',
                  supportedReasoningEfforts: [
                    { reasoningEffort: 'low', description: 'Fast' },
                    { reasoningEffort: 'medium', description: 'Balanced' },
                    { reasoningEffort: 'high', description: 'Deep' },
                    { reasoningEffort: 'xhigh', description: 'Extra high' },
                    { reasoningEffort: 'max', description: 'Maximum' },
                    { reasoningEffort: 'ultra', description: 'Ultra' },
                  ],
                  isDefault: true,
                },
              ],
            },
          })
        } else if (msg.method === 'thread/start') {
          const names = (msg.params?.dynamicTools ?? []).map(t => t.name)
          if (names.some(n => n.startsWith('mcp__'))) {
            send({ id: msg.id, error: { code: -32600, message: 'dynamic tool name is reserved' } })
            return
          }
          send({ id: msg.id, result: { thread: { id: 'thr-1' } } })
        } else if (msg.method === 'turn/start') {
          seenEffort = msg.params?.effort ?? null
          send({ id: msg.id, result: { turn: { id: 'turn-1' } } })
          send({ method: 'item/reasoning/summaryTextDelta', params: { delta: 'Thinking...' } })
          const first = usage(120, 20, 10, 15, 5)
          reportUsage(first, first)
          send({ id: 77, method: 'item/tool/call', params: { callId: 'call-dir', tool: 'dsh_mcp__nexus_research__directions_get', arguments: {} } })
        } else if (msg.id === 77 && msg.result) {
          const first = usage(120, 20, 10, 15, 5)
          reportUsage(first, first)
          send({ id: 78, method: 'item/tool/call', params: { callId: 'call-follow-up', tool: 'dsh_mcp__nexus_research__directions_get', arguments: {} } })
        } else if (msg.id === 78 && msg.result) {
          const textItem = msg.result.contentItems?.[0]?.text ?? ''
          send({ method: 'item/agentMessage/delta', params: { delta: 'Effort=' + seenEffort + ' Tool=' + textItem } })
          reportUsage(usage(250, 75, 30, 28, 11), usage(130, 55, 20, 13, 6))
          reportUsage(usage(420, 165, 35, 45, 20), usage(170, 90, 5, 17, 9))
          reportUsage(usage(800, 0, 0, 70, 0), usage(800, 0, 0, 70, 0), 'different-thread')
          send({ method: 'turn/completed', params: { turn: { id: 'turn-1', status: 'completed' } } })
        }
      })
    `)

    const probe = await readCodexAccountAndModels(fakeCodex, 5000)
    expect(probe.authState).toBe('ready')
    expect(probe.accountType).toBe('chatgpt')
    expect(probe.planType).toBe('pro')
    expect(probe.configuredModel).toBe('gpt-6.2-sol')
    expect(probe.configuredReasoningEffort).toBe('max')
    expect(probe.modelDetails[0]?.supportedReasoningEfforts.map(e => e.id)).toEqual([
      'low', 'medium', 'high', 'xhigh', 'max', 'ultra',
    ])
    expect(JSON.stringify(probe)).not.toContain('hidden@example.com')

    const sessions = new CodexLiveSessionManager()
    const userMsg = createUserMessage({ content: [{ type: 'text', text: 'Get directions' }], source: { kind: 'user' } })

    const step1Chunks: StreamChunk[] = []
    for await (const chunk of sessions.streamTurn(fakeCodex, {
      provider: 'codex-cli',
      model: 'gpt-6.2-sol',
      reasoningEffort: brandString<ReasoningEffortId>('max'),
      messages: [userMsg],
      tools: [{ name: 'mcp__nexus_research__directions_get', description: 'dirs', parameters: { type: 'object', properties: {} } }],
    }, 5000)) {
      step1Chunks.push(chunk)
    }

    const toolCallEnd = step1Chunks.find(c => c.type === 'block-end' && c.block.type === 'tool-call')
    expect(toolCallEnd).toMatchObject({
      type: 'block-end',
      block: { type: 'tool-call', name: 'mcp__nexus_research__directions_get' },
    })
    expect(step1Chunks.at(-1)).toEqual({ type: 'finish', reason: { kind: 'tool-calls' } })
    expect(step1Chunks.find(c => c.type === 'usage')).toEqual({
      type: 'usage',
      usage: {
        inputTokens: 90, outputTokens: 15, totalTokens: 135,
        cacheReadTokens: 20, cacheWriteTokens: 10, reasoningTokens: 5,
        context: { inputTokens: 120, totalTokens: 135, contextWindow: 475_000 },
      },
    })

    const toolResult = createToolResultMessage({
      callId: brandString<ToolCallId>('call-dir'),
      content: [{ type: 'text', text: 'dirs-ok' }],
      isError: false,
    })

    const step2Chunks: StreamChunk[] = []
    for await (const chunk of sessions.streamTurn(fakeCodex, {
      provider: 'codex-cli',
      model: 'gpt-6.2-sol',
      messages: [userMsg, toolResult],
    }, 5000)) {
      step2Chunks.push(chunk)
    }

    expect(step2Chunks.some(c => c.type === 'usage')).toBe(false)
    expect(step2Chunks.at(-1)).toEqual({ type: 'finish', reason: { kind: 'tool-calls' } })
    const followUpResult = createToolResultMessage({
      callId: brandString<ToolCallId>('call-follow-up'),
      content: [{ type: 'text', text: 'dirs-ok' }],
      isError: false,
    })
    const step3Chunks: StreamChunk[] = []
    for await (const chunk of sessions.streamTurn(fakeCodex, {
      provider: 'codex-cli',
      model: 'gpt-6.2-sol',
      messages: [userMsg, followUpResult],
    }, 5000)) {
      step3Chunks.push(chunk)
    }

    const textChunk = step3Chunks.find(c => c.type === 'text-delta')
    expect(textChunk).toMatchObject({ type: 'text-delta', text: 'Effort=max Tool=dirs-ok' })
    expect(step3Chunks.find(c => c.type === 'usage')).toEqual({
      type: 'usage',
      usage: {
        inputTokens: 130, outputTokens: 30, totalTokens: 330,
        cacheReadTokens: 145, cacheWriteTokens: 25, reasoningTokens: 15,
        context: { inputTokens: 170, totalTokens: 187, contextWindow: 475_000 },
      },
    })
    expect(step3Chunks.at(-1)).toEqual({ type: 'finish', reason: { kind: 'stop' } })
    await sessions.disposeAll()
  })
})

describe('minimax acp adapter', () => {
  it('streams reasoning and text deltas on-demand', async () => {
    const fakeMcode = makeFakeExecutable(`
      import readline from 'node:readline'
      const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
      const send = (obj) => process.stdout.write(JSON.stringify({ jsonrpc: '2.0', ...obj }) + '\\n')
      rl.on('line', (line) => {
        if (!line.trim()) return
        const msg = JSON.parse(line)
        if (msg.method === 'initialize') {
          send({ id: msg.id, result: { protocolVersion: 1 } })
        } else if (msg.method === 'session/new') {
          send({ id: msg.id, result: { sessionId: 'mm-1', configOptions: [] } })
        } else if (msg.method === 'session/set_config_option') {
          send({ id: msg.id, result: {} })
        } else if (msg.method === 'session/prompt') {
          send({ method: 'session/update', params: { sessionId: 'mm-1', update: { sessionUpdate: 'agent_thought_chunk', content: { text: 'Plan' } } } })
          send({ method: 'session/update', params: { sessionId: 'mm-1', update: { sessionUpdate: 'agent_message_chunk', content: { text: 'Hello MiniMax' } } } })
          send({ id: msg.id, result: { stopReason: 'end_turn' } })
        }
      })
    `)

    const chunks: StreamChunk[] = []
    const userMsg = createUserMessage({ content: [{ type: 'text', text: 'Hi' }], source: { kind: 'user' } })
    for await (const chunk of streamMinimaxAcpTurn(fakeMcode, {
      provider: 'minimax-cli',
      model: 'minimax/MiniMax-M3.1-Flash',
      messages: [userMsg],
    }, 5000)) {
      chunks.push(chunk)
    }
    expect(chunks.some(c => c.type === 'reasoning-delta' && c.text === 'Plan')).toBe(true)
    expect(chunks.some(c => c.type === 'text-delta' && c.text === 'Hello MiniMax')).toBe(true)
    expect(chunks.at(-1)).toEqual({ type: 'finish', reason: { kind: 'stop' } })
  })
})

async function reserveClosedLoopbackPort(): Promise<number> {
  const server = createServer()
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', () => resolve()))
  const port = (server.address() as AddressInfo).port
  await new Promise<void>(resolve => server.close(() => resolve()))
  return port
}

describe('sanitizeCliSubprocessEnv', () => {
  it('strips dead loopback proxies and nonexistent TLS cert files while keeping live ones', async () => {
    const closedPort = await reserveClosedLoopbackPort()
    const liveServer = createServer()
    await new Promise<void>(resolve => liveServer.listen(0, '127.0.0.1', () => resolve()))
    const livePort = (liveServer.address() as AddressInfo).port

    const certDir = mkdtempSync(path.join(os.tmpdir(), 'nexus-cert-test-'))
    tempDirs.push(certDir)
    const validCert = path.join(certDir, 'ca.pem')
    writeFileSync(validCert, 'dummy-pem', 'utf8')

    try {
      const sanitized = await sanitizeCliSubprocessEnv({
        PATH: process.env.PATH,
        HTTP_PROXY: `http://127.0.0.1:${closedPort}`,
        https_proxy: `http://127.0.0.1:${livePort}`,
        ALL_PROXY: 'http://proxy.corp.example:8080',
        SSL_CERT_FILE: path.join(certDir, 'missing.pem'),
        NODE_EXTRA_CA_CERTS: validCert,
        NO_PROXY: 'internal.example',
      })

      expect(sanitized.HTTP_PROXY).toBeUndefined()
      expect(sanitized.https_proxy).toBe(`http://127.0.0.1:${livePort}`)
      expect(sanitized.ALL_PROXY).toBe('http://proxy.corp.example:8080')
      expect(sanitized.SSL_CERT_FILE).toBeUndefined()
      expect(sanitized.NODE_EXTRA_CA_CERTS).toBe(validCert)
      expect(sanitized.NO_PROXY).toContain('127.0.0.1')
      expect(sanitized.NO_PROXY).toContain('localhost')
    } finally {
      await new Promise<void>(resolve => liveServer.close(() => resolve()))
    }
  })

  it('does not pass dead loopback proxy or missing SSL_CERT_FILE to codex subprocess', async () => {
    const closedPort = await reserveClosedLoopbackPort()
    const fakeCodex = makeFakeExecutable(`
      import readline from 'node:readline'
      const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
      const send = (obj) => process.stdout.write(JSON.stringify({ jsonrpc: '2.0', ...obj }) + '\\n')
      rl.on('line', (line) => {
        if (!line.trim()) return
        const msg = JSON.parse(line)
        if (msg.method === 'initialize') send({ id: msg.id, result: {} })
        else if (msg.method === 'thread/start') send({ id: msg.id, result: { thread: { id: 't-env' } } })
        else if (msg.method === 'turn/start') {
          send({ id: msg.id, result: { turn: { id: 'turn-env' } } })
          const seen = 'proxy=' + (process.env.HTTPS_PROXY ?? 'none') + ',cert=' + (process.env.SSL_CERT_FILE ?? 'none')
          send({ method: 'turn/completed', params: { turn: { status: 'completed', items: [{ type: 'agentMessage', text: seen }] } } })
        }
      })
    `)

    const prevProxy = process.env.HTTPS_PROXY
    const prevCert = process.env.SSL_CERT_FILE
    process.env.HTTPS_PROXY = `http://127.0.0.1:${closedPort}`
    process.env.SSL_CERT_FILE = '/tmp/nexus-nonexistent-proxy-cert.pem'

    const sessions = new CodexLiveSessionManager()
    try {
      const chunks: StreamChunk[] = []
      const userMsg = createUserMessage({ content: [{ type: 'text', text: 'env' }], source: { kind: 'user' } })
      for await (const chunk of sessions.streamTurn(fakeCodex, {
        provider: 'codex-cli',
        model: 'gpt-6.2-sol',
        messages: [userMsg],
      }, 5000)) {
        chunks.push(chunk)
      }
      const textChunk = chunks.find(c => c.type === 'text-delta')
      expect(textChunk).toMatchObject({ type: 'text-delta', text: 'proxy=none,cert=none' })
    } finally {
      await sessions.disposeAll()
      if (prevProxy === undefined) delete process.env.HTTPS_PROXY
      else process.env.HTTPS_PROXY = prevProxy
      if (prevCert === undefined) delete process.env.SSL_CERT_FILE
      else process.env.SSL_CERT_FILE = prevCert
    }
  })
})


it('keeps Codex unavailable until account/read authorizes the route, then refreshes after sign-in', async () => {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'nexus-codex-auth-test-'))
  tempDirs.push(dir)
  const accountFile = path.join(dir, 'account.json')
  const reply = (account: object | null): void => {
    writeFileSync(accountFile, JSON.stringify({ account, requiresOpenaiAuth: true }))
  }
  reply(null)
  const fakeCodex = makeFakeExecutable(`
    import { readFileSync } from 'node:fs'
    import readline from 'node:readline'
    const rl = readline.createInterface({ input: process.stdin })
    const providers = ${JSON.stringify(accountFile)}
    for await (const line of rl) {
      const msg = JSON.parse(line)
      if (msg.id === undefined) continue
      let result = {}
      if (msg.method === 'account/read') result = JSON.parse(readFileSync(providers, 'utf8'))
      if (msg.method === 'model/list') result = { data: [{ id: 'codex-model', isDefault: true }] }
      process.stdout.write(JSON.stringify({ id: msg.id, result }) + '\\n')
    }
  `)
  let now = Date.now()
  const clock = vi.spyOn(Date, 'now').mockImplementation(() => now)
  const ctx = new Context()
  onTestFinished(async () => {
    clock.mockRestore()
    await ctx.fiber.dispose()
  })
  await ctx.plugin(LlmRuntime)
  await ctx.plugin({ apply, Config, inject }, {
    codexBinary: fakeCodex, enableCodex: true, minimaxBinary: '', enableMinimax: false, timeoutMs: 5000,
  })
  const cli = ctx.nexusCliLlm!
  await cli.refreshCodex()
  expect(cli.getSnapshot()[0]).toMatchObject({ installed: true, ready: false, status: 'sign-in-required', modelsCount: 0 })
  expect(ctx.llm.preferredModel('codex-cli')).toBeUndefined()
  expect(await ctx.llm.listModels('codex-cli')).toEqual([])
  const chunks: StreamChunk[] = []
  for await (const chunk of ctx.llm.stream({ provider: 'codex-cli', model: 'codex-model', messages: [] })) chunks.push(chunk)
  expect(chunks).toEqual([{
    type: 'finish', reason: { kind: 'error', failure: { code: 'MISSING_CREDENTIAL', message: 'Sign in to Codex to use this model' } },
  }])

  reply({ type: 'apiKey' })
  now += 16_000
  expect(await ctx.llm.listModels('codex-cli')).toMatchObject([{ id: 'codex-model' }])
  expect(ctx.llm.preferredModel('codex-cli')).toBe('codex-model')
  expect(cli.getSnapshot()[0]).toMatchObject({ installed: true, ready: true, status: 'ready', accountSummary: 'apiKey' })

  reply(null)
  now += 5 * 60_000 + 1
  expect(await ctx.llm.listModels('codex-cli')).toEqual([])
  expect(cli.getSnapshot()[0]?.accountSummary).toBeUndefined()
})
