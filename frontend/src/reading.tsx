import { Archive, ArrowDownToLine, ArrowLeft, ArrowRight, BookOpen, Calendar, ChevronRight, Compass, Database, FileText, Magnifier, Sparkles } from '@gravity-ui/icons'
import { Button, Card } from '@heroui/react'
import { useState } from 'react'
import type { FormEvent } from 'react'
import type { ArchiveDay, Day, Paper, Statistics } from './api'
import { useResource } from './api'
import { Empty, formatDate, formatNumber, Link, PageHeader, PaperCard, Result, SectionHeading, Status, Tag } from './components'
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

export function Recommendations({ votes, refresh }: { votes: Votes; refresh: number }) {
  const resource = useResource<{ status: string; papers: Paper[] }>(`/recommendations${refresh ? `?revision=${refresh}` : ''}`)
  return <>
    <PageHeader title="个性化推荐">使用论文向量和阅读反馈为你排序。</PageHeader>
    <Result resource={resource}>{({ status, papers }) => <>
      <Card className="surface recommendation-note">
        <div className="metric-icon purple"><Sparkles aria-hidden="true" /></div>
        <div><h2>{status === 'personalized' ? '个性化模型已启用' : '当前按默认优先级推荐'}</h2>
          <p>{status === 'personalized' ? '对论文点赞或点踩，更新后续推荐。' : '在已有向量的论文中评价至少两篇（含至少一篇点赞），即可开始学习你的偏好。'}</p></div>
      </Card>
      {papers.length ? <div className="stack">{papers.map((paper) => <PaperCard key={`${paper.paper_id}v${paper.version}`} paper={paper} votes={votes} />)}</div>
        : <Empty icon={Sparkles} title="暂无可推荐的论文"><Link className="text-link" href="/papers">浏览论文 <ArrowRight aria-hidden="true" /></Link></Empty>}
    </>}</Result>
  </>
}
