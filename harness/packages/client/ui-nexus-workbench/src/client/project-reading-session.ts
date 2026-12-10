import type { Context } from '@deepseek-ai/cordis'
import type {} from '@deepseek-ai/dsh-api-session-controller/client'
import type {} from '@deepseek-ai/dsh-api-workspace-controller/client'
import type {} from '@deepseek-ai/dsh-client-ui-conversation/client'
import type {} from '@deepseek-ai/dsh-client-ui-layout/client'
import type {} from '@deepseek-ai/dsh-client-ui-workspace/client'
import { SessionId } from '@deepseek-ai/dsh-session/types'
import type { Fetcher } from './api.ts'
import { reserveReadingSession, type IndexedReadingSource } from './reading-api.ts'

interface ReadingSessionRequest {
  readonly fetcher: Fetcher
  readonly projectId: string
  readonly paperId: string
  readonly prompt: string
  readonly source?: IndexedReadingSource
}

export type OpenProjectReadingSession = (request: ReadingSessionRequest) => Promise<void>

declare module '@deepseek-ai/dsh-api-session-controller/client' {
  interface SessionReferenceSourceMap {
    'nexus-project-reading': true
  }
}

/** Create the reading launcher when the native conversation services are available. */
export function projectReadingLauncher(ctx: Context): OpenProjectReadingSession | undefined {
  const layout = ctx.get('layout')
  const sessions = ctx.get('sessions')
  const conversation = ctx.get('conversation')
  const workspaces = ctx.get('workspaces')
  if (!layout || !sessions || !conversation || !workspaces) return undefined

  return async ({ fetcher, projectId, paperId, prompt, source }) => {
    const navigation = layout.beginNavigation()
    const reserved = await reserveReadingSession(fetcher, projectId, paperId, navigation, source)
    const id = SessionId(reserved.session_id)
    await sessions.refresh()
    navigation.throwIfAborted()
    const catalog = sessions.list.getSnapshot()
    if (catalog.phase !== 'ready') throw new Error('Session catalog is unavailable')
    if (!catalog.ids.includes(id)) {
      const items = workspaces.list.getSnapshot().items
      const path = reserved.workspace_dir
      const workspace = path
        ? items.find(item => item.path === path) ?? await workspaces.create({ path })
        : await workspaces.initializeDefault(navigation) ?? items[0]
      navigation.throwIfAborted()
      if (workspace === undefined) throw new Error('Choose a Harness workspace to start reading')
      const created = await sessions.create({ sessionId: id, workspaceId: workspace.workspaceId })
      if (created !== id && !sessions.list.getSnapshot().ids.includes(id)) {
        throw new Error('Harness could not open the reserved session')
      }
    }
    navigation.throwIfAborted()
    await sessions.using(id, { source: 'nexus-project-reading', signal: navigation }, ({ binding }) => {
      navigation.throwIfAborted()
      if (sessions.list.getSnapshot().byId[id]?.blank) {
        const draft = conversation.input.requestDraftInitialization(binding, { prompt, whenDraftExists: 'keep' })
        if (draft === 'blocked') throw new Error('Unable to prepare the reading session draft')
      }
      ctx.uiWorkspace.openSession(id)
    })
  }
}
