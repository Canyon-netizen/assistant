/**
 * Browser entry for Nexus Research Workbench:
 * - Registers left-sidebar navigation item (`sidebar.panellist`, `order: -10`)
 * - Registers main workspace panel (`main`, key `nexus-workbench`)
 */

import type { Context as ClientContext } from '@deepseek-ai/cordis'
import type {} from '@deepseek-ai/dsh-client-locale/client'
import type { MainPanelId } from '@deepseek-ai/dsh-client-ui-layout/client'
import type {} from '@deepseek-ai/dsh-client-ui-renderer/client'
import type {} from '@deepseek-ai/dsh-client-ui-sidebar/client'
import type {} from '@deepseek-ai/dsh-client-ui-settings-models/client'
import type {} from '@deepseek-ai/dsh-client-ui-slots/client'
import type {} from '@deepseek-ai/dsh-client-ui-workspace/client'
import { CliModelsFooter, type CliModelsFooterInjected } from './CliModelsFooter.tsx'
import { NexusWorkbenchIcon } from './NexusWorkbenchIcon.tsx'
import { NexusWorkbenchPage, type NexusWorkbenchInjected } from './NexusWorkbenchPage.tsx'
import { en, NS, zh, type NexusWorkbenchKey } from './locales.ts'
import type { ManuscriptDraft } from './tabs/manuscript-draft.ts'
import { projectReadingLauncher } from './project-reading-session.ts'

export const NEXUS_WORKBENCH_PANEL_ID = 'nexus-workbench' as MainPanelId

declare module '@deepseek-ai/dsh-client-ui-slots/client' {
  interface LocaleNamespaceMap {
    /** Nexus Research Workbench panel copy. */
    'nexus.workbench': NexusWorkbenchKey
  }
}

export const inject = ['slots', 'locale', 'uiWorkspace']

/** Register Nexus Research Workbench sidebar entry, main panel, and dictionaries. */
export function apply(ctx: ClientContext): void {
  ctx.effect(() => ctx.locale.register(NS, { zh, en }), 'ui-nexus-workbench: dictionaries')
  const t = ctx.locale.bind(NS)
  const manuscriptDrafts = new Map<string, ManuscriptDraft>()

  ctx.slots.inject('main', () => ctx.slots.register({
    name: 'main',
    key: NEXUS_WORKBENCH_PANEL_ID,
    locale: NS,
    inject: (): NexusWorkbenchInjected => ({
      manuscriptDrafts,
      onOpenReadingSession: projectReadingLauncher(ctx),
      onStartChat: (prompt: string) => {
        ctx.uiWorkspace.startSession(undefined, { prompt, whenDraftExists: 'append' })
      },
    }),
  }, NexusWorkbenchPage))

  ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
    name: 'sidebar.panellist',
    id: NEXUS_WORKBENCH_PANEL_ID,
    order: -10,
    locale: NS,
    label: () => t('panel'),
  }, NexusWorkbenchIcon))

  ctx.slots.inject('settings.models.footer', () => ctx.slots.register({
    name: 'settings.models.footer',
    id: 'nexus-cli-providers',
    order: 0,
    locale: NS,
    inject: (): CliModelsFooterInjected => ({}),
  }, CliModelsFooter))
}
