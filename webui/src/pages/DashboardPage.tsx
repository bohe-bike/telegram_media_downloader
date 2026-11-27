import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, AuthRequiredError } from '../api/client'
import type { DownloadItem, DownloadSummary } from '../api/types'
import { Icon } from '../components/Icon'
import { DownloadBadge } from '../components/Badges'
import { baseName, channelColor, fileKind, fileTag, toNumber } from '../lib/format'

interface Props {
  speed: string
  uploadSpeed: string
  onSummary: (s: DownloadSummary) => void
  onStateChange: (s: 'pause' | 'continue') => void
  downloadState: 'pause' | 'continue'
  onAuthRequired: () => void
}

const EMPTY: DownloadSummary = { total: 0, queued: 0, retrying: 0, downloading: 0, success: 0, failed: 0, skipped: 0 }

export function DashboardPage({ speed, uploadSpeed, onSummary, onStateChange, downloadState, onAuthRequired }: Props) {
  const [summary, setSummary] = useState<DownloadSummary>(EMPTY)
  const [items, setItems] = useState<DownloadItem[]>([])
  const [channel, setChannel] = useState('all')
  const [toggling, setToggling] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const navigate = useNavigate()
  const pendingRef = useRef(false)
  const aliveRef = useRef(true)

  const fetchData = useCallback(async () => {
    if (pendingRef.current) return
    pendingRef.current = true
    try {
      const [list, sum] = await Promise.all([api.getDownloadList(false), api.getSummary()])
      if (!aliveRef.current) return
      setItems(list)
      setSummary(sum)
      onSummary(sum)
    } catch (e) {
      if (aliveRef.current && e instanceof AuthRequiredError) onAuthRequired()
    } finally {
      pendingRef.current = false
    }
  }, [onSummary, onAuthRequired])

  useEffect(() => {
    aliveRef.current = true
    fetchData()
    const id = window.setInterval(fetchData, 1000)
    return () => { aliveRef.current = false; window.clearInterval(id) }
  }, [fetchData])

  const channels = Array.from(
    new Map(items.map((i) => [i.chat, i.chat_title || i.chat])).entries(),
  )
  const filtered = channel === 'all' ? items : items.filter((i) => i.chat === channel)

  async function handleRefresh() {
    setRefreshing(true)
    try {
      await fetchData()
    } finally {
      if (aliveRef.current) setRefreshing(false)
    }
  }

  async function toggleState() {
    setToggling(true)
    try {
      const next = await api.setDownloadState(downloadState)
      if (next === 'pause' || next === 'continue') {
        onStateChange(next)
      }
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
    } finally {
      setToggling(false)
    }
  }

  return (
    <>
      <div className="topbar">
        <div className="topbar__title">
          <h1>下载任务面板</h1>
          <p>实时监控下载进度 · 每 1 秒自动刷新</p>
        </div>
        <div className="topbar__spacer" />
        <div className="speed">
          <span className="speed__pulse" />
          <b>{speed}</b>
          <span>↑ {uploadSpeed}</span>
        </div>
        <button className="btn" onClick={toggleState} disabled={toggling}>
          {downloadState === 'pause'
            ? <><Icon name="pause" /> 暂停全部</>
            : <><Icon name="arrow-right" /> 继续下载</>}
        </button>
      </div>

      <section className="kpis">
        <article className="kpi kpi--active">
          <div className="kpi__top">
            <span className="kpi__label">进行中</span>
            <span className="kpi__icon"><Icon name="activity" size={16} /></span>
          </div>
          <div className="kpi__val">{summary.downloading + summary.queued}<small>个任务</small></div>
          <div className="kpi__foot">下载中 {summary.downloading} · 排队 {summary.queued}</div>
        </article>
        <article className="kpi kpi--retry">
          <div className="kpi__top">
            <span className="kpi__label">等待重试</span>
            <span className="kpi__icon"><Icon name="retry" size={16} /></span>
          </div>
          <div className="kpi__val">{summary.retrying}<small>个任务</small></div>
          <div className="kpi__foot">自动重新入队</div>
        </article>
        <article className="kpi kpi--success">
          <div className="kpi__top">
            <span className="kpi__label">成功</span>
            <span className="kpi__icon"><Icon name="check-circle" size={16} /></span>
          </div>
          <div className="kpi__val">{summary.success}<small>个任务</small></div>
          <div className="kpi__foot">本次会话累计</div>
        </article>
        <article className="kpi kpi--fail">
          <div className="kpi__top">
            <span className="kpi__label">失败</span>
            <span className="kpi__icon"><Icon name="inbox" size={16} /></span>
          </div>
          <div className="kpi__val">{summary.failed}<small>个任务</small></div>
          <div className="kpi__foot">可在任务结果查看原因</div>
        </article>
      </section>

      <div className="tabs">
        <button className="tab is-active">进行中 <span className="count">{items.length}</span></button>
        <button className="tab" onClick={() => navigate('/results')}>任务结果</button>
        <button className="tab" onClick={() => navigate('/organize')}>整理计划</button>
        <span className="tabs__spacer" />
      </div>

      <div className="toolbar">
        <select className="field filter-select" value={channel} onChange={(e) => setChannel(e.target.value)}>
          <option value="all">全部频道</option>
          {channels.map(([chat, title]) => (
            <option key={chat} value={chat}>{title}</option>
          ))}
        </select>
        <span className="toolbar__spacer" />
        <button className="btn btn--sm" onClick={handleRefresh} disabled={refreshing}>
          <Icon name="refresh" size={14} /> {refreshing ? '刷新中…' : '刷新'}
        </button>
      </div>

      <div className="tablecard">
        <table className="tbl">
          <thead>
            <tr>
              <th style={{ width: '34%' }}>文件</th>
              <th style={{ width: '15%' }}>频道</th>
              <th style={{ width: '22%' }}>进度</th>
              <th>大小</th>
              <th>速度</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            {filtered.length === 0 && (
              <tr><td colSpan={6} className="empty">当前没有下载中的任务</td></tr>
            )}
            {filtered.map((item) => {
              const progress = toNumber(item.download_progress)
              const done = progress >= 100
              return (
                <tr key={`${item.chat}-${item.id}`}>
                  <td>
                    <span className="fname">
                      <span className={`fname__ic ${fileKind(item.filename)}`}>{fileTag(item.filename)}</span>
                      <span className="fname__txt" title={baseName(item.save_path) || item.filename}>{item.filename}</span>
                    </span>
                  </td>
                  <td>
                    <span className="chan">
                      <i className="chan__dot" style={{ background: channelColor(item.chat) }} />
                      <span className="chan__name">{item.chat_title || item.chat}</span>
                    </span>
                  </td>
                  <td>
                    <div className="progcell">
                      <span className="progress">
                        <span className={`progress__bar ${done ? 'is-done' : ''}`} style={{ width: `${Math.min(progress, 100)}%` }} />
                      </span>
                      <span className="pct">{Math.round(progress)}%</span>
                    </div>
                  </td>
                  <td className="num muted">{item.total_size}</td>
                  <td className="num" style={{ color: 'var(--accent)' }}>{item.download_speed}</td>
                  <td><DownloadBadge status={item.status} retryCount={item.retry_count} /></td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </>
  )
}
