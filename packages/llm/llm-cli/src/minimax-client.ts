import { mkdtempSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import type { GenerateOptions, StreamChunk } from '@deepseek-ai/dsh-llm'
import { JsonRpcLineProcess } from './codex-client.ts'
import { extractSystemAndTranscript } from './transcript.ts'

function resolveMinimaxModelOption(
  configOptions: unknown,
  requestedModel: string,
): string | undefined {
  if (!Array.isArray(configOptions)) return undefined
  const modelEntry = configOptions.find(
    (entry): entry is { id?: unknown; options?: Array<{ value?: unknown }> } =>
      Boolean(entry && typeof entry === 'object' && (entry as { id?: unknown }).id === 'model'),
  )
  if (!modelEntry?.options) return undefined
  const normalized = requestedModel.toLowerCase().replace(/^minimax\//, '')
  for (const opt of modelEntry.options) {
    if (typeof opt.value !== 'string') continue
    const lower = opt.value.toLowerCase()
    if (lower.includes(normalized)) return opt.value
  }
  return undefined
}

/**
 * Stream a single turn over `mcode acp` (`MiniMax Code CLI`).
 * Strictly invoked ONLY on-demand when the user explicitly chats with `minimax-cli`.
 */
export async function* streamMinimaxAcpTurn(
  binary: string,
  options: GenerateOptions,
  timeoutMs: number,
): AsyncGenerator<StreamChunk> {
  const { systemPrompt, userPrompt } = extractSystemAndTranscript(options)
  const proc = new JsonRpcLineProcess(binary, ['acp'])
  const promptFile = path.join(proc.tempDir, 'system_prompt.txt')
  writeFileSync(promptFile, systemPrompt || 'You are a helpful research assistant.', 'utf8')
  proc.close()

  // Re-spawn cleanly with --system-prompt-file using the new process
  const acp = new JsonRpcLineProcess(binary, ['acp', '--system-prompt-file', promptFileWithTemp(systemPrompt)])
  const deadlineMs = Date.now() + timeoutMs

  let openKind: 'reasoning' | 'text' | null = null
  let openIndex = -1
  let openText = ''
  let nextBlockIndex = 0
  let sessionId = ''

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
    const initRes = await acp.request('initialize', {
      protocolVersion: 1,
      clientCapabilities: {},
      clientInfo: { name: 'nexus-dsh', version: '1.0' },
    }, deadlineMs, options.signal)
    if (initRes.protocolVersion !== 1) {
      throw new Error('MiniMax ACP protocolVersion 1 required')
    }
    const sessRes = await acp.request('session/new', {
      cwd: acp.tempDir,
      mcpServers: [],
    }, deadlineMs, options.signal)
    sessionId = typeof sessRes.sessionId === 'string' ? sessRes.sessionId : ''
    if (!sessionId) throw new Error('MiniMax ACP did not return sessionId')

    await acp.request('session/set_config_option', {
      sessionId,
      configId: 'permissionMode',
      value: 'default',
    }, deadlineMs, options.signal).catch(() => ({}))

    if (options.model) {
      const optValue = resolveMinimaxModelOption(sessRes.configOptions, options.model)
      if (optValue) {
        await acp.request('session/set_config_option', {
          sessionId,
          configId: 'model',
          value: optValue,
        }, deadlineMs, options.signal).catch(() => ({}))
      }
    }

    const promptId = 9001
    acp.send({
      id: promptId,
      method: 'session/prompt',
      params: { sessionId, prompt: [{ type: 'text', text: userPrompt }] },
    })

    while (!options.signal?.aborted) {
      const msg = await acp.nextMessage(deadlineMs, options.signal)
      if (msg === null) {
        if (options.signal?.aborted && sessionId) {
          acp.send({ method: 'session/cancel', params: { sessionId } })
          const closed = closeOpenBlock()
          if (closed) yield closed
          yield {
            type: 'finish',
            reason: { kind: 'aborted', failure: { code: 'ABORTED', message: 'MiniMax ACP aborted' } },
          }
          return
        }
        throw new Error('MiniMax ACP disconnected or timed out')
      }

      if (msg.method === 'session/request_permission' && msg.id !== undefined) {
        acp.send({ id: msg.id, result: { outcome: { outcome: 'cancelled' } } })
        continue
      }

      if (msg.id === promptId && msg.method === undefined) {
        if (msg.error) {
          throw new Error(msg.error.message || 'MiniMax ACP prompt failed')
        }
        const closed = closeOpenBlock()
        if (closed) yield closed
        yield { type: 'finish', reason: { kind: 'stop' } }
        return
      }

      if (msg.method === 'session/update') {
        const params = (msg.params ?? {}) as { sessionId?: unknown; update?: Record<string, unknown> }
        if (params.sessionId !== sessionId || !params.update) continue
        const kind = params.update.sessionUpdate
        const content = (params.update.content ?? {}) as { text?: unknown }
        const text = typeof content.text === 'string' ? content.text : ''
        if (text.length === 0) continue
        if (kind === 'agent_thought_chunk') {
          if (openKind !== 'reasoning') {
            const closed = closeOpenBlock()
            if (closed) yield closed
            openKind = 'reasoning'
            openIndex = nextBlockIndex++
            openText = ''
            yield { type: 'block-start', index: openIndex, blockType: 'reasoning' }
          }
          openText += text
          yield { type: 'reasoning-delta', index: openIndex, text }
        } else if (kind === 'agent_message_chunk') {
          if (openKind !== 'text') {
            const closed = closeOpenBlock()
            if (closed) yield closed
            openKind = 'text'
            openIndex = nextBlockIndex++
            openText = ''
            yield { type: 'block-start', index: openIndex, blockType: 'text' }
          }
          openText += text
          yield { type: 'text-delta', index: openIndex, text }
        }
      }
    }
  } catch (err) {
    const closed = closeOpenBlock()
    if (closed) yield closed
    yield {
      type: 'finish',
      reason: {
        kind: 'error',
        failure: { code: 'PROVIDER_ERROR', message: err instanceof Error ? err.message : String(err) },
      },
    }
  } finally {
    acp.close()
  }
}

function promptFileWithTemp(systemPrompt: string): string {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'nexus-mcode-prompt-'))
  const file = path.join(dir, 'system.txt')
  writeFileSync(file, systemPrompt || 'You are a helpful research assistant.', 'utf8')
  return file
}
