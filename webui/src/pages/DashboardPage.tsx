import { useCallback, useEffect, useRef, useState } from 'react'
import { api, AuthRequiredError } from '../api/client'
import type { AnalyticsResponse, DiskStatus, DownloadItem, DownloadSummary } from '../api/types'
import { Icon } from '../components/Icon'
import { DownloadBadge } from '../components/Badges'
import { baseName, channelColor, fileKind, fileTag, toNumber } from '../lib/format'
import { MASK_TEXT, usePrivacy } from '../lib/usePrivacy'

interface Props {
  speed: string
  uploadSpeed: string
  diskStatus?: DiskStatus
  onSummary: (s: DownloadSummary) => void
  onStateChange: (s: 'pause' | 'continue') => void
  downloadState: 'pause' | 'continue'
  onAuthRequired: () => void
}

const EMPTY: DownloadSummary = { total: 0, queued: 0, retrying: 0, downloading: 0, success: 0, failed: 0, skipped: 0 }

export function DashboardPage({ speed, uploadSpeed, diskStatus, onSummary, onStateChange, downloadState, onAuthRequired }: Props) {
  const { privacyMode } = usePrivacy()
  const [summary, setSummary] = useState<DownloadSummary>(EMPTY)
  const [items, setItems] = useState<DownloadItem[]>([])
  const [channel, setChannel] = useState('all')
  const [toggling, setToggling] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [cancellingKey, setCancellingKey] = useState('')
  const [toast, setToast] = useState('')
  const [analytics, setAnalytics] = useState<AnalyticsResponse | null>(null)
  const [showNewTask, setShowNewTask] = useState(false)
  const [taskMode, setTaskMode] = useState<'links' | 'range' | 'metube'>('links')
  const [taskLinks, setTaskLinks] = useState('')
  const [taskTarget, setTaskTarget] = useState('')
  const [taskStartId, setTaskStartId] = useState('')
  const [taskEndId, setTaskEndId] = useState('')
  const [taskLimit, setTaskLimit] = useState('')
  const [taskFilter, setTaskFilter] = useState('')
  const [metubeUrls, setMetubeUrls] = useState('')
  const [metubeFormat, setMetubeFormat] = useState('any')
  const [metubeQuality, setMetubeQuality] = useState('best')
  const [metubeFolder, setMetubeFolder] = useState('')
  const [submittingTask, setSubmittingTask] = useState(false)
  const [taskError, setTaskError] = useState('')
  const pendingRef = useRef(false)
  const aliveRef = useRef(true)

  const loadAnalytics = useCallback(async () => {
    try {
      const data = await api.getAnalytics(7)
      if (aliveRef.current) setAnalytics(data)
    } catch (e) {
      if (aliveRef.current && e instanceof AuthRequiredError) onAuthRequired()
    }
  }, [onAuthRequired])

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
    loadAnalytics()
    const id = window.setInterval(fetchData, 1000)
    const aid = window.setInterval(loadAnalytics, 15000)
    return () => {
      aliveRef.current = false
      window.clearInterval(id)
      window.clearInterval(aid)
    }
  }, [fetchData, loadAnalytics])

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

  async function handleCreateTask(e: React.FormEvent) {
    e.preventDefault()
    setSubmittingTask(true)
    setTaskError('')
    try {
      if (taskMode === 'metube') {
        const urls = metubeUrls
          .split(/\r?\n/)
          .map((s) => s.trim())
          .filter(Boolean)
        const res = await api.addMeTubeDownload({
          urls,
          format: metubeFormat,
          quality: metubeQuality,
          folder: metubeFolder.trim(),
        })
        if (!res.ok) {
          setTaskError(res.message)
        } else {
          setToast(res.message)
          setShowNewTask(false)
          setMetubeUrls('')
          setMetubeFolder('')
        }
        return
      }
      const payload =
        taskMode === 'links'
          ? {
              mode: 'links' as const,
              links: taskLinks
                .split(/\r?\n/)
                .map((s) => s.trim())
                .filter(Boolean),
            }
          : {
              mode: 'range' as const,
              target: taskTarget.trim(),
              start_id: Number(taskStartId) || 0,
              end_id: Number(taskEndId) || 0,
              limit: Number(taskLimit) || 0,
              download_filter: taskFilter.trim(),
            }
      const res = await api.createDownloadTask(payload)
      if (!res.ok) {
        setTaskError(res.message)
      } else {
        setToast(res.message)
        setShowNewTask(false)
        setTaskLinks('')
        setTaskTarget('')
        setTaskStartId('')
        setTaskEndId('')
        setTaskLimit('')
        setTaskFilter('')
        await fetchData()
      }
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setTaskError('提交任务失败，请检查服务日志')
    } finally {
      if (aliveRef.current) setSubmittingTask(false)
    }
  }

  const isPaused = downloadState === 'continue'

  return (
    <>
      <div className="topbar">
        <div className="topbar__title">
          <span className="hud-kicker">实时监控</span>
          <h1>下载任务面板</h1>
          <p>下载进度、速率与存储空间概览</p>
        </div>
        <div className="topbar__spacer" />
        {diskStatus && diskStatus.ok && (
          <div
            className="mono"
            title={`本地下载目录磁盘：剩余 ${diskStatus.free_gb.toFixed(1)} GB / 共 ${diskStatus.total_gb.toFixed(1)} GB（已用 ${diskStatus.used_pct}%）`}
            style={{
              padding: '6px 10px',
              borderRadius: 'var(--radius-pill)',
              border: `1px solid ${diskStatus.low || diskStatus.paused_by_guard ? 'var(--danger)' : 'var(--line)'}`,
              background: diskStatus.low || diskStatus.paused_by_guard ? 'var(--danger-soft)' : 'var(--surface)',
              color: diskStatus.low || diskStatus.paused_by_guard ? 'var(--danger)' : 'var(--text-muted)',
              fontSize: 12,
              whiteSpace: 'nowrap',
            }}
          >
            剩余空间 {diskStatus.free_gb.toFixed(1)} GB
          </div>
        )}
        <div className="speed" title="实时传输速率">
          <span className={`speed__pulse ${isPaused ? 'is-paused' : ''}`} />
          <b>↓ {speed}</b>
          <span>↑ {uploadSpeed}</span>
        </div>
        <button
          className="btn"
          onClick={() => { setTaskError(''); setShowNewTask(true) }}
        >
          <Icon name="plus" size={15} /> 新建任务
        </button>
        <button className="btn btn--primary" onClick={toggleState} disabled={toggling}>
          {downloadState === 'pause'
            ? <><Icon name="pause" /> 暂停全部</>
            : <><Icon name="arrow-right" /> 继续下载</>}
        </button>
      </div>

      {diskStatus && (diskStatus.low || diskStatus.paused_by_guard) && (
        <div
          className="card mono"
          style={{
            padding: '12px 16px',
            marginBottom: 16,
            borderColor: 'var(--danger)',
            background: 'var(--danger-soft)',
            color: 'var(--danger)',
            fontSize: 12.5,
          }}
        >
          磁盘告警：本地磁盘剩余空间仅 {diskStatus.free_gb.toFixed(2)} GB（阈值 {diskStatus.min_free_gb} GB）
          {diskStatus.paused_by_guard
            ? `，已自动暂停下载队列；清理或整理释放至 >= ${diskStatus.resume_free_gb} GB 后自动恢复`
            : '，请尽快执行整理或清理空间'}
        </div>
      )}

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
        <select className="field filter-select" value={channel} onChange={(e) => setChannel(e.target.value)} aria-label="按频道筛选">
          <option value="all">全部频道 ({items.length})</option>
          {channels.map(([chat, title], idx) => (
            <option key={chat} value={chat}>{privacyMode ? `频道 ${idx + 1}` : title}</option>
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
              <th style={{ width: '32%' }}>文件</th>
              <th style={{ width: '15%' }}>频道</th>
              <th style={{ width: '21%' }}>进度</th>
              <th>SIZE</th>
              <th>RATE</th>
              <th>STATUS</th>
              <th style={{ width: 76 }}>OP</th>
            </tr>
          </thead>
          <tbody>
            {filtered.length === 0 && (
              <tr><td colSpan={7} className="empty">当前没有下载中的任务</td></tr>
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
                      <span className="fname__txt" title={privacyMode ? undefined : (baseName(item.save_path) || item.filename)}>
                        {privacyMode ? MASK_TEXT : item.filename}
                      </span>
                    </span>
                  </td>
                  <td>
                    <span className="chan">
                      <i className="chan__dot" style={{ background: channelColor(item.chat) }} />
                      <span className="chan__name">{privacyMode ? MASK_TEXT : (item.chat_title || item.chat)}</span>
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

      {analytics && (
        <section className="analytics-grid">
          <div className="card" style={{ padding: '18px 20px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginBottom: 12 }}>
              <div>
                <span className="hud-kicker">近 7 日统计</span>
                <div className="mono muted" style={{ fontSize: 11, marginTop: 4 }}>
                  累计完成 <b style={{ color: 'var(--text)' }}>{analytics.totals.success}</b> ·
                  总归档 <b style={{ color: 'var(--accent)' }}>{analytics.totals.total_size_fmt}</b> ·
                  去重拦截 <b style={{ color: 'var(--success)' }}>{analytics.totals.dedup_saved_count}</b>（省 {analytics.totals.dedup_saved_fmt}）
                </div>
              </div>
              <div className="mono" style={{ display: 'flex', gap: 12, fontSize: 11, color: 'var(--text-muted)' }}>
                <span><i style={{ display: 'inline-block', width: 8, height: 8, background: 'var(--accent)', marginRight: 5 }} />下载</span>
                <span><i style={{ display: 'inline-block', width: 8, height: 8, background: 'var(--success)', marginRight: 5 }} />整理</span>
              </div>
            </div>

            {(() => {
              const peak = Math.max(1, ...analytics.daily.map((d) => Math.max(d.success, d.organized)))
              return (
                <div className="hud-chart">
                  {analytics.daily.map((d) => {
                    const dlH = d.success > 0 ? Math.max(8, Math.round((d.success / peak) * 100)) : 2
                    const orgH = d.organized > 0 ? Math.max(8, Math.round((d.organized / peak) * 100)) : 2
                    return (
                      <div
                        key={d.date}
                        className="hud-chart__col"
                        title={`${d.date}\n下载成功: ${d.success}\n整理完成: ${d.organized}\n全局去重拦截: ${d.duplicate}\n失败: ${d.failed}`}
                      >
                        <span className="hud-chart__val">{d.success + d.organized > 0 ? `${d.success}/${d.organized}` : '—'}</span>
                        <div className="hud-chart__bars">
                          <span className="hud-chart__bar hud-chart__bar--dl" style={{ height: `${dlH}%`, opacity: d.success > 0 ? 1 : 0.2 }} />
                          <span className="hud-chart__bar hud-chart__bar--org" style={{ height: `${orgH}%`, opacity: d.organized > 0 ? 1 : 0.2 }} />
                        </div>
                        <span className="hud-chart__lbl">{d.label}</span>
                      </div>
                    )
                  })}
                </div>
              )
            })()}
          </div>

          <div className="card" style={{ padding: '18px 20px', display: 'flex', flexDirection: 'column', justifyContent: 'space-between' }}>
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
                <span className="hud-kicker">频道排行</span>
                <span className="mono faint" style={{ fontSize: 11 }}>FP [{analytics.totals.unique_fingerprints}]</span>
              </div>
              {analytics.top_channels.length === 0 ? (
                <div className="empty" style={{ padding: '32px 10px' }}>[ NO ARCHIVE DATA ]</div>
              ) : (
                <div className="rank-list">
                  {(() => {
                    const maxCnt = Math.max(1, ...analytics.top_channels.map((c) => c.count))
                    return analytics.top_channels.map((ch) => (
                      <div key={ch.chat_id}>
                        <div className="rank-item__top">
                          <span className="rank-item__name" title={privacyMode ? undefined : ch.chat_title}>
                            <i className="chan__dot" style={{ display: 'inline-block', marginRight: 7, background: channelColor(ch.chat_id) }} />
                            {privacyMode ? MASK_TEXT : ch.chat_title}
                          </span>
                          <span className="mono muted" style={{ fontSize: 11, flexShrink: 0 }}>
                            {ch.count} · {ch.size_fmt}
                          </span>
                        </div>
                        <div className="progress" style={{ height: 5 }}>
                          <div className="progress__bar" style={{ width: `${Math.round((ch.count / maxCnt) * 100)}%` }} />
                        </div>
                      </div>
                    ))
                  })()}
                </div>
              )}
            </div>
            <div className="mono faint" style={{ fontSize: 11, paddingTop: 12, marginTop: 12, borderTop: '1px solid var(--line-soft)', display: 'flex', justifyContent: 'space-between' }}>
              <span>已整理</span>
              <b style={{ color: 'var(--success)' }}>{analytics.totals.organized_done} 项</b>
            </div>
          </div>
        </section>
      )}

      {showNewTask && (
        <div className="hud-modal-backdrop" onClick={() => !submittingTask && setShowNewTask(false)}>
          <form className="card hud-modal" onClick={(e) => e.stopPropagation()} onSubmit={handleCreateTask}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
              <div>
                <span className="hud-kicker">新建下载任务</span>
                <h2 className="display" style={{ margin: '6px 0 0', fontSize: 20 }}>下发下载任务</h2>
              </div>
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => setShowNewTask(false)}>
                <Icon name="x" size={15} />
              </button>
            </div>

            <div className="subnav" style={{ marginBottom: 16 }}>
              <button
                type="button"
                className={`subnav__btn ${taskMode === 'links' ? 'is-active' : ''}`}
                onClick={() => setTaskMode('links')}
              >
                粘贴消息链接
              </button>
              <button
                type="button"
                className={`subnav__btn ${taskMode === 'range' ? 'is-active' : ''}`}
                onClick={() => setTaskMode('range')}
              >
                频道范围扫描
              </button>
              <button
                type="button"
                className={`subnav__btn ${taskMode === 'metube' ? 'is-active' : ''}`}
                onClick={() => setTaskMode('metube')}
              >
                YouTube / MeTube
              </button>
            </div>

            {taskMode === 'links' ? (
              <div className="form-row">
                <label>Telegram 消息链接（支持多条，每行一条；YouTube 等外部链接会自动转给 MeTube）</label>
                <textarea
                  className="field mono"
                  rows={5}
                  style={{ height: 'auto', padding: '10px 12px', resize: 'vertical' }}
                  placeholder={'https://t.me/channel_name/123\nhttps://t.me/c/1234567890/456'}
                  value={taskLinks}
                  onChange={(e) => setTaskLinks(e.target.value)}
                  autoFocus
                />
              </div>
            ) : taskMode === 'metube' ? (
              <>
                <div className="form-row">
                  <label>YouTube / yt-dlp 视频链接（支持 YouTube、B站、X 等，每行一条）</label>
                  <textarea
                    className="field mono"
                    rows={4}
                    style={{ height: 'auto', padding: '10px 12px', resize: 'vertical' }}
                    placeholder={'https://www.youtube.com/watch?v=...\nhttps://youtu.be/...'}
                    value={metubeUrls}
                    onChange={(e) => setMetubeUrls(e.target.value)}
                    autoFocus
                  />
                </div>
                <div className="form-two">
                  <div className="form-row">
                    <label>输出格式</label>
                    <select className="field" value={metubeFormat} onChange={(e) => setMetubeFormat(e.target.value)}>
                      <option value="any">原画视频 (any)</option>
                      <option value="mp4">视频 (MP4)</option>
                      <option value="mp3">仅音频 (MP3)</option>
                      <option value="m4a">仅音频 (M4A)</option>
                      <option value="flac">无损音频 (FLAC)</option>
                    </select>
                  </div>
                  <div className="form-row">
                    <label>画质偏好</label>
                    <select className="field" value={metubeQuality} onChange={(e) => setMetubeQuality(e.target.value)}>
                      <option value="best">最高 (best)</option>
                      <option value="2160">4K (2160p)</option>
                      <option value="1080">1080p</option>
                      <option value="720">720p</option>
                    </select>
                  </div>
                </div>
                <div className="form-row">
                  <label>MeTube 子目录（可选，留空保存到根目录）</label>
                  <input
                    className="field mono"
                    placeholder="留空即可（建议开启 writeinfojson 自动识别频道作者）"
                    value={metubeFolder}
                    onChange={(e) => setMetubeFolder(e.target.value)}
                  />
                </div>
              </>
            ) : (
              <>
                <div className="form-row">
                  <label>频道链接、@用户名或 Chat ID</label>
                  <input
                    className="field mono"
                    placeholder="https://t.me/c/1234567890 或 @channel 或 -1001234567890"
                    value={taskTarget}
                    onChange={(e) => setTaskTarget(e.target.value)}
                    autoFocus
                  />
                </div>
                <div className="form-two">
                  <div className="form-row">
                    <label>起始消息 ID（可选）</label>
                    <input type="number" min={0} className="field mono" placeholder="0 = 从头" value={taskStartId} onChange={(e) => setTaskStartId(e.target.value)} />
                  </div>
                  <div className="form-row">
                    <label>结束消息 ID（0 表示到最新）</label>
                    <input type="number" min={0} className="field mono" placeholder="0 = 到最新" value={taskEndId} onChange={(e) => setTaskEndId(e.target.value)} />
                  </div>
                </div>
                <div className="form-two">
                  <div className="form-row">
                    <label>最大条数（可选）</label>
                    <input type="number" min={0} className="field mono" placeholder="0 = 不限" value={taskLimit} onChange={(e) => setTaskLimit(e.target.value)} />
                  </div>
                  <div className="form-row">
                    <label>过滤条件（可选）</label>
                    <input className="field mono" placeholder="如 media_file_size >= 10MB" value={taskFilter} onChange={(e) => setTaskFilter(e.target.value)} />
                  </div>
                </div>
              </>
            )}

            {taskError && (
              <div className="mono" style={{ padding: '10px 12px', marginBottom: 14, border: '1px solid var(--danger)', background: 'var(--danger-soft)', color: 'var(--danger)', fontSize: 12 }}>
                [ERROR] {taskError}
              </div>
            )}

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, marginTop: 6 }}>
              <button type="button" className="btn btn--ghost" disabled={submittingTask} onClick={() => setShowNewTask(false)}>
                取消
              </button>
              <button type="submit" className="btn btn--primary" disabled={submittingTask}>
                <Icon name="send" size={14} /> {submittingTask ? 'DISPATCHING…' : '立即入队'}
              </button>
            </div>
          </form>
        </div>
      )}
    </>
  )
}
