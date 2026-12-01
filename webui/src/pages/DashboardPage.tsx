import { useCallback, useEffect, useRef, useState } from 'react'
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
  const [cancellingKey, setCancellingKey] = useState('')
  const [toast, setToast] = useState('')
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

  async function handleCancel(item: DownloadItem) {
    const key = `${item.chat}-${item.id}`
    setCancellingKey(key)
    setToast('')
    try {
      const res = await api.cancelDownloadTask(item.chat, item.id)
      setToast(res.message)
      await fetchData()
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('取消任务失败')
    } finally {
      if (aliveRef.current) setCancellingKey('')
    }
  }

  const isPaused = downloadState === 'continue'

  return (
    <>
      <div className="topbar">
        <div className="topbar__title">
          <span className="hud-kicker">SYS // 01 · LIVE DOWNLOADS</span>
          <h1>下载任务面板</h1>
          <p>REALTIME TELEMETRY · 1S INTERVAL</p>
        </div>
        <div className="topbar__spacer" />
        <div className="speed" title="实时传输速率">
          <span className={`speed__pulse ${isPaused ? 'is-paused' : ''}`} />
          <b>↓ {speed}</b>
          <span>↑ {uploadSpeed}</span>
        </div>
        <button className="btn btn--primary" onClick={toggleState} disabled={toggling}>
          {downloadState === 'pause'
            ? <><Icon name="pause" /> 暂停全部</>
            : <><Icon name="arrow-right" /> 继续下载</>}
        </button>
      </div>

      <section className="kpis">
        <article className="kpi kpi--active">
          <div className="kpi__top">
            <span className="kpi__code">CH.01 // ACTIVE</span>
            <span className="kpi__label">进行中</span>
          </div>
          <div className="kpi__val">{summary.downloading + summary.queued}<small>项</small></div>
          <div className="kpi__foot">DL {summary.downloading} · QUEUE {summary.queued}</div>
        </article>
        <article className="kpi kpi--retry">
          <div className="kpi__top">
            <span className="kpi__code">CH.02 // RETRY</span>
            <span className="kpi__label">等待重试</span>
          </div>
          <div className="kpi__val">{summary.retrying}<small>项</small></div>
          <div className="kpi__foot">AUTO RE-QUEUE</div>
        </article>
        <article className="kpi kpi--success">
          <div className="kpi__top">
            <span className="kpi__code">CH.03 // VERIFIED</span>
            <span className="kpi__label">已完成</span>
          </div>
          <div className="kpi__val">{summary.success}<small>项</small></div>
          <div className="kpi__foot">SESSION TOTAL</div>
        </article>
        <article className="kpi kpi--fail">
          <div className="kpi__top">
            <span className="kpi__code">CH.04 // FAULT</span>
            <span className="kpi__label">失败</span>
          </div>
          <div className="kpi__val">{summary.failed}<small>项</small></div>
          <div className="kpi__foot">CHECK ARCHIVE LOG</div>
        </article>
      </section>

      <div className="toolbar">
        <select className="field filter-select" value={channel} onChange={(e) => setChannel(e.target.value)}>
          <option value="all">全部频道 ({items.length})</option>
          {channels.map(([chat, title]) => (
            <option key={chat} value={chat}>{title}</option>
          ))}
        </select>
        <span className="toolbar__spacer" />
        {toast && <span className="mono" style={{ fontSize: 12, color: 'var(--accent)' }}>{toast}</span>}
        <button className="btn btn--sm" onClick={handleRefresh} disabled={refreshing}>
          <Icon name="refresh" size={14} /> {refreshing ? 'SYNCING…' : '刷新'}
        </button>
      </div>

      <div className="tablecard">
        <table className="tbl">
          <thead>
            <tr>
              <th style={{ width: '32%' }}>PAYLOAD // 文件</th>
              <th style={{ width: '15%' }}>CHANNEL // 频道</th>
              <th style={{ width: '21%' }}>PROGRESS // 进度</th>
              <th>SIZE</th>
              <th>RATE</th>
              <th>STATUS</th>
              <th style={{ width: 76 }}>OP</th>
            </tr>
          </thead>
          <tbody>
            {filtered.length === 0 && (
              <tr><td colSpan={7} className="empty">[ IDLE // 当前没有下载中的任务 ]</td></tr>
            )}
            {filtered.map((item) => {
              const key = `${item.chat}-${item.id}`
              const progress = toNumber(item.download_progress)
              const done = progress >= 100
              return (
                <tr key={key}>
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
                  <td>
                    <button
                      type="button"
                      className="btn btn--ghost btn--sm"
                      style={{ height: 26, padding: '0 8px', color: 'var(--danger)' }}
                      disabled={cancellingKey === key}
                      title="取消该下载任务"
                      onClick={() => handleCancel(item)}
                    >
                      <Icon name="x" size={13} /> 取消
                    </button>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </>
  )
}
