import { Archive, ArrowRight, Bars, BookOpen, ChevronRight, Database, Gear, Magnifier, Pulse, Sparkles, Star, Xmark } from '@gravity-ui/icons'
import { Button } from '@heroui/react'
import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import type { Paper, Pipeline, Vote } from './api'
import { api, messageFor, useResource } from './api'
import { Empty, Link, Status } from './components'
import { Inspirations, Knowledge } from './knowledge'
import { go, useRoute } from './navigation'
import { PipelinePage, PipelineStatus, SettingsPage } from './operations'
import { ArchivePage, Daily, Papers, Recommendations } from './reading'

const navigation = [
  { name: '阅读', items: [
    { path: '/', label: '每日 Digest', icon: Star },
    { path: '/archive', label: '历史归档', icon: Archive },
    { path: '/papers', label: '论文检索', icon: Magnifier },
    { path: '/daily', label: '科研日报', icon: BookOpen },
  ] },
  { name: '研究', items: [
    { path: '/knowledge', label: '科研知识库', icon: Database },
    { path: '/inspirations', label: '科研灵感', icon: Sparkles },
  ] },
  { name: '管理', items: [
    { path: '/settings', label: '筛选设置', icon: Gear },
    { path: '/pipeline', label: '自动化流水线', icon: Pulse },
  ] },
]

function GlobalSearch({ query }: { query: string }) {
  const search = useRef<HTMLInputElement>(null)
  const [value, setValue] = useState(query)
  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if (event.key.toLowerCase() === 'k' && (event.metaKey || event.ctrlKey)) {
        event.preventDefault()
        search.current?.focus()
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [])
  function submit(event: FormEvent) {
    event.preventDefault()
    go(value.trim() ? `/papers?q=${encodeURIComponent(value.trim())}` : '/papers')
    search.current?.blur()
  }
  return <form className="global-search" role="search" aria-label="全局论文检索" onSubmit={submit}>
    <Magnifier aria-hidden="true" /><input ref={search} aria-label="全局搜索论文" type="search" maxLength={300} placeholder="搜索论文" value={value} onChange={(event) => setValue(event.target.value)} />
    <kbd title="Ctrl 或 Command + K">Ctrl K</kbd>
  </form>
}

export function App() {
  const route = useRoute()
  const pipeline = useResource<Pipeline>('/pipeline', 5000)
  const [mobile, setMobile] = useState(false)
  const [values, setValues] = useState<Record<string, Vote>>({})
  const [pending, setPending] = useState<string[]>([])
  const [notice, setNotice] = useState<{ message: string; error?: boolean } | null>(null)
  const [feedbackRevision, setFeedbackRevision] = useState(0)
  const archivedDate = /^\/archive\/(\d{4}-\d{2}-\d{2})$/.exec(route.path)?.[1]
  const currentPath = archivedDate ? '/archive' : route.path === '/recommendations' ? '/' : route.path
  const pageName = navigation.flatMap((group) => group.items).find((item) => item.path === currentPath)?.label || '页面未找到'
  const query = route.path === '/papers' ? route.params.get('q') || '' : ''
  const menu = useRef<HTMLElement>(null)
  const menuButton = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    if (!notice) return
    const timer = window.setTimeout(() => setNotice(null), notice.error ? 8000 : 4200)
    return () => window.clearTimeout(timer)
  }, [notice])

  useEffect(() => {
    if (!mobile) return
    const sidebar = menu.current
    sidebar?.querySelector('a')?.focus()
    const keydown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setMobile(false)
        menuButton.current?.focus()
      }
      if (event.key !== 'Tab' || !sidebar) return
      const links = Array.from(sidebar.querySelectorAll('a'))
      const first = links[0]
      const last = links.at(-1)
      if (event.shiftKey && document.activeElement === first) {
        last?.focus()
        event.preventDefault()
      } else if (!event.shiftKey && document.activeElement === last) {
        first?.focus()
        event.preventDefault()
      }
    }
    window.addEventListener('keydown', keydown)
    return () => window.removeEventListener('keydown', keydown)
  }, [mobile])

  async function update(paper: Paper, vote: Vote) {
    const id = paper.paper_id
    setPending((items) => [...items, id])
    try {
      const result = await api<{ vote: Vote; training: { status: string } }>('/feedback', {
        method: 'PUT', body: JSON.stringify({ paper_id: id, vote }),
      })
      setValues((current) => ({ ...current, [id]: result.vote }))
      setFeedbackRevision((revision) => revision + 1)
      setNotice({ message: vote === 0 ? '已取消论文反馈' : vote === 1 ? '已点赞，反馈已保存' : '已点踩，反馈已保存' })
    } catch (error) {
      setNotice({ message: messageFor(error), error: true })
    } finally {
      setPending((items) => items.filter((item) => item !== id))
    }
  }
  const votes = { values, pending, update }

  function page() {
    if (archivedDate) return <Daily date={archivedDate} votes={votes} />
    switch (route.path) {
      case '/daily': return <Daily date="latest" votes={votes} />
      case '/archive': return <ArchivePage />
      case '/papers': return <Papers key={query} params={route.params} votes={votes} />
      case '/':
      case '/recommendations': return <Recommendations votes={votes} refresh={feedbackRevision} onVotes={(papers, vote) => {
        setValues((current) => ({ ...current, ...Object.fromEntries(papers.map((paper) => [paper.paper_id, vote])) }))
        setFeedbackRevision((revision) => revision + 1)
      }} />
      case '/knowledge': return <Knowledge key={route.params.toString()} params={route.params} />
      case '/inspirations': return <Inspirations />
      case '/settings': return <SettingsPage />
      case '/pipeline': return <PipelinePage resource={pipeline} />
      default: return <Empty title="页面未找到"><Link href="/" className="text-link">返回每日 Digest <ArrowRight aria-hidden="true" /></Link></Empty>
    }
  }

  return <div className="app-shell">
    <a href="#main-content" className="skip-link">跳到主要内容</a>
    {mobile && <button aria-label="关闭导航栏" className="mobile-backdrop" onClick={() => { setMobile(false); menuButton.current?.focus() }} />}
    <aside id="app-sidebar" className={`sidebar ${mobile ? 'mobile-open' : ''}`} ref={menu}>
      <Link className="brand" href="/" onClick={() => setMobile(false)}>
        <img src="/radar.svg" width="38" height="38" alt="" /><span><b>ScholarRadar</b><small>个人科研工作台</small></span>
      </Link>
      <nav aria-label="主导航">
        {navigation.map((group) => <div className="nav-group" key={group.name}>
          <div className="nav-label">{group.name}</div>
          {group.items.map(({ path, label, icon: Icon }) => <Link href={path} key={path} onClick={() => setMobile(false)}
            className={`nav-link ${currentPath === path ? 'current' : ''}`} aria-current={currentPath === path ? 'page' : undefined}>
            <Icon aria-hidden="true" /><span>{label}</span>
          </Link>)}
        </div>)}
      </nav>
      <Link className="sidebar-footer" href="/pipeline" onClick={() => setMobile(false)}>
        <span className="sidebar-status-icon"><Pulse aria-hidden="true" /></span>
        <span><b>每日流水线</b>{pipeline.data ? <PipelineStatus pipeline={pipeline.data} /> : <Status>{pipeline.error ? '状态不可用' : '正在连接'}</Status>}</span>
        <ChevronRight className="sidebar-chevron" aria-hidden="true" />
      </Link>
    </aside>
    <div className="app-content">
      <header className="topbar">
        <div className="breadcrumbs">
          <Button ref={menuButton} size="sm" variant="ghost" isIconOnly className="menu-button" aria-label={mobile ? '关闭导航栏' : '打开导航栏'} aria-expanded={mobile} aria-controls="app-sidebar" onPress={() => setMobile(!mobile)}>
            {mobile ? <Xmark aria-hidden="true" /> : <Bars aria-hidden="true" />}
          </Button>
          <span className="workspace-label">工作台</span><ChevronRight aria-hidden="true" /><b>{pageName}</b>
        </div>
        <GlobalSearch key={query} query={query} />
      </header>
      <main id="main-content" className="view">{page()}</main>
    </div>
    {notice && <div className={`notice ${notice.error ? 'notice-error' : ''}`} role={notice.error ? 'alert' : 'status'}>
      {notice.message}<Button isIconOnly size="sm" variant="ghost" aria-label="关闭通知" onPress={() => setNotice(null)}><Xmark aria-hidden="true" /></Button>
    </div>}
  </div>
}
