import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type {
  NexusFeishuQrStartResponse,
  NexusImChannelConfig,
  NexusImConnectorState,
  NexusImEventItem,
} from '@nexus/dsh-host-nexus-bridge/shared'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import {
  cancelFeishuQrSetup,
  catchupFeishuMessages,
  controlImConnector,
  fetchImConfig,
  fetchImConnectorsStatus,
  fetchImEvents,
  pollFeishuQrSetup,
  saveImConfig,
  sendImPushTest,
  startFeishuQrSetup,
  type Fetcher,
} from '../api.ts'
import { TabLoadNotice } from '../TabLoadNotice.tsx'
import css from '../NexusWorkbenchPage.module.css'

export interface ImBotTabProps {
  readonly fetcher: Fetcher
  readonly t: PropsLocale<'nexus.workbench'>['t']
}

export function ImBotTab({ fetcher, t }: ImBotTabProps) {
  const [connectors, setConnectors] = useState<Readonly<Record<string, NexusImConnectorState>>>({})
  const [channels, setChannels] = useState<Readonly<Record<string, NexusImChannelConfig>>>({})
  const [events, setEvents] = useState<readonly NexusImEventItem[]>([])
  const [statusMsg, setStatusMsg] = useState('')
  const [saving, setSaving] = useState(false)
  const [sources, setSources] = useState({ loading: true, config: false, connectors: false, events: false })

  // Editable form state (Feishu + Telegram)
  const [feishuEnabled, setFeishuEnabled] = useState(false)
  const [feishuAppId, setFeishuAppId] = useState('')
  const [feishuSecret, setFeishuSecret] = useState('')
  const [feishuPushGpu, setFeishuPushGpu] = useState(true)
  const [feishuAlertChat, setFeishuAlertChat] = useState('')

  const [telegramEnabled, setTelegramEnabled] = useState(false)
  const [telegramToken, setTelegramToken] = useState('')
  const [telegramAlertChat, setTelegramAlertChat] = useState('')

  // Feishu QR setup state
  const [qrState, setQrState] = useState<NexusFeishuQrStartResponse | null>(null)
  const [qrMessage, setQrMessage] = useState('')
  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  const clearPollTimer = useCallback(() => {
    if (pollTimerRef.current !== null) {
      clearTimeout(pollTimerRef.current)
      pollTimerRef.current = null
    }
  }, [])

  const loadAll = useCallback(async () => {
    setSources(previous => ({ ...previous, loading: true }))
    const [cfgRes, connRes, evRes] = await Promise.allSettled([
      fetchImConfig(fetcher),
      fetchImConnectorsStatus(fetcher),
      fetchImEvents(fetcher),
    ])
    if (cfgRes.status === 'fulfilled') {
      const ch = cfgRes.value.channels ?? {}
      setChannels(ch)
      const f = ch.feishu ?? {}
      setFeishuEnabled(Boolean(f.enabled))
      setFeishuAppId(f.app_id ?? '')
      setFeishuSecret(f.app_secret ?? '')
      setFeishuPushGpu(f.push_gpu_alerts !== false)
      setFeishuAlertChat(f.alert_chat_id ?? '')

      const tg = ch.telegram ?? {}
      setTelegramEnabled(Boolean(tg.enabled))
      setTelegramToken(tg.bot_token ?? '')
      setTelegramAlertChat(tg.alert_chat_id ?? '')
    }
    if (connRes.status === 'fulfilled') setConnectors(connRes.value.connectors ?? {})
    if (evRes.status === 'fulfilled') setEvents(evRes.value.events ?? [])
    setSources({
      loading: false,
      config: cfgRes.status === 'fulfilled',
      connectors: connRes.status === 'fulfilled',
      events: evRes.status === 'fulfilled',
    })
  }, [fetcher])

  useEffect(() => {
    void loadAll()
    return () => clearPollTimer()
  }, [loadAll, clearPollTimer])

  const schedulePoll = useCallback((sessionId: string, intervalSec: number) => {
    clearPollTimer()
    pollTimerRef.current = setTimeout(() => {
      void pollFeishuQrSetup(sessionId, fetcher)
        .then((res) => {
          setQrMessage(res.message ?? res.status)
          if (res.status === 'pending') {
            schedulePoll(sessionId, res.interval ?? intervalSec)
            return
          }
          setQrState(null)
          if (res.status === 'completed') {
            void loadAll()
          }
        })
        .catch((err: unknown) => {
          setQrMessage(err instanceof Error ? err.message : String(err))
          setQrState(null)
        })
    }, Math.max(1, intervalSec) * 1000)
  }, [clearPollTimer, fetcher, loadAll])

  const handleStartQr = async (brand: 'feishu' | 'lark'): Promise<void> => {
    setStatusMsg('')
    try {
      const started = await startFeishuQrSetup(brand, true, fetcher)
      setQrState(started)
      setQrMessage(started.message ?? '')
      if (started.status === 'pending' && started.session_id) {
        schedulePoll(started.session_id, started.interval ?? 3)
      }
    } catch (err) {
      setQrMessage(err instanceof Error ? err.message : String(err))
    }
  }

  const handleCancelQr = async (): Promise<void> => {
    clearPollTimer()
    const sid = qrState?.session_id
    setQrState(null)
    setQrMessage('')
    if (sid) {
      await cancelFeishuQrSetup(sid, fetcher).catch(() => ({}))
    }
  }

  const handleSaveConfig = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    if (saving || sources.loading || !sources.config) return
    setSaving(true)
    setStatusMsg('')
    try {
      const nextChannels: Record<string, NexusImChannelConfig> = {
        ...channels,
        feishu: {
          ...(channels.feishu ?? {}),
          enabled: feishuEnabled,
          app_id: feishuAppId.trim(),
          app_secret: feishuSecret.trim(),
          push_gpu_alerts: feishuPushGpu,
          alert_chat_id: feishuAlertChat.trim(),
        },
        telegram: {
          ...(channels.telegram ?? {}),
          enabled: telegramEnabled,
          bot_token: telegramToken.trim(),
          alert_chat_id: telegramAlertChat.trim(),
        },
      }
      await saveImConfig(nextChannels, fetcher)
      setStatusMsg(t('im.savedOk'))
      await loadAll()
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  const handleControl = async (channel: 'feishu' | 'telegram' | 'wecom', action: 'start' | 'stop'): Promise<void> => {
    setStatusMsg('')
    try {
      await controlImConnector(channel, action, fetcher)
      await loadAll()
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : String(err))
    }
  }

  const handlePushTest = async (channel: 'feishu' | 'telegram'): Promise<void> => {
    setStatusMsg('')
    try {
      const res = await sendImPushTest(channel, fetcher)
      const detail = typeof res.detail === 'string' ? res.detail.trim() : ''
      setStatusMsg(detail || t('im.testPushNoResult'))
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : String(err))
    }
  }

  return (
    <section className={css.cardList}>
      <TabLoadNotice
        loading={sources.loading}
        failed={!sources.config || !sources.connectors || !sources.events}
        onRetry={loadAll}
        t={t}
      />
      <article className={css.card}>
        <div className={css.cardHeader}>
          <div className={css.cardMain}>
            <h3 className={css.cardTitle}>{t('im.qrTitle')}</h3>
            <p className={css.meta} style={{ margin: 0 }}>{t('im.qrDesc')}</p>
          </div>
          <div className={css.cardActions}>
            <button type="button" className={clsx(css.btn, css.btnPrimary)} onClick={() => { void handleStartQr('feishu') }}>
              {t('im.qrStartFeishu')}
            </button>
            <button type="button" className={css.btn} onClick={() => { void handleStartQr('lark') }}>
              {t('im.qrStartLark')}
            </button>
          </div>
        </div>
        {qrState && (
          <div className={css.qrBox}>
            {qrState.qr_svg_data_uri && (
              <img src={qrState.qr_svg_data_uri} alt="Feishu QR" className={css.qrImg} />
            )}
            <div className={css.cardMain}>
              {qrState.user_code && (
                <strong>{t('im.qrUserCode', { code: qrState.user_code })}</strong>
              )}
              {qrMessage && <span className={css.meta}>{qrMessage}</span>}
              <div className={css.headerActions}>
                {qrState.verification_uri_complete && (
                  <a className={css.btn} href={qrState.verification_uri_complete} target="_blank" rel="noreferrer">
                    {t('im.qrOpenLink')}
                  </a>
                )}
                <button type="button" className={css.btn} onClick={() => { void handleCancelQr() }}>
                  {t('im.qrCancel')}
                </button>
              </div>
            </div>
          </div>
        )}
        {!qrState && qrMessage && <span className={css.meta}>{qrMessage}</span>}
      </article>

      <article className={css.card}>
        <div className={css.cardHeader}>
          <h3 className={css.cardTitle}>{t('im.connectorsTitle')}</h3>
          <div className={css.cardActions}>
            <button type="button" className={css.btn} onClick={() => { void catchupFeishuMessages(fetcher).then(() => loadAll()) }}>
              {t('im.catchupBtn')}
            </button>
            <button type="button" className={css.btn} onClick={() => { void handlePushTest('feishu') }}>
              {t('im.testFeishuBtn')}
            </button>
            <button type="button" className={css.btn} onClick={() => { void handlePushTest('telegram') }}>
              {t('im.testTelegramBtn')}
            </button>
          </div>
        </div>
        {statusMsg && <span className={css.meta}>{statusMsg}</span>}
        <div className={css.cardGrid}>
          {Object.entries(connectors).map(([channel, info]) => (
            <div key={channel} className={css.card}>
              <div className={css.cardHeader}>
                <strong className={css.cardTitle}>{channel.toUpperCase()}</strong>
                <span className={clsx(css.pill, info.active ? css.pillOk : '')}>{info.state}</span>
              </div>
              <span className={css.meta}>
                {t('studio.imState', {
                  state: info.state,
                  mode: info.mode || 'default',
                  count: String(info.messages_handled ?? 0),
                })}
              </span>
              {info.last_error && <span className={css.meta}>{info.last_error}</span>}
              {(channel === 'feishu' || channel === 'telegram') && (
                <div className={css.headerActions}>
                  <button type="button" className={css.btn} onClick={() => { void handleControl(channel, 'start') }}>
                    {t('im.startBtn')}
                  </button>
                  <button type="button" className={css.btn} onClick={() => { void handleControl(channel, 'stop') }}>
                    {t('im.stopBtn')}
                  </button>
                </div>
              )}
            </div>
          ))}
        </div>
      </article>

      <form className={css.card} onSubmit={(e) => { void handleSaveConfig(e) }}>
        <div className={css.cardHeader}>
          <h3 className={css.cardTitle}>{t('im.configTitle')}</h3>
          <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={saving || sources.loading || !sources.config}>
            {saving ? t('im.saving') : t('im.saveBtn')}
          </button>
        </div>

        <div className={css.cardGrid}>
          <div className={css.card}>
            <strong className={css.cardTitle}>FEISHU / LARK</strong>
            <label className={css.toggleRow}>
              <input type="checkbox" checked={feishuEnabled} onChange={e => setFeishuEnabled(e.target.checked)} />
              <span>{t('im.enabledLabel')}</span>
            </label>
            <label className={css.toggleRow}>
              <input type="checkbox" checked={feishuPushGpu} onChange={e => setFeishuPushGpu(e.target.checked)} />
              <span>{t('im.pushAlertsLabel')}</span>
            </label>
            <input
              className={css.formInput}
              type="text"
              value={feishuAppId}
              onChange={e => setFeishuAppId(e.target.value)}
              placeholder={t('im.feishuAppId')}
            />
            <input
              className={css.formInput}
              type="password"
              value={feishuSecret}
              onChange={e => setFeishuSecret(e.target.value)}
              placeholder={t('im.feishuAppSecret')}
            />
            <input
              className={css.formInput}
              type="text"
              value={feishuAlertChat}
              onChange={e => setFeishuAlertChat(e.target.value)}
              placeholder={t('im.alertChatId')}
            />
          </div>

          <div className={css.card}>
            <strong className={css.cardTitle}>TELEGRAM</strong>
            <label className={css.toggleRow}>
              <input type="checkbox" checked={telegramEnabled} onChange={e => setTelegramEnabled(e.target.checked)} />
              <span>{t('im.enabledLabel')}</span>
            </label>
            <input
              className={css.formInput}
              type="password"
              value={telegramToken}
              onChange={e => setTelegramToken(e.target.value)}
              placeholder={t('im.telegramToken')}
            />
            <input
              className={css.formInput}
              type="text"
              value={telegramAlertChat}
              onChange={e => setTelegramAlertChat(e.target.value)}
              placeholder={t('im.alertChatId')}
            />
          </div>
        </div>
      </form>

      <article className={css.card}>
        <h3 className={css.cardTitle}>{t('im.eventsTitle')}</h3>
        {events.length === 0
          ? !sources.loading && sources.events && <span className={css.meta}>{t('im.eventsEmpty')}</span>
          : events.slice(0, 10).map((ev, idx) => (
            <div key={ev.id ?? String(idx)} className={css.badgeRow}>
              {ev.channel && <span className={css.toolTag}>{ev.channel}</span>}
              <span className={css.meta}>{ev.summary || ev.text || ev.kind || ''}</span>
            </div>
          ))}
      </article>
    </section>
  )
}
