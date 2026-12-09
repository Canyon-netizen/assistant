import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import css from './NexusWorkbenchPage.module.css'

interface Props extends PropsLocale<'nexus.workbench'> {
  readonly loading: boolean
  readonly failed: boolean
  readonly onRetry?: () => Promise<void>
}

/** Announces a tab request while keeping errors separate from empty data. */
export function TabLoadNotice({ loading, failed, onRetry, t }: Props) {
  if (loading) return <p className={css.meta} role="status">{t('tabLoad.loading')}</p>
  if (!failed) return null
  return (
    <div className={css.banner}>
      <span role="alert">{t('tabLoad.failed')}</span>
      {onRetry && (
        <div className={css.cardActions}>
          <button className={css.btn} type="button" onClick={() => { void onRetry() }}>{t('action.refresh')}</button>
        </div>
      )}
    </div>
  )
}
