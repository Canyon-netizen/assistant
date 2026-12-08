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

function sanitizeCodexToolName(rawName: string, usedNames: Set<string>): string {
  let candidate = rawName.startsWith('mcp__') ? `dsh_${rawName}` : rawName
  candidate = candidate.replace(/[^A-Za-z0-9_-]/g, '_')
  if (candidate.length === 0) candidate = 'dsh_tool'
  if (candidate.length > 64) candidate = candidate.slice(0, 64)
  if (!usedNames.has(candidate)) {
    usedNames.add(candidate)
    return candidate
  }
  for (let i = 2; i < 10_000; i++) {
    const suffix = `_${String(i)}`
    const next = `${candidate.slice(0, 64 - suffix.length)}${suffix}`
    if (!usedNames.has(next)) {
      usedNames.add(next)
      return next
    }
  }
  return candidate
}

/**
 * Map DSH `ToolSchema[]` to Codex App Server `dynamicTools` declarations,
 * aliasing `mcp__*` (reserved by Codex App Server) to `dsh_mcp__*` and
 * returning a reverse map so incoming `item/tool/call` invokes the exact DSH tool.
 */
export function toCodexDynamicToolsWithMap(tools: readonly ToolSchema[] | undefined): {
  readonly dynamicTools: CodexDynamicToolSpec[]
  readonly codexToDsh: ReadonlyMap<string, string>
} {
  const codexToDsh = new Map<string, string>()
  if (!tools || tools.length === 0) return { dynamicTools: [], codexToDsh }
  const usedNames = new Set<string>()
  const dynamicTools = tools.map((tool) => {
    const codexName = sanitizeCodexToolName(tool.name, usedNames)
    codexToDsh.set(codexName, tool.name)
    const params = tool.parameters
    const normalized: Record<string, unknown> = params && typeof params === 'object'
      ? { type: 'object', ...params }
      : { type: 'object', properties: {} }
    return {
      name: codexName,
      description: tool.description || tool.name,
      inputSchema: normalized,
    }
  })
  return { dynamicTools, codexToDsh }
}

/**
 * Map DSH `ToolSchema[]` to Codex App Server `dynamicTools` declarations.
 */
export function toCodexDynamicTools(tools: readonly ToolSchema[] | undefined): CodexDynamicToolSpec[] {
  return toCodexDynamicToolsWithMap(tools).dynamicTools
}
