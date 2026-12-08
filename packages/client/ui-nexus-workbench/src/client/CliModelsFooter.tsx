/** Native `settings.models.footer` card showing local CLI model providers alongside API & DeepSeek login. */
import { useEffect, useState } from 'react'
import clsx from 'clsx'
import type { NexusCliProviderInfo } from '@nexus/dsh-host-nexus-bridge/shared'
import type { InjectFace, PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import { fetchBridgeStatus, type Fetcher } from './api.ts'
import css from './NexusWorkbenchPage.module.css'

export interface CliModelsFooterInjected {
  readonly fetcher?: Fetcher
}

export type CliModelsFooterProps = InjectFace<CliModelsFooterInjected> & PropsLocale<'nexus.workbench'>

export function CliModelsFooter({ fetcher = fetch, t }: CliModelsFooterProps) {
  const [providers, setProviders] = useState<readonly NexusCliProviderInfo[] | null>(null)

  useEffect(() => {
    let active = true
    void fetchBridgeStatus(fetcher)
      .then((res) => {
        if (active) setProviders(res.cliProviders ?? [])
      })
      .catch(() => {
        if (active) setProviders([])
      })
    return () => { active = false }
  }, [fetcher])

  return (
    <section className={css.card} aria-label={t('cli.title')}>
      <div className={css.cardHeader}>
        <h3 className={css.cardTitle}>{t('cli.title')}</h3>
        <span className={css.pill}>{t('cli.badge')}</span>
      </div>
      <p className={css.meta} style={{ margin: 0 }}>{t('cli.desc')}</p>
      {providers !== null && providers.length > 0 && (
        <div className={css.cardGrid}>
          {providers.map(item => (
            <div key={item.id} className={css.card}>
              <div className={css.cardHeader}>
                <strong className={css.cardTitle}>{item.displayName}</strong>
                <span className={clsx(css.pill, item.ready ? css.pillOk : css.pillOff)}>
                  {item.ready
                    ? t('cli.ready', { count: String(item.modelsCount) })
                    : t('cli.notInstalled')}
                </span>
              </div>
              {item.accountSummary && <span className={css.meta}>{item.accountSummary}</span>}
              <span className={css.meta}>{t('cli.defaultModel', { model: item.defaultModel })}</span>
              {item.note && <span className={css.meta}>{item.note}</span>}
            </div>
          ))}
        </div>
      )}
    </section>
  )
}
