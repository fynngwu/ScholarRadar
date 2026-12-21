import { Archive, ArrowDownToLine, ArrowLeft, ArrowRight, ArrowRotateRight, BookOpen, Calendar, ChevronRight, Compass, Database, FileText, Magnifier, Sparkles } from '@gravity-ui/icons'
import { Button, Card } from '@heroui/react'
import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import type { ArchiveDay, Day, Paper, Pipeline, Resource, Schedule, Statistics, Vote } from './api'
import { api, messageFor, useResource } from './api'
import { Empty, formatDate, formatNumber, formatTime, Link, PageHeader, PaperCard, Result, SectionHeading, Status, Tag } from './components'
import type { Icon, Votes } from './components'
import { go } from './navigation'

function Metric({ icon: Icon, label, count, note, tone }: { icon: Icon; label: string; count: number; note: string; tone: string }) {
  return <Card className="surface metric">
    <div className="metric-label"><span className={`metric-icon ${tone}`}><Icon aria-hidden="true" /></span>{label}</div>
    <div className="metric-count">{formatNumber(count)}</div>
    <p>{note}</p>
  </Card>
}

function ReadingProgress({ label, count, limit, tone }: { label: string; count: number; limit: number; tone: string }) {
  return <div className="reading-progress">
    <div><span>{label}</span><span><b>{count}</b> / {limit}</span></div>
    <progress aria-label={label} className={tone} value={count} max={limit || 1} />
  </div>
}

function ReadingOverview({ day }: { day: Day }) {
  const stats = day.statistics
  const knowledge = day.knowledge
  const completed = stats.completed_count || 0
  const target = (stats.selected || 0) + (stats.historical_selected || 0)
  const frontier = stats.frontier_completed ?? Math.max(0, completed - (stats.historical_selected || 0))
  const historical = stats.historical_completed ?? Math.max(0, completed - frontier)
  return <aside className="report-aside" aria-label="本期概况">
    <Card className="surface side-card">
      <div className="side-card-heading"><h2>阅读进度</h2><Status tone={target === 0 ? undefined : completed >= target ? 'good' : 'warning'}>
        {target === 0 ? '未选题' : completed >= target ? '已完成' : '待续跑'}</Status></div>
      <ReadingProgress label="前沿粗读" count={frontier} limit={stats.reading_budget?.frontier ?? 30} tone="blue" />
      <ReadingProgress label="历史粗读" count={historical} limit={stats.reading_budget?.historical ?? 20} tone="purple" />
      <div className="meter-note"><span>累计完成</span><b>{completed} / {target} 篇入选论文</b></div>
      <Link className="text-link side-link" href="/pipeline">查看流水线 <ArrowRight aria-hidden="true" /></Link>
    </Card>
    <Card className="surface side-card">
      <div className="side-card-heading"><h2>知识归纳</h2><span className="metric-icon teal"><Database aria-hidden="true" /></span></div>
      {knowledge ? <dl className="kv-list">
        <div><dt>完成精读</dt><dd>{knowledge.deep_completed ?? 0} / {knowledge.selected ?? 0}</dd></div>
        <div><dt>新增 / 更新思想</dt><dd>{knowledge.ideas_added ?? 0} / {knowledge.ideas_updated ?? 0}</dd></div>
        <div><dt>新增研究假设</dt><dd>{knowledge.inspirations_added ?? 0}</dd></div>
      </dl> : <p className="muted">本期暂无精读与知识归纳记录。</p>}
      <Link className="text-link side-link" href="/knowledge">进入知识库 <ArrowRight aria-hidden="true" /></Link>
    </Card>
  </aside>
}

function downloadReport(day: Day) {
  if (!day.report_markdown) return
  const url = URL.createObjectURL(new Blob([day.report_markdown], { type: 'text/markdown;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = `scholarradar-${day.publication_date}.md`
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function DailyReport({ day, votes }: { day: Day; votes: Votes }) {
  const [filter, setFilter] = useState<'featured' | 'frontier' | 'historical'>('featured')
  const stats = day.statistics
  const historical = day.historical_papers ?? day.papers.filter((paper) => paper.source === 'historical')
  const frontier = day.papers.filter((paper) => paper.source !== 'historical' && (paper.reading || paper.selection))
  const indexed = new Map([...day.papers, ...historical].map((paper) => [paper.paper_id, paper]))
  const featured = day.featured_paper_ids.flatMap((id) => {
    const paper = indexed.get(id)
    return paper ? [paper] : []
  })
  const display = { featured, frontier, historical }[filter]
  const total = (stats.selected || 0) + (stats.historical_selected || 0)
  return <>
    <PageHeader title="科研日报" actions={<>
      {day.report_markdown && <Button variant="outline" className="quiet-button" onPress={() => downloadReport(day)}><ArrowDownToLine aria-hidden="true" />下载日报</Button>}
      <Link className="button-link" href="/archive"><Archive aria-hidden="true" />历史归档</Link>
    </>}><span className="date-line"><Calendar aria-hidden="true" /> {formatDate(day.publication_date, true)}<span className="subtle-separator" />arXiv 发布批次</span></PageHeader>
    <div className="metrics-grid">
      <Metric icon={Magnifier} label="前沿候选" count={stats.candidates ?? 0} note="arXiv 新发布论文" tone="blue" />
      <Metric icon={FileText} label="入选论文" count={total} note={`前沿 ${stats.selected ?? 0} 篇 · 历史 ${stats.historical_selected ?? 0} 篇`} tone="purple" />
      <Metric icon={BookOpen} label="完成粗读" count={stats.completed_count ?? 0} note={`本期阅读预算 ${stats.reading_budget?.total ?? 50} 篇`} tone="teal" />
      <Metric icon={Compass} label="探索入选" count={stats.exploration ?? 0} note="跨领域候选论文" tone="amber" />
    </div>
    <div className="report-grid">
      <section aria-labelledby="paper-list-title" className="paper-stream">
        <div className="section-heading"><div><h2 id="paper-list-title">本期选读</h2><p>查看经过筛选的论文与阅读证据</p></div></div>
        <div className="segmented" aria-label="论文类别">
          {([['featured', '精选', featured.length], ['frontier', '前沿', frontier.length], ['historical', '历史', historical.length]] as const).map(([value, label, count]) =>
            <Button key={value} className="segment" size="sm" variant="ghost" aria-pressed={filter === value} onPress={() => setFilter(value)}>{label} <span>{count}</span></Button>)}
        </div>
        {display.length ? <div className="stack">
          {display.map((paper, index) => <PaperCard key={`${paper.paper_id}v${paper.version}`} paper={filter === 'historical' ? { ...paper, source: 'historical' } : paper} votes={votes} prominent={index === 0 && filter === 'featured'} />)}
        </div> : <Empty icon={BookOpen} title="本期暂无此类论文" />}
      </section>
      <ReadingOverview day={day} />
    </div>
    {!!day.manual_readings?.length && <section className="stack" aria-label="人工选读">
      <SectionHeading title="人工选读" note={`共 ${day.manual_readings.length} 篇`} />
      {day.manual_readings.map((paper) => <PaperCard key={`${paper.paper_id}v${paper.version}`} paper={paper} votes={votes} />)}
    </section>}
  </>
}

export function Daily({ date, votes }: { date: string; votes: Votes }) {
  const resource = useResource<Day>(`/daily/${encodeURIComponent(date)}`)
  if (resource.status === 404) return <>
    <PageHeader title="科研日报">按 arXiv 发布批次查看阅读结果</PageHeader>
    <Empty icon={Calendar} title={date === 'latest' ? '还没有科研日报' : '此日期暂无科研日报'}>
      <Link href={date === 'latest' ? '/pipeline' : '/archive'} className="button-link">{date === 'latest' ? '打开流水线' : '查看历史归档'}<ArrowRight aria-hidden="true" /></Link>
    </Empty>
  </>
  return <Result resource={resource}>{(day) => <DailyReport key={day.publication_date} day={day} votes={votes} />}</Result>
}

function archiveCounts(day: ArchiveDay): Statistics {
  return day.statistics ?? day
}

export function ArchivePage() {
  const resource = useResource<{ days: ArchiveDay[] }>('/archive')
  return <>
    <PageHeader title="历史归档">按发布日期回看每日选题、阅读结果和精选论文。</PageHeader>
    <Result resource={resource}>{({ days }) => days.length ? <Card className="surface archive-card">
      <div className="archive-heading"><h2>日报记录</h2><Tag>{days.length} 期</Tag></div>
      <ul className="archive-list">{days.map((day) => {
        const stats = archiveCounts(day)
        return <li key={day.publication_date}><Link className="archive-row" href={`/archive/${day.publication_date}`}>
          <span className="metric-icon blue"><Calendar aria-hidden="true" /></span>
          <span className="archive-row-date"><b>{formatDate(day.publication_date, true)}</b><span>{day.publication_date}</span></span>
          <span className="archive-row-count">{stats.completed_count ?? 0} 篇粗读 · {stats.featured_count ?? 0} 篇精选</span>
          <ChevronRight className="archive-chevron" aria-hidden="true" />
        </Link></li>
      })}</ul>
    </Card> : <Empty icon={Archive} title="暂无已归档的日报"><Link className="text-link" href="/pipeline">查看运行状态 <ArrowRight aria-hidden="true" /></Link></Empty>}</Result>
  </>
}

function searchPath(query: string, source: string, offset = 0) {
  const params = new URLSearchParams()
  if (query.trim()) params.set('q', query.trim())
  if (source !== 'all') params.set('source', source)
  if (offset) params.set('offset', String(offset))
  return `/papers${params.size ? `?${params.toString()}` : ''}`
}

export function Papers({ params, votes }: { params: URLSearchParams; votes: Votes }) {
  const query = params.get('q') ?? ''
  const sourceInput = params.get('source')
  const source = sourceInput === 'frontier' || sourceInput === 'historical' ? sourceInput : 'all'
  const offsetValue = Number(params.get('offset'))
  const offset = Number.isSafeInteger(offsetValue) && offsetValue > 0 ? offsetValue : 0
  const limit = 20
  const [draft, setDraft] = useState(query)
  const resource = useResource<{ papers: Paper[]; total: number }>(`/papers?${new URLSearchParams({ q: query, source, offset: String(offset), limit: String(limit) })}`)
  function search(event: FormEvent) {
    event.preventDefault()
    go(searchPath(draft, source))
  }
  return <>
    <PageHeader title="论文检索">搜索归档论文的标题、摘要、作者或标识符。</PageHeader>
    <Card className="surface search-panel">
      <form className="search-form" onSubmit={search} role="search" aria-label="论文检索">
        <label className="input-icon"><Magnifier aria-hidden="true" /><input type="search" maxLength={300} aria-label="论文关键词" placeholder="例如 combinatorial optimization、LNS、2612.13129" value={draft} onChange={(event) => setDraft(event.target.value)} /></label>
        <select aria-label="论文来源" value={source} onChange={(event) => go(searchPath(draft, event.target.value))}>
          <option value="all">全部来源</option><option value="frontier">前沿论文</option><option value="historical">历史论文</option>
        </select>
        <Button type="submit">搜索</Button>
      </form>
    </Card>
    <Result resource={resource}>{({ papers, total }) => <>
      <SectionHeading title={query ? '搜索结果' : '全部论文'} note={`共 ${formatNumber(total)} 篇${total && papers.length ? ` · 显示 ${offset + 1}–${offset + papers.length} 篇` : ''}`} />
      {papers.length ? <div className="stack">{papers.map((paper) => <PaperCard key={`${paper.paper_id}v${paper.version}`} paper={paper} votes={votes} />)}</div>
        : <Empty icon={Magnifier} title={offset ? '本页暂无论文' : '没有匹配的论文'}><p>{query ? '试试更短的关键词或调整论文来源。' : '可切换论文来源或查看日报。'}</p></Empty>}
      {(offset > 0 || offset + limit < total) && <div className="pagination" aria-label="搜索分页">
        <Button variant="outline" isDisabled={!offset} onPress={() => go(searchPath(query, source, Math.max(0, offset - limit)))}><ArrowLeft aria-hidden="true" />上一页</Button>
        <Button variant="outline" isDisabled={offset + limit >= total} onPress={() => go(searchPath(query, source, offset + limit))}>下一页<ArrowRight aria-hidden="true" /></Button>
      </div>}
    </>}</Result>
  </>
}

function AddPaper({ added }: { added: (paper: Paper) => void }) {
  const [reference, setReference] = useState('')
  const [pdf, setPdf] = useState<File | null>(null)
  const [depth, setDepth] = useState<'rough' | 'deep'>('rough')
  const [includeIdeas, setIncludeIdeas] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    setError('')
    setBusy(true)
    try {
      const paper = pdf
        ? await api<Paper>(`/reading/pdf?${new URLSearchParams({ title: pdf.name.replace(/\.pdf$/i, '').slice(0, 300),
            depth, include_ideas: String(includeIdeas) })}`, { method: 'POST', body: pdf, headers: { 'Content-Type': 'application/pdf' } })
        : await api<Paper>('/reading/reference', { method: 'POST', body: JSON.stringify({ reference, depth, include_ideas: includeIdeas }) })
      form.reset()
      setReference('')
      setPdf(null)
      added(paper)
    } catch (cause) {
      setError(messageFor(cause))
    } finally {
      setBusy(false)
    }
  }
  return <Card className="surface operations-card">
    <h2>主动添加论文</h2>
    <form className="form-stack" onSubmit={submit}>
      <label className="control"><span>arXiv ID、链接或 DOI</span><input maxLength={500} value={reference}
        onChange={(event) => setReference(event.target.value)} disabled={!!pdf || busy} /></label>
      <label className="control"><span>本地 PDF</span><input type="file" accept=".pdf,application/pdf"
        onChange={(event) => setPdf(event.target.files?.[0] ?? null)} disabled={busy} /></label>
      <label className="control"><span>阅读深度</span><select value={depth}
        onChange={(event) => setDepth(event.target.value === 'deep' ? 'deep' : 'rough')}>
        <option value="rough">粗读</option><option value="deep">全文精读</option>
      </select></label>
      <label><input type="checkbox" checked={includeIdeas} onChange={(event) => setIncludeIdeas(event.target.checked)} /> 精读后纳入思想归纳</label>
      {error && <p className="error-alert" role="alert">{error}</p>}
      <div><Button type="submit" isDisabled={busy || (!pdf && !reference.trim())}>{busy ? '正在添加…' : '添加到选读清单'}</Button></div>
    </form>
  </Card>
}

function ref(paper: Paper) {
  return { paper_id: paper.paper_id, version: String(paper.version) }
}

function paperKey(paper: Paper) {
  return JSON.stringify(ref(paper))
}

interface Digest {
  dates: string[]
  profile: string
  publication_date: string
  preliminary: boolean
  conference_pool: boolean
  replayed: boolean
  topics: Record<string, number>
  categories: Record<string, number>
  counts: Record<string, number>
  papers: Paper[]
  total: number
}

const views = { all: '全部论文', picks: '前沿精选', history: '顶会精选', explore: '方法迁移' }

function Reconstruction({ result }: { result: NonNullable<Paper['deep_result']> }) {
  const { analysis, source } = result
  if (!analysis) return null
  const steps = [
    ['background', '研究背景'], ['failure', '最小失效案例'], ['reasoning', '独立推演'],
    ['innovation', '推导关键创新'], ['comparison', '前序工作与创新增量'],
    ['experiments', '审查实验与其他解释'], ['hypothesis', '后续假设与证伪实验'],
  ]
  return <section>
    <h3>重新发明这篇论文</h3>
    <p>推演是事后重建。先独立解决，再展开作者方案。引文已定位，论断和创新性仍需对照原文与前序工作核实。</p>
    {result.truncated && <p>长文节选，未覆盖全部内容。</p>}
    {steps.map(([key, title], i) => <details className="paper-details" key={key} open={i < 3}>
      <summary>0{i + 1} · {title}</summary>
      <p style={{whiteSpace: 'pre-wrap'}}>{analysis[key].text || '证据不足，暂不提出结论。'}</p>
      {!!analysis[key].evidence.length && <details>
        <summary>查看原文片段（可能透露方案）</summary>
        {analysis[key].evidence.map(({page, quote}, index) => <blockquote key={index}>
        {source?.url?.startsWith('https://') ? <a href={source.url + '#page=' + page} target="_blank" rel="noreferrer">第 {page} 页 ↗</a> : <>第 {page} 页</>} · {quote}
      </blockquote>)}
      </details>}
    </details>)}
  </section>
}
const filters = { keyword: '标题、摘要或编号', topic: '主题或分类', author: '作者', institution: '机构', minimum: '最低分', maximum: '最高分' }
type ReadingAction = 'queue' | 'dequeue' | 'rough' | 'deep' | 'synthesize' | 'skip' | 'restore' | 'save' | 'unsave'

const updateResults = {
  completed: '更新完成', unchanged: '暂无新公告', pending: '公告尚未就绪',
  partial: '部分更新完成', failed: '更新失败', running: '正在检查公告',
}

export function Recommendations({ pipeline, votes, refresh, onVotes }: { pipeline: Resource<Pipeline>; votes: Votes; refresh: number; onVotes: (papers: Paper[], vote: Vote) => void }) {
  const [params, setParams] = useState(new URLSearchParams())
  const [shelf, setShelf] = useState('')
  const resource = useResource<Digest>(`/digest?${params}&revision=${refresh}`, 120000)
  const offset = Number(params.get('offset'))
  const view = params.get('view') || 'all'
  function change(key: string, value: string) {
    const next = new URLSearchParams(params)
    next.delete('offset')
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next)
  }
  function filter(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const next = new URLSearchParams(params)
    next.delete('offset')
    new FormData(event.currentTarget).forEach((value, key) => {
      if (String(value).trim()) next.set(key, String(value).trim())
      else next.delete(key)
    })
    setParams(next)
  }
  const library = useResource<{ papers: Paper[] }>('/reading', 5000)
  const schedule = useResource<Schedule>('/schedule', 30000)
  const plan = schedule.data
  const submitting = useRef(false)
  const [starting, setStarting] = useState(false)
  const [updateError, setUpdateError] = useState('')
  const job = pipeline.data
  const updating = starting || (job?.running && job.updating)
  const last = job?.last_update
  const problem = updateError || pipeline.error
  const progress = job?.stage === 'recommend' ? '正在筛选论文' : '正在检查公告'

  useEffect(() => {
    if (!submitting.current) setStarting(false)
  }, [job, pipeline.error])

  async function update() {
    if (submitting.current || starting || job?.running) return
    submitting.current = true
    setStarting(true)
    setUpdateError('')
    try {
      await api('/pipeline', { method: 'POST', body: JSON.stringify({ stage: 'update' }) })
    } catch (cause) {
      setUpdateError(messageFor(cause))
    } finally {
      submitting.current = false
      pipeline.reload()
    }
  }
  const [selected, setSelected] = useState<Record<string, Paper>>({})
  const [includeIdeas, setIncludeIdeas] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const items = Object.values(selected)
  const queued = library.data?.papers.filter(p => p.queued) ?? []
  useEffect(() => {
    if (pipeline.data && !pipeline.data.running) {
      resource.reload()
      library.reload()
      schedule.reload()
    }
  }, [pipeline.data?.finished_at])

  async function act(action: ReadingAction, papers = items, ideas = includeIdeas) {
    setBusy(true)
    setError('')
    setMessage('')
    const start = action === 'rough' || action === 'deep' || action === 'synthesize'
    try {
      await api(start ? '/pipeline' : '/reading/choices', { method: 'POST', body: JSON.stringify(start
        ? { stage: action, papers: papers.map(ref), include_ideas: action === 'synthesize' || ideas }
        : { action, papers: papers.map(ref) }) })
      setMessage(action === 'synthesize' ? '思想归纳已启动。' : start ? '选读已启动。' : '选读清单已更新。')
      if (papers === items && start) setSelected({})
      else if (!start) setSelected(current => {
        const next = { ...current }
        const field = ['queue', 'dequeue'].includes(action) ? 'queued' : ['skip', 'restore'].includes(action) ? 'skipped' : 'saved'
        for (const paper of papers) {
          const key = paperKey(paper)
          if (next[key]) next[key] = { ...next[key], [field]: ['queue', 'skip', 'save'].includes(action) }
        }
        return next
      })
      resource.reload()
      library.reload()
      pipeline.reload()
    } catch (cause) {
      setError(messageFor(cause))
    } finally {
      setBusy(false)
    }
  }

  async function rate(vote: Vote) {
    setBusy(true)
    setError('')
    setMessage('')
    try {
      await api('/feedback/batch', { method: 'PUT', body: JSON.stringify({ papers: items.map(ref), vote }) })
      onVotes(items, vote)
      setSelected({})
      setMessage('所选论文的评价已保存。')
      library.reload()
    } catch (cause) {
      setError(messageFor(cause))
    } finally {
      setBusy(false)
    }
  }

  function toggle(paper: Paper, checked: boolean) {
    const key = paperKey(paper)
    setSelected((previous) => {
      const result = { ...previous }
      if (checked) result[key] = paper
      else delete result[key]
      return result
    })
  }

  const controls = (paper: Paper) => <label className="paper-select">
    <input type="checkbox" aria-label={`选择 ${paper.title}`} checked={!!selected[paperKey(paper)]}
      onChange={(event) => toggle(paper, event.target.checked)} />
    <span>选择</span>
    {paper.saved && <Tag>已收藏</Tag>}{paper.skipped && <Tag>已跳过</Tag>}
  </label>
  function card(paper: Paper) {
    return <div key={paperKey(paper)}>
      <PaperCard paper={paper} votes={votes} controls={controls(paper)} actions={<div className="digest-actions">
        {([['queued', 'queue', 'dequeue', '加入待读', '移出待读'], ['saved', 'save', 'unsave', '收藏', '取消收藏'],
           ['skipped', 'skip', 'restore', '跳过', '恢复']] as const).map(([field, yes, no, add, remove]) =>
          <button key={field} disabled={busy} aria-pressed={!!paper[field]} onClick={() => void act(paper[field] ? no : yes, [paper])}>{paper[field] ? remove : add}</button>)}
      </div>} />
      {paper.deep_result?.ideas && <details className="surface operations-card"><summary>全文精读结果</summary>
        <Reconstruction result={paper.deep_result} />
        {!!paper.deep_result.ideas.length && <details><summary>提炼的科研思想</summary>
        {paper.deep_result.ideas.map(idea => <div key={idea.title}><h3>{idea.title}</h3><p>{idea.principle}</p>
          {idea.evidence.map(entry => <blockquote key={entry.quote}>第 {entry.page} 页 · {entry.quote}</blockquote>)}</div>)}
        </details>}
      </details>}
    </div>
  }
  function pagination(total: number) {
    return <div className="digest-nav">
      <span>{total ? `${offset + 1}–${Math.min(offset + 50, total)} / ${total}` : '0 篇'}</span>
      <button disabled={!offset} onClick={() => change('offset', String(offset - 50))}>上一页</button>
      <button disabled={offset + 50 >= total} onClick={() => { change('offset', String(offset + 50)); window.scrollTo(0, 0) }}>下一页</button>
    </div>
  }
  const data = resource.data
  const counts = data?.counts ?? {}
  return <div className="digest stack">
    <PageHeader title="每日 Digest" actions={
      <Button isDisabled={busy || starting || !job || job.running} onPress={() => void update()}>
        <ArrowRotateRight aria-hidden="true" />{updating ? '更新中…' : '立即更新论文'}
      </Button>
    }>
      <div className="digest-update" role="status">
        <strong>{problem ? '无法确认更新' : updating ? progress : last ? updateResults[last.status] : '暂无检查记录'}</strong>
        <span>最新公告 {data?.dates[0] ?? '—'}</span>
        <span>上次检查 {formatTime(last?.finished_at)}</span>
        {plan && <span>{plan.next_run_at
          ? `预计下次${plan.last?.next_retry_at ? '重试' : '更新'} ${formatTime(plan.next_run_at)}`
          : '自动更新已关闭'}</span>}
      </div>
      {(problem || (!updating && last?.detail && last.status !== 'unchanged')) &&
        <div className="update-detail">{problem || last?.detail} · <Link className="text-link" href="/pipeline">查看流水线</Link></div>}
    </PageHeader>
    <div className="digest-nav">
      <select aria-label="公告日期" value={params.get('date') || ''} onChange={e => { setShelf(''); change('date', e.target.value) }}>
        <option value="">最新 {data?.dates[0]}</option>
        {data?.dates.map(date => <option key={date}>{date}</option>)}
      </select>
      {Object.entries(views).map(([id, name]) => <button key={id} aria-pressed={!shelf && id === view}
        onClick={() => { setShelf(''); change('view', id) }}>{id === 'history' && data && !data.conference_pool ? '历史推荐' : name} {counts[id] ?? 0}</button>)}
      <button aria-pressed={shelf === 'queue'} onClick={() => setShelf('queue')}>跨期待读 {queued.length}</button>
      <button aria-pressed={shelf === 'library'} onClick={() => setShelf('library')}>选读记录</button>
    </div>
    {!shelf && <>
      {data?.replayed && <p className="muted">新版回放，选择具体日期可查看原始推荐。</p>}
      {data?.preliminary && <p className="muted">初步评分，元数据补全中。</p>}
      <form className="digest-filters" onSubmit={filter}>
        {Object.entries(filters).map(([field, label]) => <input aria-label={label} placeholder={label} key={field} name={field}
          {...(['minimum', 'maximum'].includes(field) ? { type: 'number', min: 0, max: 100, step: 'any' } : { type: 'search' })} />)}
        <select name="state" aria-label="阅读状态">
          <option value="">全部状态</option><option value="read">已读</option><option value="unread">未读</option>
          <option value="queued">待读</option><option value="saved">收藏</option><option value="skipped">跳过</option>
        </select>
        <Button size="sm" type="submit">筛选</Button>
        <button type="reset" onClick={() => { const next = new URLSearchParams(params); for (const k of [...Object.keys(filters), 'state', 'offset']) next.delete(k); setParams(next) }}>重置</button>
      </form>
      {!!Object.keys(data?.topics ?? {}).length && <details className="digest-categories">
        <summary>精选方向分布 · 多标签统计</summary><div>{Object.entries(data?.topics ?? {}).map(([name, count]) =>
          <span key={name}>{name} {count}</span>)}</div>
      </details>}
      <details className="digest-categories"><summary>学科分布 · {Object.keys(data?.categories ?? {}).length} 个主分类</summary>
        {Object.entries(data?.categories ?? {}).sort((a, b) => b[1] - a[1]).map(([name, n]) => <span key={name}>{name} {n}</span>)}
      </details>
    </>}
    {shelf === 'library' && <AddPaper added={(paper) => { toggle(paper, true); library.reload(); setMessage('已加入选读清单。') }} />}
    <div className="digest-nav">
      <span>已选 {items.length} 篇</span>
      <button onClick={() => (shelf === 'queue' ? queued : shelf ? library.data?.papers : data?.papers)?.forEach(p => toggle(p, true))}>选择当前列表</button>
      {!!items.length && <button disabled={busy} onClick={() => void act('queue')}>批量加入待读</button>}
      {!shelf && pagination(data?.total ?? 0)}
    </div>
    {!!items.length && <Card className="surface operations-card" aria-label="批量选读">
      <label><input type="checkbox" checked={includeIdeas} onChange={(event) => setIncludeIdeas(event.target.checked)} /> 精读结果纳入思想归纳</label>
      <div className="form-actions">
        <Button isDisabled={!items.length || busy || pipeline.data?.running} onPress={() => void act('rough')}>立即粗读</Button>
        <Button isDisabled={!items.length || busy || pipeline.data?.running} onPress={() => void act('deep')}>立即精读</Button>
        <Button isDisabled={busy || pipeline.data?.running || !items.some((paper) => paper.deep_result && !paper.skipped)}
          onPress={() => void act('synthesize')}>归纳所选精读</Button>
        {([['save', '收藏'], ['skip', '跳过'], ['restore', '取消跳过'], ['unsave', '取消收藏']] as const).map(([action, label]) =>
          <Button key={action} variant="outline" isDisabled={!items.length || busy} onPress={() => void act(action)}>{label}</Button>)}
        <Button variant="outline" isDisabled={!items.length || busy} onPress={() => void rate(1)}>批量点赞</Button>
        <Button variant="outline" isDisabled={!items.length || busy} onPress={() => void rate(-1)}>批量点踩</Button>
        <Button variant="ghost" isDisabled={!items.length} onPress={() => setSelected({})}>清空选择</Button>
      </div>
    </Card>}
    {message && <p className="success" role="status">{message}</p>}
    {error && <p className="error-alert" role="alert">{error}</p>}
    {shelf ? <Result resource={library}>{({ papers }) => {
      const rows = shelf === 'queue' ? queued : papers
      return rows.length ? rows.map(card) : <Empty title="清单暂无论文"><p>在每日 Digest 中选择论文加入待读。</p></Empty>
    }}</Result> : <Result resource={resource}>{({ papers, total }) => papers.length
      ? <>{papers.map(card)}{pagination(total)}</>
      : <Empty icon={Sparkles} title="暂无匹配论文"><p>可调整筛选条件或切换日期。</p></Empty>}</Result>}
  </div>
}
