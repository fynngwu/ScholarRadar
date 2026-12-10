import { ArrowRight, ArrowUpRightFromSquare, Database, Magnifier, Sparkles } from '@gravity-ui/icons'
import { Button, Card } from '@heroui/react'
import { useState } from 'react'
import type { FormEvent } from 'react'
import type { Idea, Inspiration } from './api'
import { useResource } from './api'
import { Empty, External, FieldText, formatDate, Link, PageHeader, Result, SectionHeading, Tag } from './components'
import { go } from './navigation'

function ideaLocation(id: string) {
  return `/knowledge?idea=${encodeURIComponent(id)}`
}

function IdeaCard({ idea, selected, ideas }: { idea: Idea; selected: boolean; ideas: Map<string, string> }) {
  return <Card role="article" className={`surface idea-card ${selected ? 'selected-idea' : ''}`}>
    <div className="entry-meta">
      {idea.category && <Tag tone="purple">{idea.category}</Tag>}
      {idea.updated_on && <time dateTime={idea.updated_on}>{formatDate(idea.updated_on)}</time>}
    </div>
    <h3>{idea.title}</h3>
    <p>{idea.summary}</p>
    {!!idea.aliases?.length && <div className="tag-row" aria-label="别名">{idea.aliases.map((alias) => <Tag key={alias}>{alias}</Tag>)}</div>}
    <details open={selected || undefined} className="paper-details">
      <summary>适用条件、复杂度与论文证据</summary>
      <dl>
        <FieldText name="数学与算法原理" value={idea.principle} />
        <FieldText name="适用条件" value={idea.conditions} />
        <FieldText name="复杂度与收益" value={idea.complexity} />
        <FieldText name="局限性" value={idea.limitations} />
      </dl>
      {idea.evidence?.map((evidence, index) => <figure className="evidence" key={`${evidence.paper_id}:${evidence.version}:${index}`}>
        <blockquote>{evidence.quote}</blockquote>
        <figcaption><External href={evidence.url} className="text-link">{evidence.title || evidence.paper_id} <ArrowUpRightFromSquare aria-hidden="true" /></External>
          {!evidence.url && (evidence.title || evidence.paper_id)}{evidence.page ? ` · 第 ${evidence.page} 页` : ''}</figcaption>
      </figure>)}
      {!selected && !!idea.evidence_count && idea.evidence_count > (idea.evidence?.length ?? 0) && <Link className="text-link" href={ideaLocation(idea.id)}>查看全部 {idea.evidence_count} 条证据 <ArrowRight aria-hidden="true" /></Link>}
      {!!idea.related_idea_ids?.length && <div className="idea-links">关联思想 {idea.related_idea_ids.map((id) =>
        <Link key={id} href={ideaLocation(id)}>{ideas.get(id) || id}</Link>)}</div>}
    </details>
  </Card>
}

export function Knowledge({ params }: { params: URLSearchParams }) {
  const query = params.get('q') ?? ''
  const selected = params.get('idea') ?? ''
  const [draft, setDraft] = useState(query)
  const resource = useResource<{ ideas: Idea[] } | Idea>(selected
    ? `/knowledge/${encodeURIComponent(selected)}`
    : `/knowledge?${new URLSearchParams({ q: query })}`)
  function search(event: FormEvent) {
    event.preventDefault()
    go(draft.trim() ? `/knowledge?q=${encodeURIComponent(draft.trim())}` : '/knowledge')
  }
  return <>
    <PageHeader title="科研知识库">从论文中归纳数学思想、算法机制、数据结构和计算技巧，保留原文证据。</PageHeader>
    <Card className="surface search-panel"><form className="search-form" role="search" aria-label="科研思想检索" onSubmit={search}>
      <label className="input-icon"><Magnifier aria-hidden="true" /><input type="search" maxLength={300} aria-label="知识库关键词" value={draft} onChange={(event) => setDraft(event.target.value)} placeholder="搜索思想、原理或跨领域别名" /></label>
      <Button type="submit">搜索</Button>
    </form></Card>
    <Result resource={resource}>{(data) => {
      const ideas = "ideas" in data ? data.ideas : [data]
      const labels = new Map(ideas.map((idea) => [idea.id, idea.title]))
      const visible = selected ? ideas.filter((idea) => idea.id === selected) : ideas
      return <>
        <SectionHeading title={selected ? '思想详情' : query ? '搜索结果' : '科研思想'} note={selected ? undefined : `共 ${visible.length} 条`}>
          {selected && <Link href="/knowledge" className="button-link">全部思想 <ArrowRight aria-hidden="true" /></Link>}
        </SectionHeading>
        {visible.length ? <div className="stack">{visible.map((idea) => <IdeaCard key={idea.id} idea={idea} selected={idea.id === selected} ideas={labels} />)}</div>
          : <Empty icon={Database} title={selected ? '未找到该思想' : query ? '没有匹配的科研思想' : '知识库正在等待精读结果'}>
            {!query && !selected && <Link href="/pipeline" className="text-link">查看流水线 <ArrowRight aria-hidden="true" /></Link>}
          </Empty>}
      </>
    }}</Result>
  </>
}

export function Inspirations() {
  const resource = useResource<{ inspirations: Inspiration[] }>('/inspirations')
  const knowledge = useResource<{ ideas: Idea[] }>('/knowledge')
  const names = new Map((knowledge.data?.ideas ?? []).map((idea) => [idea.id, idea.title]))
  return <>
    <PageHeader title="科研灵感">查看由思想关联与跨领域迁移产生的研究假设及其验证方案。</PageHeader>
    <Result resource={resource}>{({ inspirations }) => inspirations.length ? <div className="stack">
      {inspirations.map((inspiration) => <Card role="article" className="surface idea-card" key={inspiration.id}>
        <div className="entry-meta"><Tag tone="green">待验证假设</Tag>{inspiration.publication_date && <time dateTime={inspiration.publication_date}>{formatDate(inspiration.publication_date)}</time>}</div>
        <h3>{inspiration.title}</h3>
        <p>{inspiration.hypothesis}</p>
        <dl>
          <FieldText name="实验设计" value={inspiration.design} />
          <FieldText name="对照基线" value={inspiration.baseline} />
          <FieldText name="评价指标" value={inspiration.metric} />
          <FieldText name="证伪条件" value={inspiration.falsification} />
        </dl>
        {!!inspiration.idea_ids?.length && <div className="idea-links">支撑思想 {inspiration.idea_ids.map((id) => <Link key={id} href={ideaLocation(id)}>{names.get(id) || id}</Link>)}</div>}
      </Card>)}
    </div> : <Empty icon={Sparkles} title="暂无待验证的研究假设"><Link href="/knowledge" className="text-link">浏览科研知识库 <ArrowRight aria-hidden="true" /></Link></Empty>}</Result>
  </>
}
