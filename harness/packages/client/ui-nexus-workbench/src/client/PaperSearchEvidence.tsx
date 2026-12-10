import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type { NexusPaperHit } from '@nexus/dsh-host-nexus-bridge/shared'
import css from './NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly hit: NexusPaperHit
  readonly expanded: boolean
}

export function PaperSearchEvidence({ hit, expanded, t }: Props) {
  const section = hit.section?.trim()
  const context = expanded && hit.context?.text?.trim() ? hit.context : null
  const contextSection = context?.section?.trim()
  return (
    <div className={css.cardMain}>
      <span className={css.meta}>{section ? t('papers.hitAt', { section }) : t('papers.hit')}</span>
      <p className={expanded ? css.fullAbstract : css.excerpt}>
        {hit.text}{hit.truncated && '…'}
      </p>
      {hit.quotable === false && <span className={css.meta}>{t('papers.hitCheckOriginal')}</span>}
      {context && (
        <>
          <span className={css.meta}>
            {contextSection ? t('papers.hitContextAt', { section: contextSection }) : t('papers.hitContext')}
          </span>
          <p className={css.fullAbstract}>{context.text}</p>
        </>
      )}
    </div>
  )
}
