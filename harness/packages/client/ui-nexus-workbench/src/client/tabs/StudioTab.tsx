import { useCallback, useEffect, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import type {
  NexusGroupMeetingPacketItem,
  NexusImConnectorState,
  NexusLatexAuditSummaryItem,
  NexusManuscriptAuditResult,
  NexusManuscriptItem,
  NexusMeetingDeckItem,
  NexusProactiveReportItem,
} from '@nexus/dsh-host-nexus-bridge/shared'
import type { PropsLocale } from '@deepseek-ai/dsh-client-ui-slots/client'
import {
  NexusApiError,
  auditManuscript,
  createManuscript,
  deckDownloadUrl,
  deleteManuscript,
  fetchGroupMeetingPackets,
  fetchImConnectorsStatus,
  fetchLatexAudits,
  fetchManuscriptDetail,
  fetchManuscripts,
  fetchMeetingDecks,
  fetchProactiveReports,
  latexAuditExportUrl,
  manuscriptExportUrl,
  packetExportUrl,
  redteamManuscript,
  runLatexCitationAudit,
  undoManuscript,
  updateManuscript,
  type Fetcher,
} from '../api.ts'
import { TabLoadNotice } from '../TabLoadNotice.tsx'
import { StudioWritingExtras } from './StudioWritingExtras.tsx'
import css from '../NexusWorkbenchPage.module.css'

export interface StudioTabProps {
  readonly fetcher: Fetcher
  readonly onStartChat: (prompt: string) => void
  readonly onOpenImTab: () => void
  readonly onOpenPlans?: (() => void) | undefined
  readonly t: PropsLocale<'nexus.workbench'>['t']
}

const MANUSCRIPT_SECTIONS = [
  'abstract',
  'introduction',
  'related_work',
  'method',
  'experiments',
  'limitations',
  'rebuttal',
  'bibtex',
] as const

export function StudioTab({ fetcher, onStartChat, onOpenImTab, onOpenPlans, t }: StudioTabProps) {
  const [loading, setLoading] = useState(true)
  const [loaded, setLoaded] = useState({ manuscripts: false, meetings: false, reports: false, other: false })
  const [manuscripts, setManuscripts] = useState<readonly NexusManuscriptItem[]>([])
  const [newTitle, setNewTitle] = useState('')
  const [newVenue, setNewVenue] = useState('')

  const [editingMs, setEditingMs] = useState<NexusManuscriptItem | null>(null)
  const [activeSection, setActiveSection] = useState<string>('abstract')
  const [draftSections, setDraftSections] = useState<Record<string, string>>({})
  const [draftBibtex, setDraftBibtex] = useState('')
  const [savingMs, setSavingMs] = useState(false)
  const [redteamResult, setRedteamResult] = useState<{ id: string; section: string; count: number }>()
  const [deletion, setDeletion] = useState<{ id: string; state: 'pending' | 'conflict' | 'failed' }>()

  const [auditingIds, setAuditingIds] = useState<Readonly<Record<string, boolean>>>({})
  const [auditsById, setAuditsById] = useState<Readonly<Record<string, NexusManuscriptAuditResult>>>({})

  const [packets, setPackets] = useState<readonly NexusGroupMeetingPacketItem[]>([])
  const [decks, setDecks] = useState<readonly NexusMeetingDeckItem[]>([])
  const [reports, setReports] = useState<readonly NexusProactiveReportItem[]>([])
  const [connectors, setConnectors] = useState<Readonly<Record<string, NexusImConnectorState>>>({})

  const [latexAudits, setLatexAudits] = useState<readonly NexusLatexAuditSummaryItem[]>([])
  const [texInput, setTexInput] = useState('')
  const [bibInput, setBibInput] = useState('')
  const [latexStatus, setLatexStatus] = useState('')

  const loadAll = useCallback(async () => {
    setLoading(true)
    try {
      const [msRes, pktRes, deckRes, repRes, imRes, auditRes] = await Promise.allSettled([
        fetchManuscripts(fetcher),
        fetchGroupMeetingPackets(fetcher),
        fetchMeetingDecks(fetcher),
        fetchProactiveReports(fetcher),
        fetchImConnectorsStatus(fetcher),
        fetchLatexAudits(fetcher),
      ])
      if (msRes.status === 'fulfilled') setManuscripts(msRes.value.manuscripts ?? [])
      if (pktRes.status === 'fulfilled') setPackets(pktRes.value.items ?? [])
      if (deckRes.status === 'fulfilled') setDecks(deckRes.value.items ?? [])
      if (repRes.status === 'fulfilled') setReports(repRes.value.reports ?? [])
      if (imRes.status === 'fulfilled') setConnectors(imRes.value.connectors ?? {})
      if (auditRes.status === 'fulfilled') setLatexAudits(auditRes.value.items ?? [])
      setLoaded({
        manuscripts: msRes.status === 'fulfilled',
        meetings: pktRes.status === 'fulfilled' && deckRes.status === 'fulfilled',
        reports: repRes.status === 'fulfilled',
        other: imRes.status === 'fulfilled' && auditRes.status === 'fulfilled',
      })
    } finally {
      setLoading(false)
    }
  }, [fetcher])

  useEffect(() => {
    void loadAll()
  }, [loadAll])

  const openEditor = async (msId: string): Promise<void> => {
    if (editingMs?.id === msId) {
      setEditingMs(null)
      return
    }
    const res = await fetchManuscriptDetail(msId, fetcher)
    const full = res.manuscript
    setEditingMs(full)
    setDraftSections({ ...(full.sections ?? {}) })
    setDraftBibtex(full.bibtex ?? '')
    setActiveSection('abstract')
    setRedteamResult(undefined)
  }

  const handleCreateMs = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    const title = newTitle.trim()
    if (!title) return
    await createManuscript({ title, ...(newVenue.trim() ? { venue: newVenue.trim() } : {}) }, fetcher)
    setNewTitle('')
    setNewVenue('')
    await loadAll()
  }

  const handleSaveMs = async (): Promise<void> => {
    if (!editingMs || savingMs) return
    setSavingMs(true)
    try {
      const res = await updateManuscript(editingMs.id, {
        expected_revision: editingMs.revision ?? 1,
        sections: draftSections,
        bibtex: draftBibtex,
      }, fetcher)
      setEditingMs(res.manuscript)
      await loadAll()
    } finally {
      setSavingMs(false)
    }
  }

  const handleOfflineRedteam = async (): Promise<void> => {
    if (!editingMs || activeSection === 'bibtex') return
    const res = await redteamManuscript(editingMs.id, activeSection, 'benchmark_auditor', fetcher)
    setRedteamResult({ id: editingMs.id, section: activeSection, count: res.critiques.length })
  }

  const handleDeleteMs = async (ms: NexusManuscriptItem): Promise<void> => {
    if (ms.revision === undefined || deletion?.state === 'pending') return
    setDeletion({ id: ms.id, state: 'pending' })
    try {
      await deleteManuscript(ms.id, ms.revision, fetcher)
      setManuscripts(items => items.filter(item => item.id !== ms.id))
      setEditingMs(current => current?.id === ms.id ? null : current)
      setDeletion(undefined)
    } catch (error) {
      const state = error instanceof NexusApiError && error.status === 409 ? 'conflict' : 'failed'
      setDeletion({ id: ms.id, state })
      if (state === 'conflict') await loadAll()
    }
  }

  const handleUndoMs = async (): Promise<void> => {
    if (!editingMs) return
    const res = await undoManuscript(editingMs.id, editingMs.revision ?? 1, fetcher)
    setEditingMs(res.manuscript)
    setDraftSections({ ...(res.manuscript.sections ?? {}) })
    setDraftBibtex(res.manuscript.bibtex ?? '')
    await loadAll()
  }

  const handleAuditManuscript = async (msId: string): Promise<void> => {
    if (auditingIds[msId]) return
    setAuditingIds(prev => ({ ...prev, [msId]: true }))
    try {
      const res = await auditManuscript(msId, fetcher)
      setAuditsById(prev => ({ ...prev, [msId]: res.audit }))
    } finally {
      setAuditingIds(prev => ({ ...prev, [msId]: false }))
    }
  }

  const handleRunLatexAudit = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    if (!texInput.trim()) return
    const res = await runLatexCitationAudit({
      tex_content: texInput,
      ...(bibInput.trim() ? { bib_content: bibInput } : {}),
    }, fetcher)
    setLatexStatus(typeof res.audit_id === 'string' ? `已生成核查报告 ${res.audit_id}` : '核查完成')
    await loadAll()
  }

  return (
    <section className={css.cardList}>
      {onOpenPlans && <div className={css.cardActions}>
        <button type="button" className={css.btn} onClick={onOpenPlans}>{t('plan.title')}</button>
      </div>}
      <div className={css.headerActions}>
        <h2 className={css.sectionHeading} style={{ flex: 1 }}>{t('studio.manuscriptsTitle')}</h2>
        <button type="button" className={css.btn} disabled={loading} onClick={() => { void loadAll() }}>
          {t('studio.refresh')}
        </button>
      </div>

      <TabLoadNotice loading={loading} failed={Object.values(loaded).some(value => !value)} t={t} />

      <form className={css.searchBar} onSubmit={(e) => { void handleCreateMs(e) }}>
        <input
          className={css.searchInput}
          type="text"
          value={newTitle}
          onChange={e => setNewTitle(e.target.value)}
          placeholder={t('studio.newMsTitle')}
        />
        <input
          className={css.searchInput}
          style={{ flex: '0 0 180px' }}
          type="text"
          value={newVenue}
          onChange={e => setNewVenue(e.target.value)}
          placeholder={t('studio.newMsVenue')}
        />
        <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={!newTitle.trim()}>
          {t('studio.createMsBtn')}
        </button>
      </form>

      {manuscripts.length === 0
        ? !loading && loaded.manuscripts && <div className={css.card}><span className={css.meta}>{t('studio.manuscriptsEmpty')}</span></div>
        : manuscripts.map((ms) => {
          const audit = auditsById[ms.id]
          const isAuditing = Boolean(auditingIds[ms.id])
          const isEditing = editingMs?.id === ms.id
          const deleteState = deletion?.id === ms.id ? deletion.state : undefined
          const sectionCount = ms.sections ? Object.keys(ms.sections).length : 0
          const auditSummary = audit
            ? t('studio.auditSummary', {
              missing: String(audit.citations.missing_keys.length),
              unused: String(audit.citations.unused_keys.length),
              placeholders: String(audit.placeholders.length),
              numeric: String(audit.numerical_consistency.length),
              claims: String(audit.unsupported_claims.length),
            })
            : ''
          return (
            <article key={ms.id} className={css.card}>
              <div className={css.cardHeader}>
                <div className={css.cardMain}>
                  <h3 className={css.cardTitle}>{ms.title}</h3>
                  <span className={css.meta}>
                    {t('studio.manuscriptMeta', {
                      venue: ms.venue || 'Research Manuscript',
                      revision: String(ms.revision ?? 1),
                      sections: String(sectionCount),
                    })}
                  </span>
                </div>
                <div className={css.cardActions}>
                  <button type="button" className={css.btn} onClick={() => { void openEditor(ms.id) }}>
                    {isEditing ? t('studio.closeEditorBtn') : t('studio.editBtn')}
                  </button>
                  <button type="button" className={css.btn} disabled={isAuditing} onClick={() => { void handleAuditManuscript(ms.id) }}>
                    {isAuditing ? t('studio.auditing') : t('studio.auditBtn')}
                  </button>
                  <a className={css.btn} href={manuscriptExportUrl(ms.id)} download>
                    {t('studio.exportZipBtn')}
                  </a>
                  <button
                    type="button"
                    className={clsx(css.btn, css.btnPrimary)}
                    onClick={() => onStartChat(t('studio.redteamPrompt', {
                      title: ms.title,
                      venue: ms.venue || 'Manuscript',
                      id: ms.id,
                      auditNote: auditSummary ? `最近体检结果：${auditSummary}` : '',
                    }))}
                  >
                    {t('studio.redteamBtn')}
                  </button>
                  <button
                    type="button"
                    className={css.btn}
                    disabled={loading || ms.revision === undefined || deletion?.state === 'pending'}
                    onClick={() => { void handleDeleteMs(ms) }}
                  >
                    {t('studio.deleteMsBtn')}
                  </button>
                </div>
              </div>
              {(deleteState === 'conflict' || deleteState === 'failed') && (
                <p className={css.meta} role="alert">
                  {t(deleteState === 'conflict' ? 'studio.deleteConflict' : 'studio.deleteFailed')}
                </p>
              )}
              {audit && <span className={css.meta}>{auditSummary}</span>}
              {isEditing && editingMs && (
                <div className={css.detailDrawer}>
                  <div className={css.badgeRow}>
                    {MANUSCRIPT_SECTIONS.map(sec => (
                      <button
                        key={sec}
                        type="button"
                        className={clsx(css.subSwitchBtn, activeSection === sec && css.subSwitchBtnActive)}
                        onClick={() => setActiveSection(sec)}
                      >
                        {sec}
                      </button>
                    ))}
                  </div>
                  <textarea
                    className={css.textarea}
                    rows={8}
                    value={activeSection === 'bibtex' ? draftBibtex : (draftSections[activeSection] ?? '')}
                    onChange={(e) => {
                      const val = e.target.value
                      if (activeSection === 'bibtex') setDraftBibtex(val)
                      else setDraftSections(prev => ({ ...prev, [activeSection]: val }))
                    }}
                  />
                  <div className={css.headerActions}>
                    <button type="button" className={clsx(css.btn, css.btnPrimary)} disabled={savingMs} onClick={() => { void handleSaveMs() }}>
                      {savingMs ? t('studio.savingMs') : t('studio.saveMsBtn')}
                    </button>
                    {activeSection !== 'bibtex' && (
                      <button type="button" className={css.btn} onClick={() => { void handleOfflineRedteam() }}>
                        {t('studio.offlineRedteamBtn')}
                      </button>
                    )}
                    <button type="button" className={css.btn} onClick={() => { void handleUndoMs() }}>
                      {t('studio.undoBtn')}
                    </button>
                    {redteamResult?.id === ms.id && <span className={css.meta}>{t('studio.redteamResults', {
                      section: redteamResult.section,
                      count: String(redteamResult.count),
                    })}</span>}
                  </div>
                </div>
              )}
            </article>
          )
        })}

      <h2 className={css.sectionHeading}>{t('studio.meetingTitle')}</h2>
      <article className={css.card}>
        <div className={css.cardHeader}>
          {!loading && loaded.meetings && <span className={css.meta}>
            {t('studio.meetingStats', { packets: String(packets.length), decks: String(decks.length) })}
          </span>}
          <div className={css.cardActions}>
            <button type="button" className={clsx(css.btn, css.btnPrimary)} onClick={() => onStartChat(t('studio.genPacketPrompt'))}>
              {t('studio.genPacketBtn')}
            </button>
            <button type="button" className={css.btn} onClick={() => onStartChat(t('studio.genPptxPrompt'))}>
              {t('studio.genPptxBtn')}
            </button>
          </div>
        </div>
        {packets.slice(0, 4).map(pkt => (
          <div key={pkt.packet_id} className={css.cardHeader}>
            <div className={css.cardMain}>
              <strong>{pkt.title || pkt.packet_id}</strong>
              <span className={css.meta}>
                {pkt.paper_ids ? `${String(pkt.paper_ids.length)} papers` : ''}
                {pkt.model ? ` · ${pkt.model}` : ''}
              </span>
            </div>
            <div className={css.cardActions}>
              <a className={css.btn} href={packetExportUrl(pkt.packet_id, 'md')} download>{t('studio.downloadMd')}</a>
              <a className={css.btn} href={packetExportUrl(pkt.packet_id, 'slides')} download>{t('studio.downloadSlides')}</a>
            </div>
          </div>
        ))}
        {decks.slice(0, 4).map(deck => (
          <div key={deck.deck_id} className={css.cardHeader}>
            <div className={css.cardMain}>
              <strong>{deck.title || deck.deck_id}</strong>
              <span className={css.meta}>
                {deck.presenter || 'Presenter'}
                {deck.date_str ? ` · ${deck.date_str}` : ''}
                {deck.revision ? ` · v${String(deck.revision)}` : ''}
              </span>
            </div>
            <div className={css.cardActions}>
              <a className={clsx(css.btn, css.btnPrimary)} href={deckDownloadUrl(deck.deck_id)} download>
                {t('studio.downloadPptx')}
              </a>
            </div>
          </div>
        ))}
        {reports.length === 0
          ? !loading && loaded.reports && <span className={css.meta}>{t('studio.reportsEmpty')}</span>
          : reports.slice(0, 3).map(rep => (
            <div key={rep.id} className={css.badgeRow}>
              <span className={css.toolTag}>{rep.date || rep.id}</span>
              <span className={css.meta}>{rep.summary || rep.status || ''}</span>
            </div>
          ))}
      </article>

      <h2 className={css.sectionHeading}>{t('studio.latexTitle')}</h2>
      <form className={css.card} onSubmit={(e) => { void handleRunLatexAudit(e) }}>
        <textarea
          className={css.textarea}
          rows={3}
          value={texInput}
          onChange={e => setTexInput(e.target.value)}
          placeholder={t('studio.latexTexPlaceholder')}
        />
        <textarea
          className={css.textarea}
          rows={2}
          value={bibInput}
          onChange={e => setBibInput(e.target.value)}
          placeholder={t('studio.latexBibPlaceholder')}
        />
        <div className={css.headerActions}>
          <button type="submit" className={clsx(css.btn, css.btnPrimary)} disabled={!texInput.trim()}>
            {t('studio.latexRunBtn')}
          </button>
          {latexStatus && <span className={css.meta}>{latexStatus}</span>}
        </div>
        {latexAudits.slice(0, 5).map(item => (
          <div key={item.audit_id} className={css.cardHeader}>
            <div className={css.cardMain}>
              <strong>{item.title || item.audit_id}</strong>
              {item.summary && (
                <span className={css.meta}>
                  citations {String(item.summary.citations ?? 0)} · bib {String(item.summary.bib_entries ?? 0)}
                </span>
              )}
            </div>
            <div className={css.cardActions}>
              <a className={css.btn} href={latexAuditExportUrl(item.audit_id)} download>
                {t('studio.latexExportBtn')}
              </a>
            </div>
          </div>
        ))}
      </form>

      <h2 className={css.sectionHeading}>{t('studio.imTitle')}</h2>
      <article className={css.card}>
        <div className={css.headerActions}>
          <button type="button" className={clsx(css.btn, css.btnPrimary)} onClick={() => onStartChat(t('studio.imBriefingPrompt'))}>
            {t('studio.imBriefingBtn')}
          </button>
          <button type="button" className={css.btn} onClick={onOpenImTab}>
            {t('studio.imOpenTabBtn')}
          </button>
        </div>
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
            </div>
          ))}
        </div>
      </article>

      <StudioWritingExtras fetcher={fetcher} t={t} />
    </section>
  )
}
