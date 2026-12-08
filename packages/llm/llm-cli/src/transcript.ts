import {
  type ContentBlock,
  type GenerateOptions,
  type RequestMessage,
  type ToolSchema,
} from '@deepseek-ai/dsh-llm'
import { extractTextContent } from '@deepseek-ai/dsh-llm/message'

export interface TrailingToolResult {
  readonly callId: string
  readonly text: string
  readonly isError: boolean
}

export interface CodexDynamicToolSpec {
  readonly name: string
  readonly description: string
  readonly inputSchema: Record<string, unknown>
}

function renderContentBlocks(blocks: readonly ContentBlock[]): string {
  const parts: string[] = []
  for (const block of blocks) {
    switch (block.type) {
      case 'text':
        if (block.text.length > 0) parts.push(block.text)
        break
      case 'tool-call':
        parts.push(`[ToolCall ${block.name}(${block.arguments})]`)
        break
      case 'file':
        parts.push(`[File ${block.attachment.name}]`)
        break
      case 'image':
        parts.push('[Image]')
        break
      default:
        break
    }
  }
  return parts.join('\n')
}

/**
 * Extract system prompt + clean user prompt (for single-turn) or serialized
 * multi-turn transcript for CLI backends.
 */
export function extractSystemAndTranscript(options: GenerateOptions): {
  readonly systemPrompt: string
  readonly userPrompt: string
} {
  const systemParts: string[] = []
  if (typeof options.system === 'string' && options.system.trim().length > 0) {
    systemParts.push(options.system.trim())
  }
  const conversationTurns: Array<{ role: string; text: string }> = []
  for (const msg of options.messages) {
    if (msg.role === 'system' || msg.role === 'developer') {
      const text = extractTextContent(msg.content, { separator: '\n', trim: true })
      if (text.length > 0) systemParts.push(text)
      continue
    }
    if (msg.role === 'user') {
      const text = renderContentBlocks(msg.content)
      if (text.length > 0) conversationTurns.push({ role: 'User', text })
      continue
    }
    if (msg.role === 'assistant') {
      const text = renderContentBlocks(msg.content)
      if (text.length > 0) conversationTurns.push({ role: 'Assistant', text })
      continue
    }
    if (msg.role === 'tool') {
      const text = extractTextContent(msg.content, { separator: '\n' })
      conversationTurns.push({
        role: msg.isError ? `ToolError(${String(msg.toolCallId)})` : `ToolResult(${String(msg.toolCallId)})`,
        text: text || '(empty)',
      })
    }
  }

  const systemPrompt = systemParts.join('\n\n')
  if (conversationTurns.length === 1 && conversationTurns[0]?.role === 'User') {
    return { systemPrompt, userPrompt: conversationTurns[0].text }
  }
  if (conversationTurns.length === 0) {
    return { systemPrompt, userPrompt: '' }
  }
  const serialized = conversationTurns
    .map(turn => `[${turn.role}]\n${turn.text}`)
    .join('\n\n')
  return {
    systemPrompt,
    userPrompt: `${serialized}\n\nContinue as Assistant, responding directly to the latest User/Tool context.`,
  }
}

/**
 * Collect contiguous trailing `role === 'tool'` messages at the tail of the
 * request so a suspended Codex `item/tool/call` session can be resumed.
 */
export function extractTrailingToolResults(messages: readonly RequestMessage[]): TrailingToolResult[] {
  const trailing: TrailingToolResult[] = []
  for (let i = messages.length - 1; i >= 0; i--) {
    const msg = messages[i]
    if (msg === undefined || msg.role !== 'tool') break
    trailing.unshift({
      callId: String(msg.toolCallId),
      text: extractTextContent(msg.content, { separator: '\n' }),
      isError: msg.isError === true,
    })
  }
  return trailing
}

/**
 * Map DSH `ToolSchema[]` to Codex App Server `dynamicTools` declarations.
 */
export function toCodexDynamicTools(tools: readonly ToolSchema[] | undefined): CodexDynamicToolSpec[] {
  if (!tools || tools.length === 0) return []
  return tools.map((tool) => {
    const params = tool.parameters
    const normalized: Record<string, unknown> = params && typeof params === 'object'
      ? { type: 'object', ...params }
      : { type: 'object', properties: {} }
    return {
      name: tool.name,
      description: tool.description || tool.name,
      inputSchema: normalized,
    }
  })
}
