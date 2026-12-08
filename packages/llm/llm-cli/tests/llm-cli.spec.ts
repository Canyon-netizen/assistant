import { chmodSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { brandString } from '@deepseek-ai/dsh-brand'
import {
  createToolResultMessage,
  createUserMessage,
  type StreamChunk,
  type ToolCallId,
} from '@deepseek-ai/dsh-llm'
import { afterEach, describe, expect, it } from 'vitest'
import {
  CodexLiveSessionManager,
  extractSystemAndTranscript,
  extractTrailingToolResults,
  readCodexAccountAndModels,
  streamMinimaxAcpTurn,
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
})

describe('codex app-server adapter', () => {
  it('reads account plan and model list, and supports two-step suspend-resume tool calls', async () => {
    const fakeCodex = makeFakeExecutable(`
      import readline from 'node:readline'
      const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
      const send = (obj) => process.stdout.write(JSON.stringify({ jsonrpc: '2.0', ...obj }) + '\\n')
      rl.on('line', (line) => {
        if (!line.trim()) return
        const msg = JSON.parse(line)
        if (msg.method === 'initialize') {
          send({ id: msg.id, result: { serverInfo: { name: 'fake-codex' } } })
        } else if (msg.method === 'account/read') {
          send({ id: msg.id, result: { account: { type: 'chatgpt', planType: 'pro', email: 'hidden@example.com' } } })
        } else if (msg.method === 'model/list') {
          send({ id: msg.id, result: { data: [{ id: 'gpt-6.2-sol' }, { id: 'gpt-6.2-astra' }] } })
        } else if (msg.method === 'thread/start') {
          send({ id: msg.id, result: { thread: { id: 'thr-1' } } })
        } else if (msg.method === 'turn/start') {
          send({ id: msg.id, result: { turn: { id: 'turn-1' } } })
          send({ method: 'item/reasoning/summaryTextDelta', params: { delta: 'Thinking...' } })
          send({ id: 77, method: 'item/tool/call', params: { callId: 'call-ping', tool: 'probe_ping', arguments: { tag: 'ok' } } })
        } else if (msg.id === 77 && msg.result) {
          const textItem = msg.result.contentItems?.[0]?.text ?? ''
          send({ method: 'item/agentMessage/delta', params: { delta: 'Tool answered: ' + textItem } })
          send({ method: 'thread/tokenUsage/updated', params: { tokenUsage: { total: { inputTokens: 120, cachedInputTokens: 20, outputTokens: 15, reasoningOutputTokens: 5, totalTokens: 135 } } } })
          send({ method: 'turn/completed', params: { turn: { id: 'turn-1', status: 'completed' } } })
        }
      })
    `)

    const probe = await readCodexAccountAndModels(fakeCodex, 5000)
    expect(probe.accountType).toBe('chatgpt')
    expect(probe.planType).toBe('pro')
    expect(probe.models).toEqual(['gpt-6.2-sol', 'gpt-6.2-astra'])
    expect(JSON.stringify(probe)).not.toContain('hidden@example.com')

    const sessions = new CodexLiveSessionManager()
    const userMsg = createUserMessage({ content: [{ type: 'text', text: 'Run probe' }], source: { kind: 'user' } })

    const step1Chunks: StreamChunk[] = []
    for await (const chunk of sessions.streamTurn(fakeCodex, {
      provider: 'codex-cli',
      model: 'gpt-6.2-sol',
      messages: [userMsg],
      tools: [{ name: 'probe_ping', description: 'ping', parameters: { type: 'object', properties: { tag: { type: 'string' } } } }],
    }, 5000)) {
      step1Chunks.push(chunk)
    }

    const toolCallEnd = step1Chunks.find(c => c.type === 'block-end' && c.block.type === 'tool-call')
    expect(toolCallEnd).toBeDefined()
    expect(step1Chunks.at(-1)).toEqual({ type: 'finish', reason: { kind: 'tool-calls' } })

    const toolResult = createToolResultMessage({
      callId: brandString<ToolCallId>('call-ping'),
      content: [{ type: 'text', text: 'pong-42' }],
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

    const textChunk = step2Chunks.find(c => c.type === 'text-delta')
    expect(textChunk).toMatchObject({ type: 'text-delta', text: 'Tool answered: pong-42' })
    expect(step2Chunks.find(c => c.type === 'usage')).toMatchObject({
      type: 'usage',
      usage: { inputTokens: 100, cacheReadTokens: 20, outputTokens: 15, reasoningTokens: 5, totalTokens: 135 },
    })
    expect(step2Chunks.at(-1)).toEqual({ type: 'finish', reason: { kind: 'stop' } })
    sessions.disposeAll()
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
