import { NEXUS_API_PREFIX_ROUTE } from '@nexus/dsh-host-nexus-bridge/shared'
import { readJson, type Fetcher } from './api.ts'

interface BlogPost {
  readonly title: string
  readonly url: string
  readonly summary?: string
  readonly published?: string
  readonly matched_direction?: string
}

interface ResearchRound {
  readonly round: number
  readonly stage: string
  readonly summary?: string
}

interface Direction {
  readonly id: string
  readonly title: string
  readonly thesis: string
  readonly status: string
  readonly current_round: number
  readonly rounds: readonly ResearchRound[]
}

interface DomainVersion {
  readonly version_id: string
  readonly title: string
  readonly status: string
  readonly created_at?: string
}

interface DiscoveryReport {
  readonly id?: string
  readonly snapshot_id?: string
  readonly title?: string
  readonly idea?: string
  readonly paper_title?: string
}

export type RadarDecision = 'accepted' | 'deferred' | 'rejected'

export interface RadarProposal {
  readonly id: string
  readonly title: string
  readonly summary: string
  readonly status: 'pending' | RadarDecision
  readonly decision_note?: string
}

export interface RadarSnapshot {
  readonly blogs: readonly BlogPost[]
  readonly directions: readonly Direction[]
  readonly versions: readonly DomainVersion[]
  readonly discoveries: readonly DiscoveryReport[]
  readonly proposals: readonly RadarProposal[]
}

async function get<T>(fetcher: Fetcher, path: string): Promise<T> {
  return readJson<T>(await fetcher(`${NEXUS_API_PREFIX_ROUTE}/${path}`, { headers: { accept: 'application/json' } }))
}

/** Read saved radar, evolution and approval data with no background scans. */
export async function loadResearchRadar(fetcher: Fetcher): Promise<RadarSnapshot> {
  const [blogs, directions, versions, seeds, ideas, proposals] = await Promise.all([
    get<{ items: BlogPost[] }>(fetcher, 'proactive/blog-recommendations'),
    get<{ directions: Direction[] }>(fetcher, 'quota-center/iterative-directions'),
    get<{ versions: DomainVersion[] }>(fetcher, 'harness/versions'),
    get<{ items: DiscoveryReport[] }>(fetcher, 'discovery/seed-expansions'),
    get<{ items: DiscoveryReport[] }>(fetcher, 'discovery/idea-validations'),
    get<{ proposals: RadarProposal[] }>(fetcher, 'quota-center/proposals'),
  ])
  return {
    blogs: blogs.items,
    directions: directions.directions,
    versions: versions.versions,
    discoveries: [...seeds.items, ...ideas.items],
    proposals: proposals.proposals,
  }
}

/** Apply the user's decision to one pending research proposal. */
export async function decideRadarProposal(
  fetcher: Fetcher, proposal: RadarProposal, status: RadarDecision, note: string,
): Promise<RadarProposal> {
  const response = await fetcher(`${NEXUS_API_PREFIX_ROUTE}/quota-center/proposals/${encodeURIComponent(proposal.id)}`, {
    method: 'PATCH',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ status, expected_status: proposal.status, decision_note: note.trim(), promote_to_task: status === 'accepted' }),
  })
  return (await readJson<{ proposal: RadarProposal }>(response)).proposal
}
