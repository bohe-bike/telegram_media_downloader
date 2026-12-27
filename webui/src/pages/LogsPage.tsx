import { useEffect, useMemo, useRef, useState } from 'react'
import { api, AuthRequiredError } from '../api/client'
import type { LogEntry } from '../api/types'
import { Icon } from '../components/Icon'
import { MASK_TEXT, usePrivacy } from '../lib/usePrivacy'

interface Props {
  onAuthRequired: () => void
}

const LEVELS = ['ALL', 'INFO', 'SUCCESS', 'WARNING', 'ERROR'] as const

export function LogsPage({ onAuthRequired }: Props) {
  const { privacyMode } = usePrivacy()
  const [logs, setLogs] = useState<LogEntry[]>([])
  const [level, setLevel] = useState<string>('ALL')
  const [query, setQuery] = useState('')
  const [paused, setPaused] = useState(false)
  const [autoScroll, setAutoScroll] = useState(true)
  const [connected, setConnected] = useState(false)
  const [copyFeedback, setCopyFeedback] = useState('')
  const consoleRef = useRef<HTMLDivElement | null>(null)
  const copyTimerRef = useRef<number | null>(null)
  const pausedRef = useRef(false)
  const latestSeqRef = useRef(0)
  pausedRef.current = paused

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current)
    }
  }, [])

  useEffect(() => {
    let alive = true
    let es: EventSource | null = null
    let reconnectTimer: number | null = null

    function connectStream() {
      if (!alive) return
      if (es) {
        es.close()
        es = null
      }
      const nextEs = new EventSource(`/stream_logs?after_seq=${latestSeqRef.current}`, { withCredentials: true })
      es = nextEs
      nextEs.onopen = () => { if (alive) setConnected(true) }
      nextEs.onerror = () => {
        if (!alive) return
        setConnected(false)
        nextEs.close()
        if (es === nextEs) es = null
        if (reconnectTimer === null) {
          reconnectTimer = window.setTimeout(() => {
            reconnectTimer = null
            connectStream()
          }, 2000)
        }
      }
      nextEs.onmessage = (ev) => {
        if (!alive) return
        try {
          const item = JSON.parse(ev.data) as LogEntry
          if (item.seq > latestSeqRef.current) {
            latestSeqRef.current = item.seq
          }
          if (pausedRef.current) return
          setLogs((prev) => {
            if (prev.length > 0 && prev[prev.length - 1].seq >= item.seq) return prev
            const next = [...prev, item]
            return next.length > 1000 ? next.slice(next.length - 1000) : next
          })
        } catch { /* ignore malformed frame */ }
      }
    }

    async function init() {
      try {
        const res = await api.getLogs({ limit: 300 })
        if (!alive) return
        setLogs(res.logs)
        latestSeqRef.current = res.latest_seq || 0
        connectStream()
      } catch (e) {
        if (alive && e instanceof AuthRequiredError) onAuthRequired()
      }
    }

    init()
    return () => {
      alive = false
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer)
      if (es) es.close()
    }
  }, [onAuthRequired])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return logs.filter((item) => {
      if (level !== 'ALL' && item.level !== level) return false
      if (q && !item.message.toLowerCase().includes(q) && !item.module.toLowerCase().includes(q)) {
        return false
      }
      return true
    })
  }, [logs, level, query])

  useEffect(() => {
    if (!autoScroll || !consoleRef.current) return
    consoleRef.current.scrollTop = consoleRef.current.scrollHeight
  }, [filtered.length, autoScroll])

  async function handleClear() {
    try {
      await api.clearLogs()
      setLogs([])
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
    }
  }

  async function handleCopyLogs() {
    if (filtered.length === 0) return
    const text = filtered
      .map((item) => {
        const body = privacyMode ? `${MASK_TEXT}（已脱敏）` : item.message
        return `${item.time} [${item.level}] ${item.module || '系统'}: ${body}`
      })
      .join('\n')
    let copied = false
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      try {
        await navigator.clipboard.writeText(text)
        copied = true
      } catch {
        copied = false
      }
    }
    if (!copied) {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      try {
        copied = document.execCommand('copy')
      } catch {
        copied = false
      }
      document.body.removeChild(ta)
    }
    setCopyFeedback(copied ? (privacyMode ? `已复制 ${filtered.length} 行（已脱敏）` : `已复制 ${filtered.length} 行`) : '复制失败')
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current)
    copyTimerRef.current = window.setTimeout(() => setCopyFeedback(''), 2000)
  }

  return (
    <>
      <div className="topbar">
        <div className="topbar__title">
          <h1>实时日志</h1>
          <p>实时滚动日志流（最近 1000 条）</p>
        </div>
        <div className="topbar__spacer" />
        <span className={`badge ${connected && !paused ? 'badge--done' : 'badge--retrying'}`}>
          <i className="dot" />
          {paused ? '已暂停' : connected ? '实时连接中' : '重连中…'}
        </span>
        {copyFeedback && (
          <span className="mono" style={{ fontSize: 12, color: 'var(--primary-on)' }}>{copyFeedback}</span>
        )}
        <button className="btn btn--sm" disabled={filtered.length === 0} onClick={() => void handleCopyLogs()}>
          <Icon name="copy" size={13} /> {privacyMode ? '脱敏复制' : '复制日志'}
        </button>
        <button className="btn btn--sm" onClick={() => setPaused((p) => !p)}>
          <Icon name={paused ? 'play' : 'pause'} size={13} /> {paused ? '恢复滚动' : '暂停接收'}
        </button>
        <button className="btn btn--ghost btn--sm" onClick={handleClear}>
          <Icon name="trash" size={13} /> 清屏
        </button>
      </div>

      <div className="toolbar">
        <div className="subnav" style={{ marginBottom: 0 }}>
          {LEVELS.map((lv) => (
            <button
              key={lv}
              type="button"
              className={`subnav__btn ${level === lv ? 'is-active' : ''}`}
              style={{ height: 30, padding: '0 10px' }}
              onClick={() => setLevel(lv)}
            >
              {lv}
            </button>
          ))}
        </div>
        <input
          className="field mono"
          style={{ width: 240, height: 34, fontSize: 12 }}
          placeholder="搜索日志关键字或模块..."
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <label className="check-line" style={{ fontSize: 12, color: 'var(--text-muted)' }}>
          <input
            type="checkbox"
            className="rowcheck"
            checked={autoScroll}
            onChange={(e) => setAutoScroll(e.target.checked)}
          />
          自动滚动到底部
        </label>
        <span className="toolbar__spacer" />
        <span className="mono muted" style={{ fontSize: 11 }}>{filtered.length} 行</span>
      </div>

      <div className="log-console" ref={consoleRef}>
        {filtered.length === 0 ? (
          <div className="empty">等待后端输出日志…</div>
        ) : (
          filtered.map((item) => (
            <div key={item.seq} className="log-line">
              <span className="faint">{item.time}</span>
              <span className={`log-lvl log-lvl--${item.level}`}>{item.level}</span>
              <span className="muted log-mod" style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={item.module}>
                {item.module || '系统'}
              </span>
              <span>{privacyMode ? `${MASK_TEXT}（已开启隐私模式，关闭后显示日志原文）` : item.message}</span>
            </div>
          ))
        )}
      </div>
    </>
  )
}
