import { Button, Card, Chip, Spinner } from '@heroui/react'
import { ArrowUpRightFromSquare, CircleExclamation, FileText, ThumbsDown, ThumbsUp } from '@gravity-ui/icons'
import type { ComponentProps, ComponentType, MouseEvent, ReactNode, SVGProps } from 'react'
import type { Paper, Resource, Vote } from './api'
import { go } from './navigation'

export type Icon = ComponentType<SVGProps<SVGSVGElement>>
export type Votes = { values: Record<string, Vote>; pending: string[]; update: (paper: Paper, vote: Vote) => void }

export function Link({ href, children, onClick, ...props }: ComponentProps<'a'> & { href: string }) {
  function navigate(event: MouseEvent<HTMLAnchorElement>) {
    onClick?.(event)
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    go(href)
  }
  return <a href={href} onClick={navigate} {...props}>{children}</a>
}

export function External({ href, children, ...props }: ComponentProps<'a'>) {
  if (!href || !/^https?:\/\//i.test(href)) return null
  return <a href={href} target="_blank" rel="noopener noreferrer" {...props}>{children}</a>
}

export function PageHeader({ title, children, actions }: { title: string; children?: ReactNode; actions?: ReactNode }) {
  return <div className="page-heading">
    <div><h1>{title}</h1>{children && <div className="page-description">{children}</div>}</div>
    {actions && <div className="heading-actions">{actions}</div>}
  </div>
}

export function SectionHeading({ title, note, children }: { title: string; note?: string; children?: ReactNode }) {
  return <div className="section-heading">
    <div><h2>{title}</h2>{note && <p>{note}</p>}</div>
    {children}
  </div>
}

export function Empty({ icon: Symbol = FileText, title, children }: { icon?: Icon; title: string; children?: ReactNode }) {
  return <Card className="surface empty-state">
    <span className="empty-icon"><Symbol aria-hidden="true" /></span>
    <h2>{title}</h2>
    {children && <div>{children}</div>}
  </Card>
}

export function Result<T>({ resource, children }: { resource: Resource<T>; children: (data: T) => ReactNode }) {
  if (resource.loading) return <div className="loading" role="status"><Spinner size="sm" />正在加载</div>
  if (resource.error || resource.data === null) {
    return <Empty icon={CircleExclamation} title="加载未完成">
      <p role="alert">{resource.error || '服务暂时没有返回数据。'}</p>
      <Button variant="secondary" onPress={resource.reload}>重试</Button>
    </Empty>
  }
  return children(resource.data)
}

export function Status({ tone, children }: { tone?: 'good' | 'warning' | 'bad' | 'active'; children: ReactNode }) {
  return <span className={`status ${tone || 'neutral'}`}><i aria-hidden="true" />{children}</span>
}

export function Tag({ children, tone }: { children: ReactNode; tone?: 'accent' | 'green' | 'purple' }) {
  return <Chip size="sm" className={`tag ${tone || ''}`}><Chip.Label>{children}</Chip.Label></Chip>
}

export function formatNumber(value: number) {
  return new Intl.NumberFormat('zh-CN').format(value)
}

export function formatDate(value?: string, weekday = false) {
  if (!value) return '—'
  const date = new Date(value.length === 10 ? `${value}T00:00:00+08:00` : value)
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: 'long', day: 'numeric',
    ...(weekday ? { weekday: 'short' } : {}),
  }).format(date)
}

export function formatTime(value?: string) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'short',
  }).format(date)
}

export function FieldText({ name, value }: { name: string; value?: string | string[] | null }) {
  if (!value || !value.length) return null
  return <div className="field-text"><dt>{name}</dt><dd>{Array.isArray(value)
    ? <ul>{value.map((item) => <li key={item}>{item}</li>)}</ul>
    : value}</dd></div>
}

export function PaperCard({ paper, votes, prominent = false, controls, actions }: { paper: Paper; votes: Votes; prominent?: boolean; controls?: ReactNode; actions?: ReactNode }) {
  const vote = votes.values[paper.paper_id] ?? paper.vote ?? 0
  const busy = votes.pending.includes(paper.paper_id)
  const reading = paper.reading?.result
  const authors = paper.authors?.map((author) => typeof author === 'string' ? author : author.name).filter(Boolean) || []
  const authorLine = authors.length > 4 ? `${authors.slice(0, 4).join('、')} 等 ${authors.length} 位作者` : authors.join('、')
  const source = paper.source ?? (paper.version === 'openalex' ? 'historical' : 'frontier')
  const date = (source === 'historical' ? paper.published_at : paper.submitted_at)?.slice(0, 10)
  const affiliations = (paper.authors ?? []).flatMap((author) => {
    if (typeof author === 'string') return []
    return author.institutions?.length ? author.institutions.map(i => i.name) : author.affiliations ?? []
  })
  const direct = (paper.institutions ?? []).filter(i => !i.confidence || i.confidence === 'verified')
  const institutions = new Set([...direct.map(i => i.name), ...affiliations].filter(Boolean))
  const reference = paper.url || (/^(\d{4}\.\d{4,5}|[a-z.-]+\/\d{7})$/.test(paper.paper_id) ? `https://arxiv.org/abs/${paper.paper_id}v${paper.version}` : '')
  return <Card role="article" className={`surface paper-card ${prominent ? 'paper-card-prominent' : ''}`}>
    <div className="paper-meta">
      {controls}
      {controls && paper.score != null && <strong className="digest-score">{Math.max(0, Math.min(100, paper.score * 100)).toFixed(2)} 分</strong>}
      {controls && paper.is_read && <Tag tone="green">已读</Tag>}
      <Tag tone={source === 'historical' ? 'purple' : 'accent'}>{source === 'historical' ? paper.publication ? '顶会' : '历史' : '前沿'}</Tag>
      {paper.primary_category && <Tag>{paper.primary_category}</Tag>}
      {paper.selection?.startsWith('exploration') && <Tag tone="green">探索</Tag>}
      <span className="paper-date">{date
        ? <>{source === 'historical' ? '会议或出版' : '首次提交'} <time dateTime={date}>{formatDate(date)}</time></>
        : '日期未知'}</span>
      {controls && paper.publication_date && <span className="paper-date">收录 {paper.publication_date}</span>}
      <span className="paper-id" title={paper.paper_id}>{paper.paper_id}{source === 'frontier' ? `v${paper.version}` : ''}</span>
    </div>
    <h3>{reference ? <External href={reference}>{paper.title}</External> : paper.title}</h3>
    <div className="paper-institutions">
      {institutions.size ? [...institutions].join('、') : '机构未知'}
    </div>
    <div className="paper-authors">{authorLine || '作者未知'}</div>
    {!controls && <p className="paper-summary">{reading?.summary || paper.abstract}</p>}
    {paper.match && <p><strong>{{direct: '直接相关', problem: '问题相关', transfer: '方法迁移'}[paper.match]}</strong> · {paper.reason}</p>}
    {paper.publication ? <details className="paper-details">
      <summary>{paper.publication.venue} {paper.publication.year} · {paper.publication.track} · {paper.publication.presentation} · {paper.publication.status === 'published' ? '正式发表' : '已录用'}</summary>
      {paper.events?.map(e => <p key={e.evidence_url + e.status}><External href={e.evidence_url}>
        {e.venue} {e.year} · {{accepted: '已录用', published: '正式发表', withdrawn: '撤稿', rejected: '拒稿'}[e.status]}</External> · 核验于 {e.checked_at}</p>)}
    </details> : source === 'frontier' && <small>arXiv 预印本 · 发表状态待核实</small>}
    {!!paper.predecessors?.length && <details className="paper-details">
      <summary>已引用的相关论文 · 继承关系待核实</summary>
      {paper.predecessors.map(p => <p key={p.url}><External href={p.url}>{p.title}</External></p>)}
    </details>}
    {(paper.matched_topics?.length || paper.matched_mechanisms?.length) ? <div className="tag-row">
      {[...new Set([...(paper.matched_topics || []), ...(paper.matched_mechanisms || [])])].slice(0, 5).map((topic) => <Tag key={topic}>{topic}</Tag>)}
    </div> : null}
    <details className="paper-details">
      <summary>{reading ? '阅读笔记与摘要' : '查看完整摘要'}</summary>
      <dl><FieldText name="研究动机" value={reading?.motivation} /><FieldText name="核心贡献" value={reading?.summary} /><FieldText name="核心机制" value={reading?.mechanism} /><FieldText name="摘要" value={paper.abstract} /><FieldText name="作者声称（待核实）" value={reading?.claim} /><FieldText name="局限" value={reading?.limitations} /></dl>
      {reading?.evidence?.map((quote) => <blockquote key={quote}>{quote}</blockquote>)}
    </details>
    <div className="paper-actions">
      <div className="vote-group" aria-label="论文反馈">
        <Button size="sm" className="vote-button" variant={vote === 1 ? 'secondary' : 'ghost'} isIconOnly
          aria-label="点赞" aria-pressed={vote === 1} isDisabled={busy} onPress={() => votes.update(paper, vote === 1 ? 0 : 1)}><ThumbsUp aria-hidden="true" /></Button>
        <Button size="sm" className="vote-button" variant={vote === -1 ? 'secondary' : 'ghost'} isIconOnly
          aria-label="点踩" aria-pressed={vote === -1} isDisabled={busy} onPress={() => votes.update(paper, vote === -1 ? 0 : -1)}><ThumbsDown aria-hidden="true" /></Button>
      </div>
      {actions}
      <External href={reference} className="text-link">论文原文 <ArrowUpRightFromSquare aria-hidden="true" /></External>
    </div>
  </Card>
}
