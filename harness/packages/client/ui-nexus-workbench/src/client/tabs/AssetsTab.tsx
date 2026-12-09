import { useCallback, useEffect, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import type {
  NexusAcademicPromptsResponse,
  NexusFormatTemplateItem,
  NexusPersonalMemoryResponse,
} from '@nexus/dsh-host-nexus-bridge/shared'
import {
  applyFormatTemplatePreset,
  deletePersonalMemoryFact,
  fetchAcademicPrompts,
  fetchFormatTemplates,
  fetchPersonalMemory,
  installMcodeAcademicSkills,
  previewFormatTemplate,
  resetFormatTemplate,
  savePersonalMemoryFact,
  updatePersonalMemorySettings,
  type Fetcher,
} from '../api.ts'
import { WorkbenchMarkdown } from '../WorkbenchMarkdown.tsx'
import css from '../NexusWorkbenchPage.module.css'

export interface AssetsTabProps {
  readonly fetcher: Fetcher
  readonly onStartChat: (prompt: string) => void
  readonly t: PropsLocale<'nexus.workbench'>['t']
}

type AssetsSubView = 'prompts' | 'templates' | 'memory'

export function AssetsTab({ fetcher, onStartChat, t }: AssetsTabProps) {
  const [sub, setSub] = useState<AssetsSubView>('prompts')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [promptsData, setPromptsData] = useState<NexusAcademicPromptsResponse | null>(null)
  const [templates, setTemplates] = useState<readonly NexusFormatTemplateItem[]>([])
  const [templatePreview, setTemplatePreview] = useState<{ id: string; markdown: string } | null>(null)

  const [memory, setMemory] = useState<NexusPersonalMemoryResponse | null>(null)
  const [factKey, setFactKey] = useState('')
  const [factVal, setFactVal] = useState('')

  const loadCurrent = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      if (sub === 'prompts') {
        setPromptsData(await fetchAcademicPrompts(fetcher))
      } else if (sub === 'templates') {
        const res = await fetchFormatTemplates(fetcher)
        setTemplates(res.templates ?? [])
      } else {
        setMemory(await fetchPersonalMemory(fetcher))
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }, [fetcher, sub])

  useEffect(() => {
    void loadCurrent()
  }, [loadCurrent])

  const handleSaveFact = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    if (!factKey.trim() || !factVal.trim()) return
    setError(null)
    try {
      const next = await savePersonalMemoryFact(factKey.trim(), factVal.trim(), fetcher)
      setMemory(next)
      setFactKey('')
      setFactVal('')
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  return (
    <section className={css.cardList}>
      <div className={css.searchBar}>
        <div className={css.subSwitch}>
          {(['prompts', 'templates', 'memory'] as const).map(view => (
            <button
              key={view}
              type="button"
              className={clsx(css.subSwitchBtn, sub === view && css.subSwitchBtnActive)}
              onClick={() => setSub(view)}
            >
              {t(`assets.sub.${view}`)}
            </button>
          ))}
        </div>
        <button type="button" className={css.btn} onClick={() => { void loadCurrent() }} disabled={loading}>
          {t('action.refresh')}
        </button>
      </div>

      {error && <div className={css.meta}>{error}</div>}

      {sub === 'prompts' && (
        <div className={css.cardList}>
          <div className={css.cardActions}>
            <button
              type="button"
              className={css.btn}
              onClick={() => { void installMcodeAcademicSkills(fetcher).then(() => loadCurrent()) }}
            >
              {t('assets.installSkillsBtn')}
            </button>
          </div>
          {(promptsData?.profiles ?? []).map(profile => (
            <article key={profile.id} className={css.card}>
              <div className={css.cardTitle}>{profile.title || profile.name || profile.id}</div>
              {profile.description && <div className={css.meta}>{profile.description}</div>}
              {profile.prompt && <WorkbenchMarkdown text={profile.prompt} t={t} />}
              <div className={css.cardActions}>
                <button
                  type="button"
                  className={clsx(css.btn, css.btnPrimary)}
                  onClick={() => onStartChat(profile.prompt || profile.title || profile.id)}
                >
                  {t('assets.usePromptBtn')}
                </button>
              </div>
            </article>
          ))}
        </div>
      )}

      {sub === 'templates' && (
        <div className={css.cardList}>
          {templates.map(tpl => (
            <article key={tpl.id} className={css.card}>
              <div className={css.cardHeaderRow}>
                <span className={css.cardTitle}>{tpl.title || tpl.name || tpl.id}</span>
                {tpl.venue && <span className={css.tag}>{tpl.venue}</span>}
              </div>
              {tpl.description && <div className={css.meta}>{tpl.description}</div>}
              <div className={css.cardActions}>
                <button
                  type="button"
                  className={clsx(css.btn, css.btnPrimary)}
                  onClick={() => {
                    void previewFormatTemplate(tpl.id, fetcher).then(res => {
                      setTemplatePreview({ id: tpl.id, markdown: res.markdown })
                    })
                  }}
                >
                  {t('assets.previewTemplateBtn')}
                </button>
                {(tpl.presets ?? []).slice(0, 3).map(presetId => (
                  <button
                    key={presetId}
                    type="button"
                    className={css.btn}
                    onClick={() => {
                      void applyFormatTemplatePreset(tpl.id, presetId, fetcher).then(res => {
                        setTemplatePreview({ id: tpl.id, markdown: res.markdown })
                      })
                    }}
                  >
                    {presetId}
                  </button>
                ))}
                <button
                  type="button"
                  className={css.btn}
                  onClick={() => {
                    void resetFormatTemplate(tpl.id, fetcher).then(res => {
                      setTemplatePreview({ id: tpl.id, markdown: res.markdown })
                    })
                  }}
                >
                  {t('assets.resetTemplateBtn')}
                </button>
              </div>
              {templatePreview?.id === tpl.id && (
                <WorkbenchMarkdown text={templatePreview.markdown} t={t} />
              )}
            </article>
          ))}
        </div>
      )}

      {sub === 'memory' && (
        <div className={css.cardList}>
          {memory && (
            <article className={css.card}>
              <div className={css.formStack}>
                <label className={css.meta}>
                  <input
                    type="checkbox"
                    checked={memory.enabled}
                    onChange={e => {
                      void updatePersonalMemorySettings({ enabled: e.target.checked }, fetcher).then(setMemory)
                    }}
                  />{' '}
                  {t('assets.memoryEnabled')}
                </label>
                <label className={css.meta}>
                  <input
                    type="checkbox"
                    checked={memory.auto_record}
                    onChange={e => {
                      void updatePersonalMemorySettings({ auto_record: e.target.checked }, fetcher).then(setMemory)
                    }}
                  />{' '}
                  {t('assets.memoryAutoRecord')}
                </label>
              </div>
            </article>
          )}

          <form className={css.formStack} onSubmit={e => { void handleSaveFact(e) }}>
            <input
              className={css.formInput}
              type="text"
              value={factKey}
              onChange={e => setFactKey(e.target.value)}
              placeholder={t('assets.factKeyPlaceholder')}
            />
            <input
              className={css.formInput}
              type="text"
              value={factVal}
              onChange={e => setFactVal(e.target.value)}
              placeholder={t('assets.factValPlaceholder')}
            />
            <button type="submit" className={clsx(css.btn, css.btnPrimary)}>{t('assets.saveFactBtn')}</button>
          </form>

          {Object.entries(memory?.facts ?? {}).length === 0 ? (
            <div className={css.empty}>{t('assets.factsEmpty')}</div>
          ) : (
            Object.entries(memory?.facts ?? {}).map(([key, value]) => (
              <article key={key} className={css.card}>
                <div className={css.cardHeaderRow}>
                  <span className={css.cardTitle}>{key}</span>
                  <button
                    type="button"
                    className={css.btn}
                    onClick={() => {
                      void deletePersonalMemoryFact(key, fetcher).then(setMemory)
                    }}
                  >
                    {t('assets.deleteFactBtn')}
                  </button>
                </div>
                <div className={css.meta}>{value}</div>
              </article>
            ))
          )}
        </div>
      )}
    </section>
  )
}
