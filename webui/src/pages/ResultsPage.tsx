import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, AuthRequiredError } from '../api/client'
import type {
  DownloadHistoryResponse,
  DownloadItem,
  FingerprintsResponse,
  OrganizeHistoryResponse,
} from '../api/types'
import { Icon } from '../components/Icon'
import { DownloadBadge } from '../components/Badges'
import { channelColor, fileKind, fileTag } from '../lib/format'
import { MASK_TEXT, usePrivacy } from '../lib/usePrivacy'

interface Props {
  onAuthRequired: () => void
}

type ResultsTab = 'session' | 'archive' | 'organize' | 'dedup'

function formatTs(ts: number): string {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}

function ArchiveStatusBadge({ status }: { status: string }) {
  if (status === 'duplicate') {
    return <span className="badge badge--planned"><i className="dot" />去重跳过</span>
  }
  if (status === 'success' || status === 'failed' || status === 'skipped') {
    return <DownloadBadge status={status} />
  }
  if (status === 'done') {
    return <span className="badge badge--done"><i className="dot" />已整理</span>
  }
  return <span className="badge badge--skipped"><i className="dot" />{status}</span>
}

export function ResultsPage({ onAuthRequired }: Props) {
  const { privacyMode } = usePrivacy()
  const [tab, setTab] = useState<ResultsTab>('session')
  const [items, setItems] = useState<DownloadItem[]>([])
  const [channel, setChannel] = useState('all')
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [retryingKey, setRetryingKey] = useState('')
  const [toast, setToast] = useState('')

  // SQLite 持久下载历史
  const [dlHistory, setDlHistory] = useState<DownloadHistoryResponse | null>(null)
  const [histStatus, setHistStatus] = useState('all')
  const [histChat, setHistChat] = useState('all')
  const [histQuery, setHistQuery] = useState('')
  const [histPage, setHistPage] = useState(0)

  // SQLite 整理流水
  const [orgHistory, setOrgHistory] = useState<OrganizeHistoryResponse | null>(null)
  const [orgQuery, setOrgQuery] = useState('')

  // SQLite 全局去重指纹库
  const [fingerprints, setFingerprints] = useState<FingerprintsResponse | null>(null)
  const [fpQuery, setFpQuery] = useState('')

  const pendingRef = useRef(false)
  const aliveRef = useRef(true)

  const loadSession = useCallback(async () => {
    if (pendingRef.current) return
    pendingRef.current = true
    try {
      const list = await api.getDownloadList(true)
      if (aliveRef.current) setItems(list)
    } catch (e) {
      if (aliveRef.current && e instanceof AuthRequiredError) onAuthRequired()
    } finally {
      pendingRef.current = false
      if (aliveRef.current) setLoading(false)
    }
  }, [onAuthRequired])

  const loadArchive = useCallback(async () => {
    try {
      const res = await api.getDownloadHistory({
        status: histStatus,
        chat: histChat,
        q: histQuery,
        limit: 50,
        offset: histPage * 50,
      })
      if (aliveRef.current) setDlHistory(res)
    } catch (e) {
      if (aliveRef.current && e instanceof AuthRequiredError) onAuthRequired()
    }
  }, [histStatus, histChat, histQuery, histPage, onAuthRequired])

  const loadOrgHistory = useCallback(async () => {
    try {
      const res = await api.getOrganizeHistory({ q: orgQuery, limit: 100 })
      if (aliveRef.current) setOrgHistory(res)
    } catch (e) {
      if (aliveRef.current && e instanceof AuthRequiredError) onAuthRequired()
    }
  }, [orgQuery, onAuthRequired])

  const loadFingerprints = useCallback(async () => {
    try {
      const res = await api.getFingerprints(fpQuery, 100)
      if (aliveRef.current) setFingerprints(res)
    } catch (e) {
      if (aliveRef.current && e instanceof AuthRequiredError) onAuthRequired()
    }
  }, [fpQuery, onAuthRequired])

  useEffect(() => {
    aliveRef.current = true
    loadSession()
    const id = window.setInterval(loadSession, 3000)
    return () => { aliveRef.current = false; window.clearInterval(id) }
  }, [loadSession])

  useEffect(() => {
    if (tab === 'archive') loadArchive()
    else if (tab === 'organize') loadOrgHistory()
    else if (tab === 'dedup') loadFingerprints()
  }, [tab, loadArchive, loadOrgHistory, loadFingerprints])

  async function handleRefresh() {
    setRefreshing(true)
    try {
      if (tab === 'session') await loadSession()
      else if (tab === 'archive') await loadArchive()
      else if (tab === 'organize') await loadOrgHistory()
      else await loadFingerprints()
    } finally {
      if (aliveRef.current) setRefreshing(false)
    }
  }

  const channels = Array.from(new Map(items.map((i) => [i.chat, i.chat_title || i.chat])).entries())
  const filtered = channel === 'all' ? items : items.filter((i) => i.chat === channel)
  const failedItems = useMemo(() => filtered.filter((i) => i.status === 'failed'), [filtered])

  async function handleRetry(targets: DownloadItem[], key: string) {
    if (targets.length === 0) return
    setRetryingKey(key)
    setToast('')
    try {
      const res = await api.retryDownloadTasks(targets.map((t) => ({ chat: t.chat, id: t.id })))
      setToast(res.message)
      await loadSession()
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('提交重试失败')
    } finally {
      if (aliveRef.current) setRetryingKey('')
    }
  }

  async function handleDeleteFingerprint(uid: string) {
    if (!window.confirm(`确认移除指纹 ${uid}？移除后该媒体可被重新下载。`)) return
    setToast('')
    try {
      const res = await api.deleteFingerprint(uid)
      setToast(res.message)
      await loadFingerprints()
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('移除指纹失败')
    }
  }

  const totalPages = dlHistory ? Math.max(1, Math.ceil(dlHistory.total / 50)) : 1

  return (
    <>
      <div className="topbar">
        <div className="topbar__title">
          <span className="hud-kicker">历史归档</span>
          <h1>任务结果与历史归档</h1>
          <p>SESSION QUEUE · SQLITE PERSISTENT HISTORY · GLOBAL DEDUP FINGERPRINTS</p>
        </div>
        <div className="topbar__spacer" />
        {tab === 'session' && failedItems.length > 0 && (
          <button
            className="btn btn--primary btn--sm"
            disabled={retryingKey !== ''}
            onClick={() => handleRetry(failedItems, 'ALL')}
          >
            <Icon name="retry" size={14} /> 重试全部失败 ({failedItems.length})
          </button>
        )}
        <button className="btn btn--sm" onClick={handleRefresh} disabled={refreshing}>
          <Icon name="refresh" size={14} /> {refreshing ? 'SYNCING…' : '刷新'}
        </button>
      </div>

      <div className="subnav" role="tablist">
        <button className={`subnav__btn ${tab === 'session' ? 'is-active' : ''}`} onClick={() => setTab('session')}>
          本次会话 [{items.length}]
        </button>
        <button className={`subnav__btn ${tab === 'archive' ? 'is-active' : ''}`} onClick={() => setTab('archive')}>
          下载历史 {dlHistory ? `[${dlHistory.total}]` : ''}
        </button>
        <button className={`subnav__btn ${tab === 'organize' ? 'is-active' : ''}`} onClick={() => setTab('organize')}>
          整理流水 {orgHistory ? `[${orgHistory.total}]` : ''}
        </button>
        <button className={`subnav__btn ${tab === 'dedup' ? 'is-active' : ''}`} onClick={() => setTab('dedup')}>
          去重指纹库 {fingerprints ? `[${fingerprints.total}]` : ''}
        </button>
      </div>

      {toast && (
        <div className="card mono" style={{ padding: '10px 16px', marginBottom: 14, fontSize: 12, color: 'var(--accent)' }}>
          {toast}
        </div>
      )}

      {/* ==================== TAB 1: SESSION ==================== */}
      {tab === 'session' && (
        <>
          <div className="toolbar">
            <select className="field filter-select" value={channel} onChange={(e) => setChannel(e.target.value)} aria-label="按频道筛选">
              <option value="all">全部频道 ({items.length})</option>
              {channels.map(([chat, title], idx) => (
                <option key={chat} value={chat}>{privacyMode ? `频道 ${idx + 1}` : title}</option>
              ))}
            </select>
          </div>

          <div className="tablecard">
            <table className="tbl">
              <thead>
                <tr>
                  <th style={{ width: '36%' }}>文件</th>
                  <th style={{ width: '16%' }}>频道</th>
                  <th>SIZE</th>
                  <th>STATUS</th>
                  <th>原因</th>
                  <th style={{ width: 82 }}>OP</th>
                </tr>
              </thead>
              <tbody>
                {loading && items.length === 0 && (
                  <tr><td colSpan={6} className="empty">正在读取日志…</td></tr>
                )}
                {!loading && filtered.length === 0 && (
                  <tr><td colSpan={6} className="empty">暂无本次会话已完成任务</td></tr>
                )}
                {filtered.map((item) => {
                  const key = `${item.chat}-${item.id}`
                  return (
                    <tr key={key}>
                      <td>
                        <span className="fname">
                          <span className={`fname__ic ${fileKind(item.filename)}`}>{fileTag(item.filename)}</span>
                          <span className="fname__txt" title={privacyMode ? undefined : (item.save_path || item.filename)}>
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
                      <td className="num muted">{item.total_size}</td>
                      <td><DownloadBadge status={item.status} retryCount={item.retry_count} /></td>
                      <td className="muted mono" style={{ maxWidth: 240, fontSize: 12, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={item.reason}>
                        {item.reason || '—'}
                      </td>
                      <td>
                        {item.status === 'failed' ? (
                          <button
                            type="button"
                            className="btn btn--ghost btn--sm"
                            style={{ height: 26, padding: '0 8px', color: 'var(--accent)' }}
                            disabled={retryingKey !== ''}
                            onClick={() => handleRetry([item], key)}
                          >
                            <Icon name="retry" size={13} /> 重试
                          </button>
                        ) : (
                          <span className="faint mono">—</span>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </>
      )}

      {/* ==================== TAB 2: SQLITE DOWNLOAD ARCHIVE ==================== */}
      {tab === 'archive' && (
        <>
          <div className="toolbar">
            <select
              className="field filter-select"
              style={{ width: 150 }}
              value={histStatus}
              onChange={(e) => { setHistStatus(e.target.value); setHistPage(0) }}
            >
              <option value="all">全部状态</option>
              <option value="success">成功</option>
              <option value="duplicate">全局去重跳过</option>
              <option value="failed">失败</option>
              <option value="skipped">跳过</option>
            </select>
            <select
              className="field filter-select"
              value={histChat}
              onChange={(e) => { setHistChat(e.target.value); setHistPage(0) }}
            >
              <option value="all">全部频道</option>
              {(dlHistory?.channels ?? []).map((c, idx) => (
                <option key={c.chat_id} value={c.chat_id}>{privacyMode ? `频道 ${idx + 1}` : c.chat_title}</option>
              ))}
            </select>
            <input
              className="field mono"
              style={{ width: 240, height: 34, fontSize: 12 }}
              placeholder="搜索文件名、频道或原因..."
              value={histQuery}
              onChange={(e) => { setHistQuery(e.target.value); setHistPage(0) }}
            />
            <span className="toolbar__spacer" />
            <span className="mono muted" style={{ fontSize: 11 }}>
              PAGE {histPage + 1} / {totalPages}
            </span>
            <button className="btn btn--ghost btn--sm" disabled={histPage === 0} onClick={() => setHistPage((p) => Math.max(0, p - 1))}>
              上一页
            </button>
            <button className="btn btn--ghost btn--sm" disabled={histPage + 1 >= totalPages} onClick={() => setHistPage((p) => p + 1)}>
              下一页
            </button>
          </div>

          <div className="tablecard">
            <table className="tbl">
              <thead>
                <tr>
                  <th style={{ width: '32%' }}>文件</th>
                  <th style={{ width: '15%' }}>频道</th>
                  <th>SIZE</th>
                  <th>STATUS</th>
                  <th>TIME</th>
                  <th>备注</th>
                </tr>
              </thead>
              <tbody>
                {(!dlHistory || dlHistory.items.length === 0) && (
                  <tr><td colSpan={6} className="empty">SQLite 中暂无下载历史记录</td></tr>
                )}
                {dlHistory?.items.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <span className="fname">
                        <span className={`fname__ic ${fileKind(item.filename)}`}>{fileTag(item.filename)}</span>
                        <span className="fname__txt" title={privacyMode ? undefined : (item.save_path || item.filename)}>
                          {privacyMode ? MASK_TEXT : item.filename}
                        </span>
                      </span>
                    </td>
                    <td>
                      <span className="chan">
                        <i className="chan__dot" style={{ background: channelColor(item.chat_id) }} />
                        <span className="chan__name">{privacyMode ? MASK_TEXT : item.chat_title}</span>
                      </span>
                    </td>
                    <td className="num muted">{item.file_size_fmt}</td>
                    <td><ArchiveStatusBadge status={item.status} /></td>
                    <td className="mono faint" style={{ fontSize: 11 }}>{formatTs(item.created_at)}</td>
                    <td className="muted mono" style={{ maxWidth: 240, fontSize: 11, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={item.reason}>
                      {item.reason || '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {/* ==================== TAB 3: SQLITE ORGANIZE AUDIT LOG ==================== */}
      {tab === 'organize' && (
        <>
          <div className="toolbar">
            <input
              className="field mono"
              style={{ width: 260, height: 34, fontSize: 12 }}
              placeholder="搜索文件名、作者或频道..."
              value={orgQuery}
              onChange={(e) => setOrgQuery(e.target.value)}
            />
          </div>

          <div className="tablecard">
            <table className="tbl">
              <thead>
                <tr>
                  <th style={{ width: '26%' }}>文件</th>
                  <th style={{ width: '14%' }}>作者</th>
                  <th>目标路径</th>
                  <th>SIZE</th>
                  <th>TIME</th>
                </tr>
              </thead>
              <tbody>
                {(!orgHistory || orgHistory.items.length === 0) && (
                  <tr><td colSpan={5} className="empty">暂无持久化整理流水</td></tr>
                )}
                {orgHistory?.items.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <span className="fname">
                        <span className={`fname__ic ${fileKind(item.filename)}`}>{fileTag(item.filename)}</span>
                        <span className="fname__txt" title={privacyMode ? undefined : item.source}>
                          {privacyMode ? MASK_TEXT : item.filename}
                        </span>
                      </span>
                    </td>
                    <td style={{ color: 'var(--accent)' }}>
                      {privacyMode ? (item.author ? MASK_TEXT : '未整理') : (item.author || '未整理')}
                    </td>
                    <td
                      className="mono muted"
                      style={{ maxWidth: 320, fontSize: 11, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                      title={privacyMode ? undefined : item.target}
                    >
                      {privacyMode ? MASK_TEXT : item.target}
                    </td>
                    <td className="num muted">{item.file_size_fmt}</td>
                    <td className="mono faint" style={{ fontSize: 11 }}>{formatTs(item.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {/* ==================== TAB 4: GLOBAL DEDUP FINGERPRINT INDEX ==================== */}
      {tab === 'dedup' && (
        <>
          <div className="toolbar">
            <input
              className="field mono"
              style={{ width: 280, height: 34, fontSize: 12 }}
              placeholder="搜索文件名、频道或 file_unique_id..."
              value={fpQuery}
              onChange={(e) => setFpQuery(e.target.value)}
            />
            <span className="toolbar__spacer" />
            <span className="mono muted" style={{ fontSize: 11 }}>
              命中指纹将在下载前自动跳过，删除指纹后可允许重新下载
            </span>
          </div>

          <div className="tablecard">
            <table className="tbl">
              <thead>
                <tr>
                  <th style={{ width: '26%' }}>首次下载文件</th>
                  <th style={{ width: '16%' }}>来源频道</th>
                  <th>指纹</th>
                  <th>SIZE</th>
                  <th>FIRST SEEN</th>
                  <th style={{ width: 70 }}>OP</th>
                </tr>
              </thead>
              <tbody>
                {(!fingerprints || fingerprints.items.length === 0) && (
                  <tr><td colSpan={6} className="empty">指纹库为空，下载成功后会自动索引</td></tr>
                )}
                {fingerprints?.items.map((fp) => (
                  <tr key={fp.file_unique_id}>
                    <td>
                      <span className="fname">
                        <span className={`fname__ic ${fileKind(fp.filename)}`}>{fileTag(fp.filename)}</span>
                        <span className="fname__txt" title={privacyMode ? undefined : (fp.save_path || fp.filename)}>
                          {privacyMode ? MASK_TEXT : fp.filename}
                        </span>
                      </span>
                    </td>
                    <td>{privacyMode ? MASK_TEXT : (fp.chat_title || fp.chat_id || '—')}</td>
                    <td className="mono" style={{ fontSize: 11, color: 'var(--accent)' }} title={privacyMode ? undefined : (fp.sha256 ? `SHA-256: ${fp.sha256}` : undefined)}>
                      {fp.file_unique_id}
                    </td>
                    <td className="num muted">{fp.file_size_fmt}</td>
                    <td className="mono faint" style={{ fontSize: 11 }}>{formatTs(fp.first_seen_at)}</td>
                    <td>
                      <button
                        type="button"
                        className="btn btn--ghost btn--sm"
                        style={{ height: 26, padding: '0 8px', color: 'var(--danger)' }}
                        title="移除去重指纹"
                        onClick={() => handleDeleteFingerprint(fp.file_unique_id)}
                      >
                        <Icon name="trash" size={13} />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  )
}
