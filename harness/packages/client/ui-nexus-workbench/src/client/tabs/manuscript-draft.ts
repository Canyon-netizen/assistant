import type { NexusManuscriptItem } from '@nexus/dsh-host-nexus-bridge/shared'

export const MANUSCRIPT_SECTIONS = [
  'abstract',
  'introduction',
  'related_work',
  'method',
  'experiments',
  'limitations',
  'rebuttal',
  'bibtex',
] as const

type ManuscriptSection = typeof MANUSCRIPT_SECTIONS[number]

/** Unsaved edits retain the saved revision they were made against. */
export interface ManuscriptDraft {
  readonly base: NexusManuscriptItem
  readonly sections: Readonly<Record<string, string>>
  readonly bibtex: string
  readonly activeSection: ManuscriptSection
}

export function openManuscriptDraft(base: NexusManuscriptItem, activeSection: ManuscriptSection = 'abstract'): ManuscriptDraft {
  return { base, sections: base.sections ?? {}, bibtex: base.bibtex ?? '', activeSection }
}

function changedSections(draft: ManuscriptDraft): string[] {
  const base = draft.base.sections ?? {}
  return [...new Set([...Object.keys(base), ...Object.keys(draft.sections)])]
    .filter(key => (base[key] ?? '') !== (draft.sections[key] ?? ''))
}

export function isManuscriptDraftDirty(draft: ManuscriptDraft): boolean {
  return changedSections(draft).length > 0 || draft.bibtex !== (draft.base.bibtex ?? '')
}

/** Carry only the user's changed fields onto a newer version after explicit review. */
export function rebaseManuscriptDraft(draft: ManuscriptDraft, latest: NexusManuscriptItem): ManuscriptDraft {
  const next = openManuscriptDraft(latest, draft.activeSection)
  return {
    ...next,
    sections: { ...next.sections, ...Object.fromEntries(changedSections(draft).map(key => [key, draft.sections[key] ?? ''])) },
    bibtex: draft.bibtex === (draft.base.bibtex ?? '') ? next.bibtex : draft.bibtex,
  }
}
