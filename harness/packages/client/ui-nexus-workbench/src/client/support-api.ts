import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'

export interface NexusVersionInfo {
  readonly version: string
  readonly check_url_configured: boolean
}

export interface NexusUpdateInfo {
  readonly has_update: boolean
  readonly current: string
  readonly latest?: string | null
  readonly download_url?: string
  readonly error?: string
  readonly check_url_configured?: boolean
}

export type IssueCategory = 'bug' | 'feature' | 'ux' | 'question'

export interface IssueDraft {
  readonly title: string
  readonly description: string
  readonly category: IssueCategory
  readonly include_diagnostics: boolean
}

export interface IssuePreview {
  readonly review_id: string
  readonly repo: string
  readonly title: string
  readonly body: string
}

export interface IssueDelivery {
  readonly status: 'created' | 'fallback'
  readonly issue_url?: string | null
  readonly fallback_url?: string
  readonly submission_uncertain?: boolean
}

async function postIssue<T>(fetcher: Fetcher, action: 'preview' | 'confirm', body: IssueDraft | { review_id: string }): Promise<T> {
  return readJson<T>(await fetcher(`${NEXUS_API_PREFIX_ROUTE}/github-issues/${action}`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify(body),
  }))
}

/** Read the installed version from the local backend. */
export async function fetchNexusVersion(fetcher: Fetcher): Promise<NexusVersionInfo> {
  return readJson<NexusVersionInfo>(await fetcher(`${NEXUS_API_PREFIX_ROUTE}/update/version`))
}

/** Check the configured update source in response to a user action. */
export async function checkNexusUpdate(fetcher: Fetcher): Promise<NexusUpdateInfo> {
  return readJson<NexusUpdateInfo>(await fetcher(`${NEXUS_API_PREFIX_ROUTE}/update/check?force=true`))
}

/** Prepare an exact redacted review without delivery. */
export async function previewNexusIssue(fetcher: Fetcher, draft: IssueDraft): Promise<IssuePreview> {
  return postIssue(fetcher, 'preview', draft)
}

/** Submit the reviewed snapshot, or get the result of the same confirmation. */
export async function confirmNexusIssue(fetcher: Fetcher, reviewId: string): Promise<IssueDelivery> {
  return postIssue(fetcher, 'confirm', { review_id: reviewId })
}
