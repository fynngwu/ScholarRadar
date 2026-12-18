import { ArrowRight, ArrowRotateRight, Calendar, CirclePlay, Pulse } from '@gravity-ui/icons'
import { Button, Card } from '@heroui/react'
import { useState } from 'react'
import type { FormEvent } from 'react'
import type { Pipeline, Resource, Schedule, Settings } from './api'
import { api, messageFor, useResource } from './api'
import { formatNumber, formatTime, Link, PageHeader, Result, Status } from './components'

const statuses: Record<string, { label: string; tone?: 'good' | 'warning' | 'bad' | 'active' }> = {
  waiting: { label: '等待 arXiv 更新', tone: 'warning' },
  idle: { label: '等待运行' },
  running: { label: '运行中', tone: 'active' },
  completed: { label: '已完成', tone: 'good' },
  partial: { label: '部分完成', tone: 'warning' },
  failed: { label: '运行失败', tone: 'bad' },
  interrupted: { label: '已中断', tone: 'warning' },
}

const stages: Record<string, string> = {
  starting: '初始化', collecting: '采集论文', collect: '采集论文', source: '采集论文',
  metadata: '补全元数据', ranking: '筛选与排序', historical: '发现历史论文', recommend: '推荐筛选',
  rough_reading: '批量粗读', rough: '批量粗读', reading: '批量粗读', analyze: '批量粗读',
  indexing: '建立检索和论文向量索引', embedding_candidates: '索引候选论文向量', embeddings: '索引论文向量', deep: '精读与核验', knowledge: '精读与知识归纳',
  knowledge_weekly: '周归纳', knowledge_monthly: '月归纳',
  no_release: '本批次无公告', published: '已归档', report: '生成日报', synthesize: '思想归纳',
  finalize: '整理日报与知识库', publish: '发布日报', done: '已归档', complete: '已归档',
}

export function PipelineStatus({ pipeline }: { pipeline: Pipeline }) {
  const status = statuses[pipeline.status] ?? { label: pipeline.status }
  return <Status tone={status.tone}>{status.label}</Status>
}

export function PipelinePage({ resource }: { resource: Resource<Pipeline> }) {
  const schedule = useResource<Schedule>('/schedule')
  const [date, setDate] = useState('')
  const [error, setError] = useState('')
  const [starting, setStarting] = useState(false)
  const [started, setStarted] = useState(false)
  async function start(stage: string, resume = false) {
    setStarting(true)
    setStarted(false)
    setError('')
    try {
      await api<Pipeline>('/pipeline', { method: 'POST', body: JSON.stringify(resume ? { resume } : { stage, ...(date && !stage.startsWith('knowledge_') ? { date } : {}) }) })
      setStarted(true)
      resource.reload()
    } catch (cause) {
      setError(messageFor(cause))
      resource.reload()
    } finally {
      setStarting(false)
    }
  }
  const disabled = !!(resource.loading || resource.error || resource.data?.running || starting)
  const manual = schedule.data?.mode === 'manual'
  return <>
    <PageHeader title="自动化流水线" actions={<Button variant="outline" className="quiet-button" onPress={resource.reload}><ArrowRotateRight aria-hidden="true" />刷新状态</Button>}>
      查看选题、粗读、精读与归档进度，也可手动补跑已有发布批次。
    </PageHeader>
    <div className="operations-grid">
      <Result resource={resource}>{(pipeline) => <Card className="surface operations-card">
        <div className="side-card-heading"><h2><Pulse aria-hidden="true" />运行状态</h2><PipelineStatus pipeline={pipeline} /></div>
        <dl className="kv-list">
          <div><dt>当前阶段</dt><dd>{pipeline.stage ? stages[pipeline.stage] || pipeline.stage : '—'}</dd></div>
          <div><dt>发布批次</dt><dd>{pipeline.publication_date ?? '—'}</dd></div>
          <div><dt>开始时间</dt><dd>{formatTime(pipeline.started_at)}</dd></div>
          <div><dt>结束时间</dt><dd>{formatTime(pipeline.finished_at)}</dd></div>
        </dl>
        {pipeline.summary?.knowledge_review && <p>归纳截至 {pipeline.summary.knowledge_review.period}
          {pipeline.summary.knowledge_review.noop ? ' · 暂无新内容' : ` · 新增 ${pipeline.summary.knowledge_review.ideas_added ?? 0} 个思想
            · 合并 ${pipeline.summary.knowledge_review.ideas_superseded ?? 0} 个
            · 新增 ${pipeline.summary.knowledge_review.inspirations_added ?? 0} 条假设`}</p>}
        {pipeline.error && <p className="error-alert" role="alert">{pipeline.error}</p>}
        {pipeline.summary?.chosen !== undefined && <p>完成人工选读 {pipeline.summary.completed ?? 0}/{pipeline.summary.chosen} 篇</p>}
        {pipeline.publication_date && pipeline.stage === 'published' && ['completed', 'partial'].includes(pipeline.status) && <Link className="text-link side-link" href={`/archive/${pipeline.publication_date}`}>打开此期日报 <ArrowRight aria-hidden="true" /></Link>}
      </Card>}</Result>
      <Card className="surface operations-card">
        <div className="side-card-heading"><h2><CirclePlay aria-hidden="true" />手动运行</h2></div>
        <div className="form-stack">
          <label className="control"><span><Calendar aria-hidden="true" />（可选）指定发布日</span><input type="date" value={date} onChange={(event) => setDate(event.target.value)} /></label>
          <p className="muted">采集读取最新公告。后续阶段默认使用最近已采集的批次。{manual && '人工归纳默认处理所有已勾选的精读结果。'}</p>
          {error && <p className="error-alert" role="alert">{error}</p>}
          {started && <p className="success" role="status">运行请求已接受。</p>}
          <div className="form-actions">
            {!manual && <Button isDisabled={disabled} onPress={() => void start('auto')}>运行全自动流水线</Button>}
            {([['collect', '采集论文'], ['recommend', '推荐筛选'], ['rough', '按配额粗读'], ['deep', '按配额精读'],
               ['report', '生成日报'], ['synthesize', '每日归纳'], ['knowledge_weekly', '周归纳'],
               ['knowledge_monthly', '月归纳']] as const).map(([stage, label]) =>
              (!manual || !['rough', 'deep'].includes(stage)) && <Button key={stage} variant="outline" isDisabled={disabled}
                onPress={() => void start(stage)}>{label}</Button>)}
            <Button variant="outline" isDisabled={disabled || !['partial', 'failed'].includes(resource.data?.status ?? '')}
              onPress={() => void start('auto', true)}>续跑上次任务</Button>
            <Link className="button-link" href="/">人工选读 <ArrowRight aria-hidden="true" /></Link>
          </div>
        </div>
      </Card>
    </div>
    {(resource.data?.summary?.usage || !!resource.data?.summary?.warnings?.length) && <Card className="surface operations-card run-summary">
      <div className="side-card-heading"><h2>{resource.data.summary.usage ? '本次运行用量' : '运行记录'}</h2></div>
      {resource.data.summary.usage && <dl className="kv-list">
        <div><dt>AI 会话</dt><dd>{formatNumber(resource.data.summary.usage.sessions)}</dd></div>
        <div><dt>输入 Token</dt><dd>{formatNumber(resource.data.summary.usage.input_tokens ?? 0)}</dd></div>
        <div><dt>缓存命中的输入 Token</dt><dd>{formatNumber(resource.data.summary.usage.cached_input_tokens ?? 0)}</dd></div>
        <div><dt>输出 Token</dt><dd>{formatNumber(resource.data.summary.usage.output_tokens ?? 0)}</dd></div>
      </dl>}
      {resource.data.summary.warnings?.map((warning) => <p className="warning-alert" key={warning}>{warning}</p>)}
    </Card>}
  </>
}

interface SettingDraft {
  frontier: string
  historical: string
  exploration: string
  minimum: string
  relevance: string
  institution: string
  history: string
}

function percent(value: number) {
  return String(Math.round(value * 10000) / 100)
}

function draftFrom(settings: Settings): SettingDraft {
  return {
    frontier: String(settings.frontier_budget), historical: String(settings.historical_budget),
    exploration: percent(settings.exploration_fraction), minimum: percent(settings.minimum_relevance),
    relevance: percent(settings.weights.relevance), institution: percent(settings.weights.institution),
    history: percent(settings.weights.history),
  }
}

const settingGroups = [
  { title: '每日精选配额', note: '控制两个来源每日最多入选的论文数。', fields: [
    { key: 'frontier', label: '前沿论文', max: 30, unit: '篇', step: 1 },
    { key: 'historical', label: '历史论文', max: 20, unit: '篇', step: 1 },
  ] },
  { title: '筛选权重', note: '三项之和应为 100%。', fields: [
    { key: 'relevance', label: '研究相关性', max: 100, unit: '%', step: 0.01 },
    { key: 'institution', label: '机构履历', max: 100, unit: '%', step: 0.01 },
    { key: 'history', label: '作者履历', max: 100, unit: '%', step: 0.01 },
  ] },
  { title: '探索与门槛', note: '门槛用于常规筛选，探索席位为跨领域线索保留空间。', fields: [
    { key: 'exploration', label: '探索席位比例', max: 50, unit: '%', step: 0.01 },
    { key: 'minimum', label: '最低相关性', max: 100, unit: '%', step: 0.01 },
  ] },
] as const

function SettingsForm({ initial }: { initial: Settings }) {
  const [saved, setSaved] = useState(() => draftFrom(initial))
  const [draft, setDraft] = useState(saved)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const dirty = Object.keys(draft).some((key) => draft[key as keyof SettingDraft] !== saved[key as keyof SettingDraft])
  async function submit(event: FormEvent) {
    event.preventDefault()
    setNotice('')
    const weightTotal = Number(draft.relevance) + Number(draft.institution) + Number(draft.history)
    if (Math.abs(weightTotal - 100) > 0.000001) {
      setError('相关性、机构与作者三项权重之和应为 100%。')
      return
    }
    setError('')
    setSaving(true)
    try {
      const settings = await api<Settings>('/settings', { method: 'PUT', body: JSON.stringify({
        frontier_budget: Number(draft.frontier), historical_budget: Number(draft.historical),
        exploration_fraction: Number(draft.exploration) / 100, minimum_relevance: Number(draft.minimum) / 100,
        weights: { relevance: Number(draft.relevance) / 100, institution: Number(draft.institution) / 100, history: Number(draft.history) / 100 },
      }) })
      const updated = draftFrom(settings)
      setSaved(updated)
      setDraft(updated)
      setNotice('已保存。设置将用于新建选题的批次。')
    } catch (cause) {
      setError(messageFor(cause))
    } finally {
      setSaving(false)
    }
  }
  return <form className="form-stack" onSubmit={submit}>
    {settingGroups.map(({ title, note, fields }) => <Card className="surface operations-card" key={title}>
      <div className="section-heading"><div><h2>{title}</h2><p>{note}</p></div></div>
      <div className="settings-row">{fields.map(({ key, label, max, unit, step }) => <label className="control" key={key}>
        <span>{label}</span><span className="number-control"><input type="number" required min="0" max={max} step={step} value={draft[key]} disabled={saving}
          onChange={(event) => { setDraft({ ...draft, [key]: event.target.value }); setNotice('') }} /><span className="input-unit" aria-hidden="true">{unit}</span></span>
      </label>)}</div>
    </Card>)}
    {notice && <p className="success" role="status">{notice}</p>}
    {error && <p className="error-alert" role="alert">{error}</p>}
    <div className="form-actions">
      <Button type="submit" isDisabled={!dirty || saving}>{saving ? '正在保存…' : '保存设置'}</Button>
      <Button type="button" variant="outline" isDisabled={!dirty || saving} onPress={() => { setDraft(saved); setError('') }}>撤销修改</Button>
    </div>
  </form>
}

export function SettingsPage() {
  const resource = useResource<Settings>('/settings')
  const schedule = useResource<Schedule>('/schedule', 30000)
  return <><PageHeader title="筛选设置">精选配额不限制 Digest 浏览和人工选读。已建立选题的批次沿用原设置。</PageHeader>
    <Result resource={schedule}>{(initial) => <ScheduleForm initial={initial} />}</Result>
    <Result resource={resource}>{(initial) => <SettingsForm initial={initial} />}</Result>
  </>
}

function ScheduleForm({ initial }: { initial: Schedule }) {
  const [settings, setSettings] = useState({ enabled: initial.enabled, time: initial.time, mode: initial.mode })
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  async function save(event: FormEvent) {
    event.preventDefault()
    setSaving(true)
    setError('')
    setMessage('')
    try {
      await api<Schedule>('/schedule', { method: 'PUT', body: JSON.stringify(settings) })
      setMessage('已保存自动运行设置。')
    } catch (cause) {
      setError(messageFor(cause))
    } finally {
      setSaving(false)
    }
  }
  return <Card className="surface operations-card">
    <h2>自动运行</h2>
    <form className="form-stack" onSubmit={save}>
      <label><input type="checkbox" checked={settings.enabled} onChange={(event) => setSettings({ ...settings, enabled: event.target.checked })} /> 启用{settings.mode === 'manual' ? '每日' : '工作日'}自动运行</label>
      <label className="control"><span>北京时间</span><input type="time" required value={settings.time}
        onChange={(event) => setSettings({ ...settings, time: event.target.value })} /></label>
      <label className="control"><span>运行模式</span><select value={settings.mode} onChange={(event) =>
        setSettings({ ...settings, mode: event.target.value === 'manual' ? 'manual' : 'auto' })}>
        <option value="auto">全自动阅读和发布</option><option value="manual">每日 Digest · 人工选读</option>
      </select></label>
      <p>最近成功推荐 {initial.last_recommendation ?? '暂无'}</p>
      {initial.last?.error && <p role="status">{initial.last.error}</p>}
      {initial.enabled && initial.last?.next_retry_at &&
        <p>下次重试 {formatTime(initial.last.next_retry_at)}</p>}
      {!!initial.last && <p>最近计划运行 {formatTime(initial.last.slot)} · {statuses[initial.last.status]?.label ?? initial.last.status}</p>}
      {message && <p className="success" role="status">{message}</p>}
      {error && <p className="error-alert" role="alert">{error}</p>}
      <div><Button type="submit" isDisabled={saving}>保存自动运行设置</Button></div>
    </form>
  </Card>
}
