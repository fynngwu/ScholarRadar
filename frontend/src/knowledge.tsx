import { ArrowRight, ArrowUpRightFromSquare, Database, Magnifier, Sparkles } from '@gravity-ui/icons'
import { Button, Card } from '@heroui/react'
import { useState } from 'react'
import type { FormEvent } from 'react'
import type { Application, Idea, IdeaCatalog, IdeaDetail, Inspiration, Neighborhood, ProblemResult } from './api'
import { api, messageFor, useResource } from './api'
import { Empty, External, FieldText, formatDate, Link, PageHeader, Result, Tag } from './components'
import { LocalGraph, relationLabels } from './knowledge-graph'
import { go } from './navigation'

const views = [['cards', '思想周期表'], ['tree', '知识树'], ['graph', '思想关系图'], ['problem', '问题检索']] as const

function locationFor(params: URLSearchParams, values: Record<string, string>) {
  const copy = new URLSearchParams(params)
  Object.entries(values).forEach(([key, value]) => value ? copy.set(key, value) : copy.delete(key))
  return `/knowledge${copy.size ? '?' + copy.toString() : ''}`
}

function ideaLocation(id: string) {
  return locationFor(new URLSearchParams(), { idea: id })
}

function ApplicationCard({ item }: { item: Application }) {
  return <article className="knowledge-application">
    <h4>{item.url ? <External href={item.url} className="text-link">{item.title} <ArrowUpRightFromSquare aria-hidden="true" /></External> : item.title}</h4>
    <p className="muted">{item.paper_id} · {item.version === 'openalex' ? 'OpenAlex 归档版本' : `版本 ${item.version}`}</p>
    <dl>
      <FieldText name="具体问题" value={item.problem} /><FieldText name="思想应用" value={item.method} />
      <FieldText name="成立条件" value={item.conditions} />
      <FieldText name="论文报告的效果" value={item.effect || '已有证据支持方法，效果尚未核实。'} />
    </dl>
    <details>
      <summary>原文证据（{item.evidence.length}）</summary>
      {item.evidence.map((entry) => <figure key={entry.id} className="evidence">
        <blockquote>{entry.quote}</blockquote>
        <figcaption>{entry.url ? <External href={`${entry.url.split('#')[0]}#page=${entry.page}`}>PDF 第 {entry.page} 页</External>
          : `PDF 第 ${entry.page} 页`}{entry.id === item.effect_evidence_id ? ' · 效果证据' : ''}</figcaption>
      </figure>)}
    </details>
  </article>
}

function ApplicationDetails({ id, back }: { id: string; back: string }) {
  const resource = useResource<Application>(`/knowledge/applications/${encodeURIComponent(id)}`)
  return <Card className="surface knowledge-details">
    <div className="knowledge-detail-heading"><h2>论文应用</h2><Link href={back}>关闭</Link></div>
    <Result resource={resource}>{(item) => <>
      <ApplicationCard item={item} />
      <div className="idea-links">{(item.ideas ?? []).map((idea) =>
        <Link key={idea.id} href={ideaLocation(idea.id)}>{idea.name}</Link>)}</div>
    </>}</Result>
  </Card>
}

function IdeaDetails({ id, params }: { id: string; params: URLSearchParams }) {
  const offset = Number(params.get('apps')) || 0
  const resource = useResource<IdeaDetail | { successors: Idea[] }>(`/knowledge/${encodeURIComponent(id)}?offset=${offset}`)
  const related = (node: string) => locationFor(params, { idea: node, apps: '', application: '' })
  return <Card className="surface knowledge-details">
    <div className="knowledge-detail-heading"><h2>思想详情</h2><Link href={related('')}>关闭</Link></div>
    <Result resource={resource}>{(item) => 'successors' in item ? <>
      <h3>该条目已归纳到以下思想</h3>
      <div className="idea-links">{item.successors.map((node) => <Link key={node.id} href={related(node.id)}>{node.name}</Link>)}</div>
    </> : <>
      <div className="idea-heading"><h3>{item.name}</h3><span>{item.english}</span><Tag>L{item.level}</Tag></div>
      <div className="tag-row">{item.domains.map((name) => <Tag key={name}>{name}</Tag>)}</div>
      <dl>
        <FieldText name="基础定义" value={item.definition} />
        <FieldText name="所解问题" value={item.problem} />
        <FieldText name="适用条件" value={item.conditions} /><FieldText name="局限" value={item.limitations} />
        <FieldText name="同义词" value={item.aliases} />
      </dl>
      {!!item.links.length && <div className="knowledge-relationships">
        {item.links.map(({ idea, relation, outgoing }) =>
          <Link key={`${idea.id}:${relation}:${outgoing}`} href={related(idea.id)}>
            <span>{relation === 'complements' ? '↔' : outgoing ? '→' : '←'} {relationLabels[relation]}</span>{idea.name}
          </Link>)}
      </div>}
      <div className="idea-links">
        <Link href={locationFor(params, { view: 'tree' })}>查看知识树</Link>
        <Link href={locationFor(params, { view: 'graph' })}>探索局部图</Link>
      </div>
      <h3 className="knowledge-app-heading">论文应用 <span>{item.applications_total}</span></h3>
      {item.applications.length ? item.applications.map((app) => <ApplicationCard key={app.id} item={app} />)
        : <p className="muted">暂无直接应用。可沿组成与上下位关系查看证据。</p>}
      {item.applications_total > 20 && <div className="idea-links">
        {offset > 0 && <Link href={locationFor(params, { apps: String(Math.max(0, offset - 20)) })}>上一页应用</Link>}
        {offset + item.applications.length < item.applications_total &&
          <Link href={locationFor(params, { apps: String(offset + item.applications.length) })}>下一页应用</Link>}
      </div>}
    </>}</Result>
  </Card>
}

function groupIdeas(ideas: Idea[]) {
  const groups = new Map<string, Idea[]>()
  for (const idea of ideas) {
    const members = groups.get(idea.group) ?? []
    members.push(idea)
    groups.set(idea.group, members)
  }
  return groups
}

function PeriodicTable({ ideas, params }: { ideas: Idea[]; params: URLSearchParams }) {
  const groups = groupIdeas(ideas)
  return <div className="periodic-table" aria-label="科研思想周期表">
    {[...groups.entries()].map(([group, nodes]) => <section key={group} className="periodic-group">
      <h2>{group}</h2>
      <div className="periodic-cells">{nodes.map((idea) => <Link key={idea.id}
        href={locationFor(params, { idea: idea.id, apps: '', application: '' })}
        className={`periodic-cell level-${idea.level} ${params.get('idea') === idea.id ? 'current-idea' : ''}`}
        aria-current={params.get('idea') === idea.id ? 'true' : undefined}>
        <strong>{idea.name}</strong>{idea.paper_count > 0 && <small>{idea.paper_count} 篇</small>}
      </Link>)}</div>
    </section>)}
  </div>
}

function KnowledgeTree({ params }: { params: URLSearchParams }) {
  const resource = useResource<{ ideas: Idea[]; relations: Neighborhood['relations'] }>(
    `/knowledge/tree?${new URLSearchParams({ domain: params.get('domain') ?? '' })}`,
  )
  return <Result resource={resource}>{({ ideas, relations }) => {
    const children = new Map<string, Idea[]>()
    const nodes = new Map(ideas.map((idea) => [idea.id, idea]))
    const hasParent = new Set<string>()
    for (const [child, parent] of relations) {
      hasParent.add(child)
      children.set(parent, [...children.get(parent) ?? [], nodes.get(child)!])
    }
    function branch(idea: Idea, expand = false) {
      const link = <Link href={locationFor(params, { idea: idea.id, apps: '', application: '' })}>{idea.name}</Link>
      const below = children.get(idea.id)
      return <li key={idea.id}>{below?.length ? <details open={expand || undefined}>
        <summary>{link}</summary><ul>{below.map((item) => branch(item))}</ul>
      </details> : link}</li>
    }
    const roots = groupIdeas(ideas.filter((idea) => !hasParent.has(idea.id)))
    return ideas.length ? <div className="knowledge-tree">{[...roots.entries()].map(([group, items]) =>
      <section key={group}><h2>{group}</h2><ul>{items.map((item) => branch(item, true))}</ul></section>)}</div>
      : <Empty icon={Database} title="该领域暂无思想" />
  }}</Result>
}

function GraphView({ idea, params }: { idea: string; params: URLSearchParams }) {
  const [relation, setRelation] = useState('')
  const query = relation ? `?${new URLSearchParams({ relation })}` : ''
  const resource = useResource<Neighborhood>(`/knowledge/${encodeURIComponent(idea)}/graph${query}`)
  return <div className="knowledge-network">
    <label className="control"><span>关系类型</span><select value={relation} onChange={(event) => setRelation(event.target.value)}>
      <option value="">全部关系</option>
      {Object.entries(relationLabels).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
    </select></label>
    <Result resource={resource}>{(graph) => <LocalGraph key={`${idea}:${relation}`} graph={graph}
      onSelect={(id) => go(locationFor(params, id.startsWith('a-') ? { application: id } : { idea: id, application: '', apps: '' }))} />}</Result>
  </div>
}

function ProblemView() {
  const [question, setQuestion] = useState('')
  const [result, setResult] = useState<ProblemResult>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function search(event: FormEvent) {
    event.preventDefault()
    if (question.trim().length < 2 || busy) return
    setBusy(true)
    setError('')
    setResult(undefined)
    try {
      setResult(await api<ProblemResult>('/knowledge/problem', {
        method: 'POST', body: JSON.stringify({ question: question.trim() }),
      }))
    } catch (cause) {
      setError(messageFor(cause))
    } finally {
      setBusy(false)
    }
  }
  return <div className="stack">
    <Card className="surface knowledge-details">
      <form className="form-stack" onSubmit={(event) => void search(event)}>
        <label className="control"><span>你正在研究的问题</span><textarea value={question}
          onChange={(event) => setQuestion(event.target.value)} maxLength={800} rows={3}
          placeholder="例如：怎样让同一个搜索模型适应尺寸不同的优化实例？" required /></label>
        <div><Button type="submit" isDisabled={busy || question.trim().length < 2}>
          {busy ? '正在检索与归纳…' : '检索思想与证据'}</Button></div>
      </form>
      {error && <p className="error-alert" role="alert">{error}</p>}
    </Card>
    {result && <>
      <Card className="surface knowledge-details">
        <h2>已有研究证据</h2>
        {!result.evidence.ideas.length && <p className="muted">知识库暂未找到相关思想或证据。</p>}
        <div className="idea-links">{result.evidence.ideas.map((item) =>
          <Link key={item.id} href={ideaLocation(item.id)} title={item.definition}>{item.name}</Link>)}</div>
        {result.evidence.applications.map((app) => <ApplicationCard key={app.id} item={app} />)}
      </Card>
      <Card className="surface knowledge-details">
        <h2>待验证的迁移假设</h2>
        {result.status === 'pending' ? <p className="muted">归纳未完成，可提交相同问题继续。</p>
          : !result.hypotheses.length && <p className="muted">暂无有充分依据的迁移假设。</p>}
        {result.hypotheses.map((hypothesis) => <article key={hypothesis.suggestion} className="knowledge-application">
          <p>{hypothesis.suggestion}</p><dl><FieldText name="验证实验" value={hypothesis.experiment} /></dl>
          <div className="idea-links">{hypothesis.application_ids.map((app) =>
            <Link key={app} href={locationFor(new URLSearchParams(), { application: app })}>
              {result.evidence.applications.find((item) => item.id === app)?.title ?? app}</Link>)}</div>
        </article>)}
      </Card>
    </>}
  </div>
}

export function Knowledge({ params }: { params: URLSearchParams }) {
  const view = views.some(([key]) => key === params.get('view')) ? params.get('view') : 'cards'
  const query = params.get('q') ?? ''
  const domain = params.get('domain') ?? ''
  const level = params.get('level') ?? ''
  const offset = Number(params.get('offset')) || 0
  const [draft, setDraft] = useState(query)
  const filter = new URLSearchParams({ q: query, domain, offset: String(offset) })
  if (level) filter.set('level', level)
  const resource = useResource<IdeaCatalog>(`/knowledge?${filter}`)
  const selected = params.get('idea') || ''
  const application = params.get('application') || ''
  return <>
    <PageHeader title="科研思想周期表" />
    <nav className="knowledge-tabs" aria-label="知识库视图">{views.map(([key, name]) => <Link key={key}
      aria-current={view === key ? 'page' : undefined} href={locationFor(params, { view: key === 'cards' ? '' : key, application: '' })}>
      {name}</Link>)}</nav>
    {view === 'problem' ? <ProblemView /> : <Result resource={resource}>{({ ideas, domains, total }) => <>
      <form className="knowledge-filter" role="search" onSubmit={(event) => {
        event.preventDefault()
        go(locationFor(params, { q: draft.trim(), offset: '' }))
      }}>
        {view !== 'tree' && <><label className="input-icon"><Magnifier aria-hidden="true" />
          <input type="search" value={draft} maxLength={300} aria-label="搜索思想" placeholder="搜索思想或同义词"
            onChange={(event) => setDraft(event.target.value)} /></label><Button type="submit" variant="outline">搜索</Button></>}
        <label className="control"><span>领域</span><select value={domain} onChange={(event) =>
          go(locationFor(params, { domain: event.target.value, offset: '' }))}>
          <option value="">全部领域</option>{domains.map((name) => <option key={name}>{name}</option>)}
        </select></label>
        {view === 'cards' && <label className="control"><span>层级</span><select value={level} onChange={(event) =>
          go(locationFor(params, { level: event.target.value, offset: '' }))}>
          <option value="">全部层级</option><option value="0">L0 · 基础思想</option>
          <option value="1">L1 · 核心概念</option><option value="2">L2 · 组合方法</option>
        </select></label>}
        {view === 'graph' && <label className="control"><span>中心思想</span><select value={selected || ideas[0]?.id || ''}
          onChange={(event) => go(locationFor(params, { idea: event.target.value, application: '' }))}>
          {selected && !ideas.some((item) => item.id === selected) && <option value={selected}>当前思想</option>}
          {ideas.map((idea) => <option key={idea.id} value={idea.id}>{idea.name}</option>)}
        </select></label>}
      </form>
      <div className={selected || application ? 'knowledge-layout with-detail' : 'knowledge-layout'}>
        <div className="knowledge-browse">
          {view === 'tree' ? <KnowledgeTree params={params} /> :
            view === 'graph' && (selected || ideas.length) ? <GraphView key={selected || ideas[0].id}
              idea={selected || ideas[0].id} params={params} /> :
            ideas.length ? <PeriodicTable ideas={ideas} params={params} /> :
            <Empty icon={Database} title="暂无匹配思想" />}
          {view !== 'tree' && total > 100 && <div className="idea-links">
            {offset > 0 && <Link href={locationFor(params, { offset: String(Math.max(0, offset - 100)) })}>上一页</Link>}
            {offset + ideas.length < total && <Link href={locationFor(params, { offset: String(offset + 100) })}>下一页</Link>}
          </div>}
        </div>
        {application ? <ApplicationDetails id={application} back={locationFor(params, { application: '' })} /> :
          selected && <IdeaDetails id={selected} params={params} />}
      </div>
    </>}</Result>}
  </>
}

export function Inspirations() {
  const resource = useResource<{ inspirations: Inspiration[] }>('/inspirations')
  return <>
    <PageHeader title="科研灵感">查看由思想关联与跨领域迁移产生的研究假设及其验证方案。</PageHeader>
    <Result resource={resource}>{({ inspirations }) => inspirations.length ? <div className="stack">
      {inspirations.map((inspiration) => <Card role="article" className="surface idea-card" key={inspiration.id}>
        <div className="entry-meta"><Tag tone="green">待验证假设</Tag>{inspiration.publication_date && <time dateTime={inspiration.publication_date}>{formatDate(inspiration.publication_date)}</time>}</div>
        <h3>{inspiration.title}</h3><p>{inspiration.hypothesis}</p>
        <dl>
          <FieldText name="实验设计" value={inspiration.design} /><FieldText name="对照基线" value={inspiration.baseline} />
          <FieldText name="评价指标" value={inspiration.metric} /><FieldText name="证伪条件" value={inspiration.falsification} />
        </dl>
        {!!inspiration.ideas.length && <div className="idea-links">支撑思想 {inspiration.ideas.map((idea) =>
          <Link key={idea.id} href={ideaLocation(idea.id)}>{idea.name}</Link>)}</div>}
      </Card>)}
    </div> : <Empty icon={Sparkles} title="暂无待验证的研究假设"><Link href="/knowledge" className="text-link">浏览科研知识库 <ArrowRight aria-hidden="true" /></Link></Empty>}</Result>
  </>
}
