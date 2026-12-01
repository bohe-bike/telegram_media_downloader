import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, AuthRequiredError } from '../api/client'
import type { DownloadItem } from '../api/types'
import { Icon } from '../components/Icon'
import { DownloadBadge } from '../components/Badges'
import { channelColor, fileKind, fileTag } from '../lib/format'

interface Props {
  onAuthRequired: () => void
}

export function ResultsPage({ onAuthRequired }: Props) {
  const [items, setItems] = useState<DownloadItem[]>([])
  const [channel, setChannel] = useState('all')
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [retryingKey, setRetryingKey] = useState('')
  const [toast, setToast] = useState('')
  const pendingRef = useRef(false)
  const aliveRef = useRef(true)

  const load = useCallback(async () => {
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

  useEffect(() => {
    aliveRef.current = true
    load()
    const id = window.setInterval(load, 3000)
    return () => { aliveRef.current = false; window.clearInterval(id) }
  }, [load])

  async function handleRefresh() {
    setRefreshing(true)
    try {
      await load()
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
      await load()
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('提交重试失败')
    } finally {
      if (aliveRef.current) setRetryingKey('')
    }
  }

  return (
    <>
      <div className="topbar">
        <div className="topbar__title">
          <span className="hud-kicker">SYS // 02 · ARCHIVE LOG</span>
          <h1>任务结果</h1>
          <p>COMPLETED SESSION QUEUE · NEWEST FIRST</p>
        </div>
        <div className="topbar__spacer" />
        {failedItems.length > 0 && (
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

      <div className="toolbar">
        <select className="field filter-select" value={channel} onChange={(e) => setChannel(e.target.value)}>
          <option value="all">全部频道 ({items.length})</option>
          {channels.map(([chat, title]) => (
            <option key={chat} value={chat}>{title}</option>
          ))}
        </select>
        <span className="toolbar__spacer" />
        {toast && <span className="mono" style={{ fontSize: 12, color: 'var(--accent)' }}>{toast}</span>}
      </div>

      <div className="tablecard">
        <table className="tbl">
          <thead>
            <tr>
              <th style={{ width: '36%' }}>PAYLOAD // 文件</th>
              <th style={{ width: '16%' }}>CHANNEL // 频道</th>
              <th>SIZE</th>
              <th>STATUS</th>
              <th>DIAGNOSTIC // 原因</th>
              <th style={{ width: 82 }}>OP</th>
            </tr>
          </thead>
          <tbody>
            {loading && items.length === 0 && (
              <tr><td colSpan={6} className="empty">[ LOADING // 正在读取日志… ]</td></tr>
            )}
            {!loading && filtered.length === 0 && (
              <tr><td colSpan={6} className="empty">[ EMPTY // 暂无已完成的任务 ]</td></tr>
            )}
            {filtered.map((item) => {
              const key = `${item.chat}-${item.id}`
              return (
                <tr key={key}>
                  <td>
                    <span className="fname">
                      <span className={`fname__ic ${fileKind(item.filename)}`}>{fileTag(item.filename)}</span>
                      <span className="fname__txt" title={item.save_path || item.filename}>{item.filename}</span>
                    </span>
                  </td>
                  <td>
                    <span className="chan">
                      <i className="chan__dot" style={{ background: channelColor(item.chat) }} />
                      <span className="chan__name">{item.chat_title || item.chat}</span>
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
  )
}
