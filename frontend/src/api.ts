import { useEffect, useState } from 'react'

export type Vote = -1 | 0 | 1
export type PaperSource = 'frontier' | 'historical'

interface Institution {
  name: string
  ror?: string | null
  confidence?: 'verified' | 'contemporaneous' | 'recent'
}

interface Publication {
  venue: string
  year: number
  status: 'accepted' | 'published' | 'withdrawn' | 'rejected'
  track: string
  presentation?: string
  evidence_url: string
  checked_at: string
}

export interface Paper {
  paper_id: string
  version: string
  title: string
  abstract: string
  authors?: ({ name: string; affiliations?: string[]; institutions?: Institution[] } | string)[]
  institutions?: Institution[]
  predecessors?: { title: string; url: string }[]
  submitted_at?: string | null
  published_at?: string | null
  primary_category?: string
  matched_topics?: string[]
  matched_mechanisms?: string[]
  source?: PaperSource
  url?: string
  reading_status?: string
  selection?: string | null
  score?: number
  publication_date?: string
  match?: 'direct' | 'problem' | 'transfer'
  reason?: string
  publication?: Publication
  events?: Publication[]
  queued?: boolean
  is_read?: boolean
  vote?: Vote
  skipped?: boolean
  saved?: boolean
  depth?: 'rough' | 'deep'
  include_ideas?: boolean
  deep_run?: string
  deep_result?: {
    analysis?: Record<string, { text: string; evidence: {page: number; quote: string}[] }>
    source?: {url: string; pdf_sha256: string}
    truncated?: boolean
    ideas: { title: string; principle: string; evidence: Evidence[] }[] } | null
  reading?: {
    result?: { summary?: string; mechanism?: string; motivation?: string; claim?: string; limitations?: string[]; evidence?: string[] }
  } | null
}

export interface Statistics {
  reading_budget?: { total: number; frontier: number; historical: number }
  candidates?: number
  selected?: number
  historical_selected?: number
  exploration?: number
  completed_count?: number
  frontier_completed?: number
  historical_completed?: number
  featured_count?: number
  coverage?: number
  pending_paper_ids?: string[]
}

export interface ArchiveDay extends Statistics {
  publication_date: string
  statistics?: Statistics
}

export interface KnowledgeSummary {
  status: string
  selected: number
  deep_completed: number
  ideas_added: number
  ideas_updated: number
  inspirations_added: number
  pending_paper_ids?: string[]
  errors?: string[]
}

export interface Day extends ArchiveDay {
  statistics: Statistics
  featured_paper_ids: string[]
  papers: Paper[]
  historical_papers?: Paper[]
  report_markdown?: string
  analysis_configuration?: { model: string; reasoning_effort: string; harness: string }
  knowledge?: KnowledgeSummary
  manual_readings?: Paper[]
}

export interface Evidence {
  paper_id: string
  version: string
  title: string
  url?: string
  page?: number | string | null
  quote: string
}

export interface Idea {
  id: string
  name: string
  english: string
  group: string
  level: number
  domains: string[]
  paper_count: number
}

export type IdeaRelation = 'is_a' | 'composed_of' | 'depends_on' | 'derived_from' | 'complements' | 'applied_in'
export interface Application {
  id: string
  paper_id: string
  version: string
  title: string
  url?: string
  problem: string
  method: string
  conditions: string[]
  effect: string
  effect_evidence_id: string | null
  ideas?: Pick<Idea, 'id' | 'name'>[]
  evidence: (Evidence & { id: string })[]
  idea_ids: string[]
}

export interface IdeaDetail extends Idea {
  definition: string
  problem: string
  aliases: string[]
  conditions: string[]
  limitations: string[]
  links: { idea: Idea; relation: IdeaRelation; outgoing: boolean }[]
  applications: Application[]
  applications_total: number
}

export interface IdeaCatalog {
  ideas: Idea[]
  domains: string[]
  total: number
}

export interface Neighborhood {
  ideas: Pick<Idea, 'id' | 'name' | 'level'>[]
  relations: [string, string, IdeaRelation][]
}

export interface ProblemResult {
  status: 'completed' | 'pending' | 'insufficient'
  evidence: { ideas: Pick<IdeaDetail, 'id' | 'name' | 'definition'>[]; applications: Application[] }
  hypotheses: { idea_ids: string[]; application_ids: string[]; suggestion: string; experiment: string }[]
}

export interface Inspiration {
  id: string
  title: string
  hypothesis: string
  idea_ids: string[]
  ideas: Pick<Idea, 'id' | 'name'>[]
  design: string | string[]
  baseline: string | string[]
  metric: string | string[]
  falsification: string | string[]
  publication_date?: string
}

export interface Settings {
  frontier_budget: number
  historical_budget: number
  interests: Record<string, number>
}

export interface Schedule {
  next_run_at: string | null
  enabled: boolean
  time: string
  mode: 'auto' | 'manual'
  last_recommendation?: string | null
  last?: { slot: string; status: string; finished_at?: string; error?: string; next_retry_at?: string } | null
}

export interface Pipeline {
  updating?: boolean
  last_update?: {
    status: 'completed' | 'unchanged' | 'partial' | 'failed' | 'pending' | 'running'
    finished_at?: string
    detail?: string
  }
  running: boolean
  status: string
  stage?: string
  started_at?: string
  finished_at?: string
  publication_date?: string
  error?: string
  summary?: {
    chosen?: number
    completed?: number
    knowledge_review?: { period: string; noop?: boolean; ideas_added?: number; ideas_superseded?: number; inspirations_added?: number }
    warnings?: string[]
    usage?: { sessions: number; input_tokens?: number; cached_input_tokens?: number; output_tokens?: number }
  }
}

interface RequestState<T> {
  data: T | null
  error: string
  status: number
  loading: boolean
}

class RequestError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const headers = new Headers(options?.headers)
  headers.set('Accept', 'application/json')
  if (options?.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  const response = await fetch(`/api${path}`, { ...options, headers })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    const detail = body?.detail
    const message = Array.isArray(detail)
      ? detail.map((entry) => entry.msg).join('；')
      : typeof detail === 'string' ? detail : `请求失败（HTTP ${response.status}）`
    throw new RequestError(response.status, message)
  }
  return response.json() as Promise<T>
}

export function messageFor(error: unknown) {
  return error instanceof Error ? error.message : '操作失败，请重试。'
}

export function useResource<T>(path: string, interval = 0) {
  const [version, setVersion] = useState(0)
  const [state, setState] = useState<RequestState<T> & { path: string }>({
    path, data: null, error: '', status: 0, loading: true,
  })

  useEffect(() => {
    const controller = new AbortController()
    let current = true
    let timer: number | undefined
    async function load() {
      try {
        const data = await api<T>(path, { signal: controller.signal })
        if (current) setState({ path, data, error: '', status: 200, loading: false })
      } catch (error) {
        if (current) setState({
          path, data: null, error: messageFor(error), loading: false,
          status: error instanceof RequestError ? error.status : 0,
        })
      } finally {
        if (current && interval) timer = window.setTimeout(load, interval)
      }
    }
    void load()
    return () => {
      current = false
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [path, interval, version])

  const visible = state.path === path ? state : { data: null, error: '', status: 0, loading: true }
  return { ...visible, reload: () => setVersion((value) => value + 1) }
}

export type Resource<T> = ReturnType<typeof useResource<T>>
