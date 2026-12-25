import { useEffect, useRef, useState } from 'react'
import { ChevronDown, ChevronRight, Search, X } from 'lucide-react'
import { api, type HelpTopic } from '../../api'
import { TaskLayout } from '../../layout/TaskLayout'
import { HelpArticle } from './HelpArticle'

export function HelpPage({ token, onToast }: { token: string; onToast: (message: string) => void }) {
  const [topics, setTopics] = useState<HelpTopic[]>([])
  const [selected, setSelected] = useState<HelpTopic | null>(null)
  const [query, setQuery] = useState('')
  const [closed, setClosed] = useState<string[]>([])
  const requestId = useRef(0)
  const article = useRef<HTMLElement>(null)
  const searching = Boolean(query.trim())

  async function load(value = '') {
    const id = ++requestId.current
    try {
      const result = await api.helpTopics(token, value)
      if (id !== requestId.current) return
      setTopics(result)
      setSelected(current => value.trim()
        ? result[0] ?? null
        : result.find(topic => topic.slug === current?.slug) ?? result[0] ?? null)
    } catch (error) {
      if (id === requestId.current) onToast(error instanceof Error ? error.message : '无法读取帮助内容')
    }
  }
  useEffect(() => {
    void load()
    return () => { requestId.current++ }
  }, [token])

  function search(value: string) {
    setQuery(value)
    void load(value)
  }

  const groups = new Map<string, HelpTopic[]>()
  for (const topic of topics) {
    const group = groups.get(topic.section)
    if (group) group.push(topic)
    else groups.set(topic.section, [topic])
  }

  function topicRow(topic: HelpTopic) {
    const term = query.trim().toLowerCase()
    const hint = searching && !topic.title.toLowerCase().includes(term)
      ? topic.keywords.find(word => word.toLowerCase().includes(term)) ?? (topic.body.toLowerCase().includes(term) ? query.trim() : '')
      : ''
    return <button type="button" key={topic.slug} className={`help-topic-row ${selected?.slug === topic.slug ? 'active' : ''}`}
      aria-pressed={selected?.slug === topic.slug} onClick={() => {
        setSelected(topic)
        article.current?.scrollIntoView({ block: 'start' })
      }}>
      <strong>{topic.title}</strong>{hint && <small>{hint}</small>}
    </button>
  }

  return <div className="page-content help-page refined-page remaining-page" data-testid="help-page">
    <TaskLayout className="help-grid" showEmptyRail hasItems={Boolean(topics.length)} current={selected?.title ?? '没有匹配主题'}>
      <section className="surface help-index" aria-label="主题目录">
        <h2>主题目录</h2>
        <div className="search-field">
          <Search size={15} />
          <input aria-label="搜索帮助主题" value={query} maxLength={120} placeholder="搜索主题或错误码" onChange={event => search(event.target.value)} />
          {query && <button type="button" className="help-search-clear" aria-label="清空搜索" onClick={() => search('')}><X size={14} /></button>}
        </div>
        <div className="help-topic-list">
          {Array.from(groups, ([section, items]) => {
            if (section === '前言') return items.map(topicRow)
            const open = searching || !closed.includes(section)
            const title = section.split(' · ').pop()
            return <section className="help-chapter" key={section}>
              <h3>{searching ? title : <button type="button" aria-expanded={open} onClick={() =>
                setClosed(previous => open ? [...previous, section] : previous.filter(value => value !== section))}>
                {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}{title}
              </button>}</h3>
              {open && items.map(topicRow)}
            </section>
          })}
          {!topics.length && <div className="help-index-empty">没有匹配主题</div>}
        </div>
      </section>
      <section className="surface help-article" ref={article}>
        {selected ? <>
          <header className="surface-heading"><h2>{selected.title}</h2></header>
          <HelpArticle body={selected.body} slug={selected.slug} />
        </> : <div className="empty-state">没有匹配的帮助主题</div>}
      </section>
    </TaskLayout>
  </div>
}
