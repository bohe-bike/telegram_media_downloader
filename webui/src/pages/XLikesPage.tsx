import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ChangeEvent, CSSProperties, FormEvent } from 'react'
import { api, AuthRequiredError } from '../api/client'
import type {
  XLikesActionResult,
  XLikesArchiveStats,
  XLikesCookieStatus,
  XLikesSyncStatus,
  XLikesTweetItem,
  XLikesTweetsResponse,
} from '../api/types'
import { Icon } from '../components/Icon'
import { MASK_TEXT, usePrivacy } from '../lib/usePrivacy'

interface Props {
  onAuthRequired: () => void
}

type PageTab = 'sync' | 'auth' | 'tweets'
type CookieMode = 'tokens' | 'txt'
type NoticeKind = 'info' | 'success' | 'warning' | 'error'

interface Notice {
  kind: NoticeKind
  text: string
}

interface LogClearMarker {
  count: number
  tail: string
}

interface ArchiveImportSummary {
  ok: boolean
  message: string
  imported?: number
  skipped?: number
  total?: number
}

const PAGE_SIZE = 50
const POLL_RUNNING_MS = 1500
const POLL_IDLE_MS = 10000
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/

const PHASE_META: Record<string, { label: string; badgeClass: string }> = {
  idle: { label: '空闲', badgeClass: 'badge--queued' },
  scanning: { label: '扫描统计中', badgeClass: 'badge--downloading' },
  downloading: { label: '正在下载', badgeClass: 'badge--downloading' },
  done: { label: '已完成', badgeClass: 'badge--done' },
  stopped: { label: '已停止', badgeClass: 'badge--retrying' },
  error: { label: '异常结束', badgeClass: 'badge--failed' },
}

function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes) || bytes <= 0) {
    return '0 B'
  }
  const units = ['B', 'KB', 'MB', 'GB']
  let val = bytes
  let idx = 0
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024
    idx += 1
  }
  return `${idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`
}

function formatTimestamp(ts: number | string | null | undefined): string {
  if (!ts) return '—'
  if (typeof ts === 'number') {
    if (!Number.isFinite(ts) || ts <= 0) return '—'
    const ms = ts > 1e12 ? ts : ts * 1000
    const d = new Date(ms)
    return Number.isNaN(d.getTime()) ? '—' : d.toLocaleString('zh-CN', { hour12: false })
  }
  const d = new Date(ts)
  return Number.isNaN(d.getTime()) ? String(ts) : d.toLocaleString('zh-CN', { hour12: false })
}

function formatTweetDate(raw: string | null | undefined): string {
  const text = (raw || '').trim()
  if (!text) return '—'
  const direct = text.match(/^(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?/)
  if (direct) {
    return direct[2] ? `${direct[1]} ${direct[2]}` : direct[1]
  }
  const parsed = new Date(text)
  if (!Number.isNaN(parsed.getTime())) {
    return parsed.toLocaleString('zh-CN', {
      hour12: false,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    })
  }
  return text
}

function formatCount(n: number | null | undefined): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return '—'
  if (n >= 10000) return `${(n / 10000).toFixed(1)}w`
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`
  return String(Math.round(n))
}

function safeExternalUrl(raw: string | null | undefined): string | null {
  if (!raw) return null
  try {
    const parsed = new URL(raw.trim())
    if (parsed.protocol === 'https:') {
      return parsed.toString()
    }
  } catch {
    return null
  }
  return null
}

function getCookieStateMeta(cookies: XLikesCookieStatus | undefined): {
  label: string
  detail: string
  dotColor: string
  badgeClass: string
} {
  if (!cookies) {
    return {
      label: '读取中…',
      detail: '检测中',
      dotColor: 'var(--text-faint)',
      badgeClass: 'badge--queued',
    }
  }
  if (cookies.source === 'browser' || (!cookies.exists && Boolean(cookies.browser_mode))) {
    const browserLabel = cookies.browser_mode ? `（${cookies.browser_mode}）` : ''
    return {
      label: '浏览器直读模式',
      detail: `直读${browserLabel}`,
      dotColor: 'var(--info)',
      badgeClass: 'badge--planned',
    }
  }
  if (cookies.ready) {
    return {
      label: '已就绪',
      detail: 'auth_token + ct0 完整',
      dotColor: 'var(--success)',
      badgeClass: 'badge--done',
    }
  }
  if (cookies.exists) {
    const missing: string[] = []
    if (!cookies.has_auth_token) missing.push('auth_token')
    if (!cookies.has_ct0) missing.push('ct0')
    return {
      label: '字段缺失',
      detail: missing.length > 0 ? `缺少 ${missing.join(' / ')}` : 'Cookie 不完整',
      dotColor: 'var(--warning)',
      badgeClass: 'badge--retrying',
    }
  }
  return {
    label: '缺失',
    detail: '未配置 Cookie',
    dotColor: 'var(--danger)',
    badgeClass: 'badge--failed',
  }
}

function noticeStyle(kind: NoticeKind): CSSProperties {
  if (kind === 'success') {
    return {
      background: 'var(--success-soft)',
      borderColor: 'var(--success)',
      color: 'var(--success)',
    }
  }
  if (kind === 'warning') {
    return {
      background: 'var(--warning-soft)',
      borderColor: 'var(--warning-border)',
      color: 'var(--warning)',
    }
  }
  if (kind === 'error') {
    return {
      background: 'var(--danger-soft)',
      borderColor: 'var(--danger)',
      color: 'var(--danger)',
    }
  }
  return {
    background: 'var(--info-soft)',
    borderColor: 'var(--info)',
    color: 'var(--info)',
  }
}

function getLogLineColor(line: string): string {
  const lower = line.toLowerCase()
  if (line.includes('[异常]') || line.includes('[认证错误]') || line.includes('[代理错误]') || lower.includes('error') || lower.includes('401') || lower.includes('403')) {
    return 'var(--danger)'
  }
  if (line.includes('[限速提示]') || lower.includes('429') || lower.includes('warning') || lower.includes('rate limit')) {
    return 'var(--warning)'
  }
  if (line.includes('[扫描]') || line.includes('[下载]') || line.startsWith('---')) {
    return 'var(--primary-on)'
  }
  if (line.startsWith('# ')) {
    return 'var(--text-faint)'
  }
  return 'var(--text)'
}

function copyTextFallback(text: string): boolean {
  const textarea = document.createElement('textarea')
  textarea.value = text
  textarea.setAttribute('readonly', 'true')
  textarea.style.position = 'fixed'
  textarea.style.left = '-9999px'
  textarea.style.top = '0'
  document.body.appendChild(textarea)
  textarea.select()
  let ok = false
  try {
    ok = document.execCommand('copy')
  } catch {
    ok = false
  } finally {
    document.body.removeChild(textarea)
  }
  return ok
}

function getPhaseInfo(status: XLikesSyncStatus | null): { label: string; badgeClass: string } {
  if (!status) return { label: '读取中…', badgeClass: 'badge--queued' }
  const raw = (status.phase || (status.running ? 'downloading' : 'idle')).trim()
  return PHASE_META[raw] || { label: raw || '空闲', badgeClass: status.running ? 'badge--downloading' : 'badge--queued' }
}

function formatErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof Error && err.message) return err.message
  return fallback
}

function computeVisibleLogs(logs: string[], marker: LogClearMarker | null): string[] {
  if (!marker) return logs
  if (logs.length === 0) return []
  if (marker.count > 0 && logs.length >= marker.count && logs[marker.count - 1] === marker.tail) {
    return logs.slice(marker.count)
  }
  if (marker.tail) {
    const idx = logs.lastIndexOf(marker.tail)
    if (idx >= 0) {
      return logs.slice(idx + 1)
    }
  }
  return logs
}

export function XLikesPage({ onAuthRequired }: Props) {
  const { privacyMode } = usePrivacy()
  const [tab, setTab] = useState<PageTab>('sync')
  const [status, setStatus] = useState<XLikesSyncStatus | null>(null)
  const [statusLoading, setStatusLoading] = useState(true)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [busy, setBusy] = useState('')
  const [pageVisible, setPageVisible] = useState<boolean>(
    () => (typeof document !== 'undefined' ? !document.hidden : true),
  )

  // Tab 1: 同步参数
  const [since, setSince] = useState('')
  const [until, setUntil] = useState('')
  const [skipPosts, setSkipPosts] = useState('0')
  const [maxPosts, setMaxPosts] = useState('80')
  const [videoOnly, setVideoOnly] = useState(true)
  const [fastStop, setFastStop] = useState(false)
  const [scanFirst, setScanFirst] = useState(true)
  const [autoScroll, setAutoScroll] = useState(true)
  const [logClearMarker, setLogClearMarker] = useState<LogClearMarker | null>(null)
  const [copyFeedback, setCopyFeedback] = useState('')
  const [showInstallGuide, setShowInstallGuide] = useState(false)

  // Tab 2: Cookie 与去重库
  const [cookieMode, setCookieMode] = useState<CookieMode>('tokens')
  const [authToken, setAuthToken] = useState('')
  const [ct0, setCt0] = useState('')
  const [cookiesTxt, setCookiesTxt] = useState('')
  const [cookieFeedback, setCookieFeedback] = useState<Notice | null>(null)
  const [archiveResult, setArchiveResult] = useState<ArchiveImportSummary | null>(null)

  // Tab 3: 点赞索引
  const [tweetsData, setTweetsData] = useState<XLikesTweetsResponse | null>(null)
  const [tweetsLoading, setTweetsLoading] = useState(false)
  const [tweetInput, setTweetInput] = useState('')
  const [tweetQuery, setTweetQuery] = useState('')
  const [tweetPage, setTweetPage] = useState(0)

  const aliveRef = useRef(true)
  const statusInFlightRef = useRef(false)
  const logConsoleRef = useRef<HTMLDivElement | null>(null)
  const archiveInputRef = useRef<HTMLInputElement | null>(null)
  const copyTimerRef = useRef<number | null>(null)

  const applyActionStatus = useCallback((res: XLikesActionResult) => {
    if (res.status) {
      setStatus(res.status)
      return
    }
    if (res.cookies || res.archive) {
      setStatus((prev) => {
        if (!prev) return prev
        return {
          ...prev,
          ...(res.cookies ? { cookies: res.cookies } : {}),
          ...(res.archive ? { archive: res.archive } : {}),
        }
      })
    }
  }, [])

  const loadStatus = useCallback(
    async (manual = false) => {
      if (statusInFlightRef.current && !manual) return
      statusInFlightRef.current = true
      try {
        const next = await api.getXLikesStatus()
        if (!aliveRef.current) return
        setStatus(next)
        if (manual) {
          setNotice({ kind: 'info', text: '状态已刷新' })
        }
      } catch (e) {
        if (!aliveRef.current) return
        if (e instanceof AuthRequiredError) {
          onAuthRequired()
        } else if (manual) {
          setNotice({ kind: 'error', text: formatErrorMessage(e, '读取 X 点赞同步状态失败') })
        }
      } finally {
        statusInFlightRef.current = false
        if (aliveRef.current) {
          setStatusLoading(false)
        }
      }
    },
    [onAuthRequired],
  )

  const loadTweets = useCallback(
    async (page: number, q: string) => {
      setTweetsLoading(true)
      try {
        const res = await api.getXLikesTweets(PAGE_SIZE, page * PAGE_SIZE, q)
        if (!aliveRef.current) return
        setTweetsData(res)
      } catch (e) {
        if (!aliveRef.current) return
        if (e instanceof AuthRequiredError) {
          onAuthRequired()
        } else {
          setNotice({ kind: 'error', text: formatErrorMessage(e, '读取点赞索引失败') })
        }
      } finally {
        if (aliveRef.current) {
          setTweetsLoading(false)
        }
      }
    },
    [onAuthRequired],
  )

  useEffect(() => {
    aliveRef.current = true
    void loadStatus(false)
    return () => {
      aliveRef.current = false
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current)
      }
    }
  }, [loadStatus])

  useEffect(() => {
    function handleVisibility() {
      const visible = !document.hidden
      setPageVisible(visible)
      if (visible) {
        void loadStatus(false)
      }
    }
    document.addEventListener('visibilitychange', handleVisibility)
    return () => document.removeEventListener('visibilitychange', handleVisibility)
  }, [loadStatus])

  const isRunning = Boolean(status?.running)

  useEffect(() => {
    if (!pageVisible) return
    const interval = isRunning ? POLL_RUNNING_MS : POLL_IDLE_MS
    let timerId: number | null = null
    let cancelled = false

    const schedule = () => {
      timerId = window.setTimeout(async () => {
        if (cancelled) return
        await loadStatus(false)
        if (!cancelled) schedule()
      }, interval)
    }

    schedule()
    return () => {
      cancelled = true
      if (timerId !== null) {
        window.clearTimeout(timerId)
      }
    }
  }, [isRunning, pageVisible, loadStatus])

  useEffect(() => {
    if (tab !== 'tweets') return
    void loadTweets(tweetPage, tweetQuery)
  }, [tab, tweetPage, tweetQuery, loadTweets])

  const rawLogs = status?.logs ?? []
  const visibleLogs = useMemo(
    () => computeVisibleLogs(rawLogs, logClearMarker),
    [rawLogs, logClearMarker],
  )

  useEffect(() => {
    if (tab !== 'sync' || !autoScroll || !logConsoleRef.current) return
    logConsoleRef.current.scrollTop = logConsoleRef.current.scrollHeight
  }, [tab, autoScroll, visibleLogs.length])

  async function handleStartSync(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (status && !status.gallery_dl.available) {
      setShowInstallGuide(true)
      setNotice({ kind: 'warning', text: '未检测到 gallery-dl，请先查看下方安装说明' })
      return
    }
    if (status && !status.cookies.ready) {
      setTab('auth')
      setNotice({ kind: 'warning', text: '请先配置登录 Cookie 后再开始同步' })
      return
    }
    const sinceVal = since.trim()
    const untilVal = until.trim()
    if (sinceVal && !DATE_RE.test(sinceVal)) {
      setNotice({ kind: 'warning', text: '起始日期格式须为 YYYY-MM-DD' })
      return
    }
    if (untilVal && !DATE_RE.test(untilVal)) {
      setNotice({ kind: 'warning', text: '截止日期格式须为 YYYY-MM-DD' })
      return
    }
    if (sinceVal && untilVal && sinceVal > untilVal) {
      setNotice({ kind: 'warning', text: '起始日期不能晚于截止日期' })
      return
    }
    const skipNum = skipPosts.trim() === '' ? 0 : Number(skipPosts)
    const maxNum = maxPosts.trim() === '' ? 0 : Number(maxPosts)
    if (!Number.isFinite(skipNum) || skipNum < 0) {
      setNotice({ kind: 'warning', text: '「跳过前 N 条」须为不小于 0 的数字' })
      return
    }
    if (!Number.isFinite(maxNum) || maxNum < 0) {
      setNotice({ kind: 'warning', text: '「下载 N 条」须为不小于 0 的数字（0 表示全部）' })
      return
    }

    setBusy('start')
    setNotice(null)
    try {
      const res = await api.startXLikesSync({
        ...(sinceVal ? { since: sinceVal } : {}),
        ...(untilVal ? { until: untilVal } : {}),
        skip_posts: Math.floor(skipNum),
        max_posts: Math.floor(maxNum),
        video_only: videoOnly,
        fast_stop: fastStop,
        scan_first: scanFirst,
      })
      if (!aliveRef.current) return
      applyActionStatus(res)
      if (res.ok) {
        setLogClearMarker(null)
        setNotice({ kind: 'success', text: res.message || '已启动 X 点赞同步任务' })
        await loadStatus(false)
      } else {
        setNotice({ kind: 'error', text: res.message || '无法启动同步任务' })
      }
    } catch (err) {
      if (!aliveRef.current) return
      if (err instanceof AuthRequiredError) onAuthRequired()
      else setNotice({ kind: 'error', text: formatErrorMessage(err, '启动同步任务失败') })
    } finally {
      if (aliveRef.current) setBusy('')
    }
  }

  async function handleStopSync() {
    setBusy('stop')
    setNotice(null)
    try {
      const res = await api.stopXLikesSync()
      if (!aliveRef.current) return
      applyActionStatus(res)
      setNotice({
        kind: res.ok ? 'warning' : 'error',
        text: res.message || (res.ok ? '已发送停止信号' : '停止同步任务失败'),
      })
      await loadStatus(false)
    } catch (err) {
      if (!aliveRef.current) return
      if (err instanceof AuthRequiredError) onAuthRequired()
      else setNotice({ kind: 'error', text: formatErrorMessage(err, '停止同步任务失败') })
    } finally {
      if (aliveRef.current) setBusy('')
    }
  }

  function handleClearLogDisplay() {
    const tail = rawLogs.length > 0 ? rawLogs[rawLogs.length - 1] : ''
    setLogClearMarker({ count: rawLogs.length, tail })
    setCopyFeedback('已清空显示')
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current)
    copyTimerRef.current = window.setTimeout(() => {
      if (aliveRef.current) setCopyFeedback('')
    }, 1800)
  }

  async function handleCopyLogs() {
    if (visibleLogs.length === 0) return
    const text = privacyMode
      ? visibleLogs.map(() => `${MASK_TEXT}（已开启隐私模式，关闭后可复制日志原文）`).join('\n')
      : visibleLogs.join('\n')
    let copied = false
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      try {
        await navigator.clipboard.writeText(text)
        copied = true
      } catch {
        copied = copyTextFallback(text)
      }
    } else {
      copied = copyTextFallback(text)
    }
    setCopyFeedback(copied ? (privacyMode ? `已复制 ${visibleLogs.length} 行（已脱敏）` : `已复制 ${visibleLogs.length} 行`) : '复制失败')
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current)
    copyTimerRef.current = window.setTimeout(() => {
      if (aliveRef.current) setCopyFeedback('')
    }, 1800)
  }

  async function handleSaveCookies(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    setCookieFeedback(null)
    setNotice(null)

    if (cookieMode === 'tokens') {
      const tokenVal = authToken.trim()
      const ct0Val = ct0.trim()
      if (!tokenVal || !ct0Val) {
        setCookieFeedback({ kind: 'warning', text: '请同时填写 auth_token 和 ct0' })
        return
      }
      setBusy('save-cookies')
      try {
        const res = await api.saveXLikesCookiesTokens(tokenVal, ct0Val)
        if (!aliveRef.current) return
        applyActionStatus(res)
        if (res.ok) {
          setAuthToken('')
          setCt0('')
          setCookieFeedback({ kind: 'success', text: res.message || '已保存 X 登录 Cookie' })
          await loadStatus(false)
        } else {
          setCookieFeedback({ kind: 'error', text: res.message || '保存 Cookie 失败' })
        }
      } catch (err) {
        if (!aliveRef.current) return
        if (err instanceof AuthRequiredError) onAuthRequired()
        else setCookieFeedback({ kind: 'error', text: formatErrorMessage(err, '保存 Cookie 失败') })
      } finally {
        if (aliveRef.current) setBusy('')
      }
      return
    }

    const txtVal = cookiesTxt.trim()
    if (!txtVal) {
      setCookieFeedback({ kind: 'warning', text: '请先粘贴 Netscape cookies.txt 内容' })
      return
    }
    setBusy('save-cookies')
    try {
      const res = await api.saveXLikesCookiesTxt(txtVal)
      if (!aliveRef.current) return
      applyActionStatus(res)
      if (res.ok) {
        setCookiesTxt('')
        setCookieFeedback({ kind: 'success', text: res.message || '已导入 X Cookie 文件' })
        await loadStatus(false)
      } else {
        setCookieFeedback({ kind: 'error', text: res.message || '导入 Cookie 失败' })
      }
    } catch (err) {
      if (!aliveRef.current) return
      if (err instanceof AuthRequiredError) onAuthRequired()
      else setCookieFeedback({ kind: 'error', text: formatErrorMessage(err, '导入 Cookie 失败') })
    } finally {
      if (aliveRef.current) setBusy('')
    }
  }

  async function handleTestCookies() {
    setBusy('test-cookies')
    setCookieFeedback(null)
    try {
      const res = await api.testXLikesCookies()
      if (!aliveRef.current) return
      applyActionStatus(res)
      setCookieFeedback({
        kind: res.ok ? 'success' : 'error',
        text: res.message || (res.ok ? '登录态检测通过' : '登录态检测失败'),
      })
    } catch (err) {
      if (!aliveRef.current) return
      if (err instanceof AuthRequiredError) onAuthRequired()
      else setCookieFeedback({ kind: 'error', text: formatErrorMessage(err, '测试登录态失败') })
    } finally {
      if (aliveRef.current) setBusy('')
    }
  }

  async function handleClearCookies() {
    if (!window.confirm('确认清除已保存的 X 登录 Cookie 文件吗？清除后需要重新配置才能同步。')) {
      return
    }
    setBusy('clear-cookies')
    setCookieFeedback(null)
    try {
      const res = await api.clearXLikesCookies()
      if (!aliveRef.current) return
      applyActionStatus(res)
      setCookieFeedback({
        kind: res.ok ? 'success' : 'error',
        text: res.message || (res.ok ? '已清除 Cookie' : '清除 Cookie 失败'),
      })
      await loadStatus(false)
    } catch (err) {
      if (!aliveRef.current) return
      if (err instanceof AuthRequiredError) onAuthRequired()
      else setCookieFeedback({ kind: 'error', text: formatErrorMessage(err, '清除 Cookie 失败') })
    } finally {
      if (aliveRef.current) setBusy('')
    }
  }

  async function handleImportArchive(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    setBusy('import-archive')
    setArchiveResult(null)
    try {
      const res = await api.importXLikesArchive(file)
      if (!aliveRef.current) return
      applyActionStatus(res)
      setArchiveResult({
        ok: res.ok,
        message: res.message || (res.ok ? '去重库导入完成' : '去重库导入失败'),
        imported: res.imported,
        skipped: res.skipped,
        total: res.total,
      })
      await loadStatus(false)
    } catch (err) {
      if (!aliveRef.current) return
      if (err instanceof AuthRequiredError) onAuthRequired()
      else {
        setArchiveResult({
          ok: false,
          message: formatErrorMessage(err, '导入去重库失败'),
        })
      }
    } finally {
      if (aliveRef.current) setBusy('')
    }
  }

  function handleSearchTweets(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const nextQuery = tweetInput.trim()
    if (nextQuery === tweetQuery && tweetPage === 0) {
      void loadTweets(0, nextQuery)
    } else {
      setTweetPage(0)
      setTweetQuery(nextQuery)
    }
  }

  function handleResetTweetSearch() {
    setTweetInput('')
    if (tweetQuery === '' && tweetPage === 0) {
      void loadTweets(0, '')
    } else {
      setTweetPage(0)
      setTweetQuery('')
    }
  }

  const galleryDl = status?.gallery_dl
  const cookies = status?.cookies
  const archive: XLikesArchiveStats | undefined = status?.archive
  const cookieMeta = getCookieStateMeta(cookies)
  const phaseInfo = getPhaseInfo(status)

  const postsFound = status?.posts_found ?? 0
  const expectedCount = Math.max(0, status?.expected ?? 0)
  const doneCount = Math.max(0, status?.done ?? 0)
  const skippedCount = status?.skipped ?? 0
  const failedCount = status?.failed ?? 0
  const progressPct = expectedCount > 0 ? Math.min(100, Math.round((doneCount / expectedCount) * 100)) : 0
  const isScanningBar = isRunning && expectedCount === 0

  const resultMessageColor = (() => {
    if (!status) return 'var(--text-muted)'
    if (status.phase === 'error' || (!isRunning && status.ok === false && status.phase !== 'idle')) {
      return 'var(--danger)'
    }
    if (status.phase === 'done') return 'var(--success)'
    if (status.phase === 'stopped') return 'var(--warning)'
    if (isRunning) return 'var(--info)'
    return 'var(--text-muted)'
  })()

  const tweetItems: XLikesTweetItem[] = tweetsData?.items ?? []
  const tweetsTotal = tweetsData?.total ?? 0
  const totalPages = Math.max(1, Math.ceil(tweetsTotal / PAGE_SIZE))

  const missingGalleryDl = Boolean(status && !status.gallery_dl.available)
  const missingCookies = Boolean(status && status.gallery_dl.available && !status.cookies.ready)
  const syncScopeText = (() => {
    const parts: string[] = []
    const s = since.trim()
    const u = until.trim()
    const skip = Math.max(0, Math.floor(Number(skipPosts) || 0))
    const n = Math.max(0, Math.floor(Number(maxPosts) || 0))
    if (s || u) parts.push(`${s || '不限'} ~ ${u || '不限'}`)
    if (skip > 0) {
      parts.push(n > 0 ? `跳过前 ${skip} 条，再同步 ${n} 条` : `跳过前 ${skip} 条，同步其余全部`)
    } else {
      parts.push(n > 0 ? `最近 ${n} 条` : '全部')
    }
    if (videoOnly) parts.push('仅视频')
    return `将同步 ${parts.join(' · ')}`
  })()

  return (
    <>
      <div className="topbar">
        <div className="topbar__title">
          <h1>X 点赞同步</h1>
          <p>增量拉取点赞媒体并自动去重入库</p>
        </div>
        <div className="topbar__spacer" />
        <button
          type="button"
          className="btn btn--sm"
          onClick={() => void loadStatus(true)}
          disabled={statusLoading && !status}
        >
          <Icon name="refresh" size={14} /> 刷新状态
        </button>
      </div>

      {/* 顶部关键指标栏 */}
      <div className="summary-bar" aria-label="X 点赞状态概览">
        <div className="hud-chip" title={galleryDl?.available ? `命令：${galleryDl.command.join(' ')}` : '请先在运行环境安装 gallery-dl>=1.32.0'}>
          <span
            className="hud-chip__dot"
            style={{
              background: !galleryDl
                ? 'var(--text-faint)'
                : galleryDl.available
                  ? 'var(--success)'
                  : 'var(--danger)',
            }}
          />
          <span>gallery-dl</span>
          <b>
            {!galleryDl
              ? '检测中…'
              : galleryDl.available
                ? galleryDl.version || '已安装'
                : '未安装'}
          </b>
        </div>

        <div className="hud-chip" title={cookieMeta.detail}>
          <span className="hud-chip__dot" style={{ background: cookieMeta.dotColor }} />
          <span>登录 Cookie</span>
          <b>{cookieMeta.label}</b>
        </div>

        <div className="hud-chip" title={privacyMode ? undefined : (archive?.path || '')}>
          <span
            className="hud-chip__dot"
            style={{ background: archive?.exists ? 'var(--primary)' : 'var(--text-faint)' }}
          />
          <span>历史去重库</span>
          <b>{archive ? `${archive.count} 条` : '—'}</b>
        </div>

        <div className="hud-chip">
          <span
            className="hud-chip__dot"
            style={{
              background: isRunning ? 'var(--info)' : 'var(--text-faint)',
              animation: isRunning ? 'soft-pulse 1.5s ease-in-out infinite' : undefined,
            }}
          />
          <span>同步状态</span>
          <b>{isRunning ? '运行中' : '空闲'}</b>
        </div>
      </div>

      {/* 子 Tab 切换 */}
      <div className="subnav" role="tablist" aria-label="X 点赞功能分区">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'sync'}
          className={`subnav__btn ${tab === 'sync' ? 'is-active' : ''}`}
          onClick={() => setTab('sync')}
        >
          <Icon name="terminal" size={14} /> 同步与日志
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'auth'}
          className={`subnav__btn ${tab === 'auth' ? 'is-active' : ''}`}
          onClick={() => setTab('auth')}
        >
          <Icon name="shield" size={14} /> Cookie 与去重库
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'tweets'}
          className={`subnav__btn ${tab === 'tweets' ? 'is-active' : ''}`}
          onClick={() => setTab('tweets')}
        >
          <Icon name="history" size={14} /> 点赞索引 {tweetsData ? `[${tweetsTotal}]` : ''}
        </button>
      </div>

      {notice && (
        <div
          className="card"
          role="status"
          aria-live="polite"
          style={{
            padding: '10px 14px',
            marginBottom: 14,
            fontSize: 13,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 10,
            ...noticeStyle(notice.kind),
          }}
        >
          <span>{notice.text}</span>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            style={{ height: 24, padding: '0 6px', color: 'inherit' }}
            onClick={() => setNotice(null)}
            aria-label="关闭提示"
          >
            <Icon name="x" size={13} />
          </button>
        </div>
      )}

      {/* ==================== Tab 1: 同步与日志 ==================== */}
      {tab === 'sync' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          {/* 优先只提示当前唯一阻塞项，避免同时弹出两条错误 */}
          {missingGalleryDl && (
            <div className="card" style={{ padding: '12px 16px', fontSize: 13, display: 'flex', flexDirection: 'column', gap: 10, ...noticeStyle('error') }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
                <span>
                  未检测到 <code className="mono">gallery-dl</code> 依赖，安装完成后再配置登录 Cookie。
                </span>
                <button
                  type="button"
                  className="btn btn--sm"
                  onClick={() => setShowInstallGuide((v) => !v)}
                >
                  {showInstallGuide ? '收起安装说明' : '查看安装说明'}
                </button>
              </div>
              {showInstallGuide && (
                <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--surface)', color: 'var(--text)', fontSize: 12.5, lineHeight: 1.65 }}>
                  <div>Docker 部署：重新构建镜像（已内置 <code className="mono">gallery-dl&gt;=1.32.0</code>）并重启容器。</div>
                  <div>本地运行：执行 <code className="mono">pip install &quot;gallery-dl&gt;=1.32.0&quot;</code> 后点击右上角「刷新状态」。</div>
                </div>
              )}
            </div>
          )}

          {missingCookies && (
            <div
              className="card"
              style={{
                padding: '12px 16px',
                fontSize: 13,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 12,
                flexWrap: 'wrap',
                ...noticeStyle('warning'),
              }}
            >
              <span>登录 Cookie 尚未就绪（{cookieMeta.detail}），请先完成配置后再开始同步。</span>
              <button type="button" className="btn btn--sm" onClick={() => setTab('auth')}>
                前往配置 Cookie <Icon name="arrow-right" size={13} />
              </button>
            </div>
          )}

          {/* 参数表单卡片 */}
          <form className="card" style={{ padding: '18px 20px' }} onSubmit={handleStartSync}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 14 }}>
              <Icon name="sliders" size={16} style={{ color: 'var(--primary-on)' }} />
              <h2 className="display" style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>
                同步参数
              </h2>
              <span className="muted" style={{ fontSize: 12 }}>
                留空日期表示不限时间范围；下载 N 条填 0 表示同步全部
              </span>
            </div>

            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
                gap: 12,
              }}
            >
              <div className="form-row" style={{ marginBottom: 0 }}>
                <label htmlFor="xlikes-since">起始日期 since（YYYY-MM-DD，可选）</label>
                <input
                  id="xlikes-since"
                  type="date"
                  className="field mono"
                  value={since}
                  onChange={(e) => setSince(e.target.value)}
                  disabled={isRunning}
                />
              </div>

              <div className="form-row" style={{ marginBottom: 0 }}>
                <label htmlFor="xlikes-until">截止日期 until（YYYY-MM-DD，可选）</label>
                <input
                  id="xlikes-until"
                  type="date"
                  className="field mono"
                  value={until}
                  onChange={(e) => setUntil(e.target.value)}
                  disabled={isRunning}
                />
              </div>

              <div className="form-row" style={{ marginBottom: 0 }}>
                <label htmlFor="xlikes-skip">跳过前 N 条 skip_posts</label>
                <input
                  id="xlikes-skip"
                  type="number"
                  min={0}
                  step={1}
                  className="field mono"
                  value={skipPosts}
                  onChange={(e) => setSkipPosts(e.target.value)}
                  disabled={isRunning}
                />
              </div>

              <div className="form-row" style={{ marginBottom: 0 }}>
                <label htmlFor="xlikes-max">下载 N 条 max_posts（0 = 全部）</label>
                <input
                  id="xlikes-max"
                  type="number"
                  min={0}
                  step={1}
                  className="field mono"
                  value={maxPosts}
                  onChange={(e) => setMaxPosts(e.target.value)}
                  disabled={isRunning}
                />
              </div>
            </div>

            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px 20px', marginTop: 14 }}>
              <label className="check-line">
                <input
                  type="checkbox"
                  className="rowcheck"
                  checked={videoOnly}
                  onChange={(e) => setVideoOnly(e.target.checked)}
                  disabled={isRunning}
                />
                只下载视频（跳过图片）
              </label>

              <label className="check-line">
                <input
                  type="checkbox"
                  className="rowcheck"
                  checked={fastStop}
                  onChange={(e) => setFastStop(e.target.checked)}
                  disabled={isRunning}
                />
                提前终止（遇到更早推文立刻停）
                {fastStop && !since.trim() && (
                  <span className="faint" style={{ fontSize: 12 }}>（需填起始日期生效）</span>
                )}
              </label>

              <label className="check-line">
                <input
                  type="checkbox"
                  className="rowcheck"
                  checked={scanFirst}
                  onChange={(e) => setScanFirst(e.target.checked)}
                  disabled={isRunning}
                />
                下载前先扫描统计总数与元数据
              </label>
            </div>

            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 10,
                flexWrap: 'wrap',
                marginTop: 16,
                paddingTop: 14,
                borderTop: '1px solid var(--line-soft)',
              }}
            >
              {missingGalleryDl ? (
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={() => setShowInstallGuide(true)}
                >
                  <Icon name="sliders" size={14} /> 查看安装说明
                </button>
              ) : missingCookies ? (
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={() => setTab('auth')}
                >
                  <Icon name="shield" size={14} /> 配置登录
                </button>
              ) : (
                <button
                  type="submit"
                  className="btn btn--primary"
                  disabled={isRunning || busy === 'start'}
                >
                  <Icon name="play" size={14} /> {busy === 'start' ? '启动中…' : isRunning ? '同步运行中…' : '开始同步'}
                </button>
              )}

              {!missingGalleryDl && !missingCookies && !isRunning && (
                <span className="muted" style={{ fontSize: 12.5 }}>{syncScopeText}</span>
              )}

              <button
                type="button"
                className="btn btn--danger"
                onClick={() => void handleStopSync()}
                disabled={!isRunning || busy === 'stop'}
              >
                <Icon name="x" size={14} /> {busy === 'stop' ? '正在停止…' : '停止'}
              </button>

              <button
                type="button"
                className="btn"
                onClick={() => void loadStatus(true)}
                disabled={statusLoading && !status}
              >
                <Icon name="refresh" size={14} /> 刷新状态
              </button>

              <span className="faint mono" style={{ fontSize: 12, marginLeft: 'auto' }}>
                {!pageVisible ? '页面隐藏 · 轮询已暂停' : isRunning ? '每 1.5s 自动刷新' : '每 10s 自动刷新'}
              </span>
            </div>
          </form>

          {/* 实时进度卡片 */}
          <div className="card" style={{ padding: '18px 20px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 12 }}>
              <span className={`badge ${phaseInfo.badgeClass}`}>
                <i className="dot" /> {phaseInfo.label}
              </span>
              {status?.phase && status.phase !== 'idle' && (
                <code className="mono faint" style={{ fontSize: 12 }}>
                  phase: {status.phase}
                </code>
              )}
              <span className="faint" style={{ fontSize: 12, marginLeft: 'auto' }}>
                {status?.started_at ? `开始：${formatTimestamp(status.started_at)}` : ''}
                {status?.started_at && status?.finished_at ? ' · ' : ''}
                {status?.finished_at && !isRunning ? `结束：${formatTimestamp(status.finished_at)}` : ''}
              </span>
            </div>

            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))',
                gap: 10,
                marginBottom: 14,
              }}
            >
              <div style={{ background: 'var(--surface-2)', borderRadius: 8, padding: '10px 12px' }}>
                <div className="muted" style={{ fontSize: 12 }}>已发现推文</div>
                <div className="mono" style={{ fontSize: 20, fontWeight: 700, marginTop: 2 }}>{postsFound}</div>
              </div>
              <div style={{ background: 'var(--surface-2)', borderRadius: 8, padding: '10px 12px' }}>
                <div className="muted" style={{ fontSize: 12 }}>已下载 / 预计总数</div>
                <div className="mono" style={{ fontSize: 20, fontWeight: 700, color: 'var(--primary-on)', marginTop: 2 }}>
                  {doneCount} / {expectedCount}
                </div>
              </div>
              <div style={{ background: 'var(--surface-2)', borderRadius: 8, padding: '10px 12px' }}>
                <div className="muted" style={{ fontSize: 12 }}>跳过</div>
                <div className="mono" style={{ fontSize: 20, fontWeight: 700, color: 'var(--text-muted)', marginTop: 2 }}>
                  {skippedCount}
                </div>
              </div>
              <div style={{ background: 'var(--surface-2)', borderRadius: 8, padding: '10px 12px' }}>
                <div className="muted" style={{ fontSize: 12 }}>失败</div>
                <div
                  className="mono"
                  style={{
                    fontSize: 20,
                    fontWeight: 700,
                    color: failedCount > 0 ? 'var(--danger)' : 'var(--text-muted)',
                    marginTop: 2,
                  }}
                >
                  {failedCount}
                </div>
              </div>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 10 }}>
              <div
                className="progress"
                role="progressbar"
                aria-label="X 点赞下载进度"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={isScanningBar ? undefined : progressPct}
                style={{ height: 10 }}
              >
                <div
                  className={`progress__bar ${status?.phase === 'done' ? 'is-done' : ''} ${status?.phase === 'error' ? 'is-fail' : ''}`}
                  style={{
                    width: isScanningBar ? '100%' : `${progressPct}%`,
                    background: isScanningBar ? 'var(--info)' : undefined,
                    animation: isScanningBar ? 'soft-pulse 1.5s ease-in-out infinite' : undefined,
                  }}
                />
              </div>
              <span className="mono muted" style={{ fontSize: 12, minWidth: 54, textAlign: 'right' }}>
                {isScanningBar ? '统计中' : `${progressPct}%`}
              </span>
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 13 }}>
              <div style={{ color: resultMessageColor }} aria-live="polite">
                {status?.message || (statusLoading ? '正在获取状态…' : '就绪')}
              </div>
              {status?.current_file && (
                <div
                  className="mono muted"
                  title={privacyMode ? undefined : status.current_file}
                  style={{
                    fontSize: 12,
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap',
                  }}
                >
                  当前文件：{privacyMode ? MASK_TEXT : status.current_file}
                </div>
              )}
            </div>
          </div>

          {/* 实时日志终端 */}
          <div className="card" style={{ overflow: 'hidden' }}>
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 10,
                flexWrap: 'wrap',
                padding: '10px 16px',
                background: 'var(--surface-2)',
                borderBottom: '1px solid var(--line)',
              }}
            >
              <Icon name="terminal" size={14} style={{ color: 'var(--primary-on)' }} />
              <span style={{ fontSize: 13, fontWeight: 600 }}>同步日志</span>
              <span className="mono faint" style={{ fontSize: 12 }}>{visibleLogs.length} 行</span>
              <label className="check-line" style={{ fontSize: 12, color: 'var(--text-muted)', marginLeft: 6 }}>
                <input
                  type="checkbox"
                  className="rowcheck"
                  checked={autoScroll}
                  onChange={(e) => setAutoScroll(e.target.checked)}
                />
                自动滚动到底部
              </label>
              <span style={{ flex: 1 }} />
              {copyFeedback && (
                <span className="mono" style={{ fontSize: 12, color: 'var(--primary-on)' }}>
                  {copyFeedback}
                </span>
              )}
              <button
                type="button"
                className="btn btn--sm"
                onClick={() => void handleCopyLogs()}
                disabled={visibleLogs.length === 0}
              >
                <Icon name="copy" size={13} /> 复制日志
              </button>
              <button
                type="button"
                className="btn btn--sm btn--ghost"
                onClick={handleClearLogDisplay}
                disabled={visibleLogs.length === 0}
              >
                <Icon name="trash" size={13} /> 清空显示
              </button>
            </div>

            <div
              ref={logConsoleRef}
              style={{
                fontFamily: 'var(--font-mono)',
                fontSize: 12.5,
                lineHeight: 1.65,
                height: 360,
                overflowY: 'auto',
                padding: '12px 16px',
                background: 'var(--surface)',
                color: 'var(--text)',
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-word',
              }}
            >
              {visibleLogs.length === 0 ? (
                <div className="empty" style={{ padding: '120px 20px' }}>
                  {logClearMarker ? '已清空当前显示，等待新日志输出…' : '暂无同步日志，点击「开始同步」查看实时输出'}
                </div>
              ) : (
                visibleLogs.map((line, idx) => (
                  <div
                    key={`${idx}-${line.slice(0, 24)}`}
                    style={{
                      padding: '1px 0',
                      borderBottom: '1px solid var(--line-soft)',
                      color: getLogLineColor(line),
                    }}
                  >
                    {privacyMode ? MASK_TEXT : line}
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}

      {/* ==================== Tab 2: Cookie 与去重库 ==================== */}
      {tab === 'auth' && (
        <div className="settings-grid">
          {/* Cookie 配置卡片 */}
          <div className="card" style={{ padding: '20px 22px' }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, marginBottom: 14 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <Icon name="shield" size={16} style={{ color: 'var(--primary-on)' }} />
                <h2 className="display" style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>
                  Cookie 配置
                </h2>
              </div>
              <span className={`badge ${cookieMeta.badgeClass}`}>
                <i className="dot" /> {cookieMeta.label}
              </span>
            </div>

            {/* 状态详情 */}
            <div
              style={{
                background: 'var(--surface-2)',
                border: '1px solid var(--line-soft)',
                borderRadius: 8,
                padding: '12px 14px',
                marginBottom: 16,
                fontSize: 12.5,
                display: 'flex',
                flexDirection: 'column',
                gap: 7,
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12 }}>
                <span className="muted">Cookie 路径</span>
                <span className="mono" style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: '68%' }} title={privacyMode ? undefined : (cookies?.path || '')}>
                  {privacyMode ? MASK_TEXT : (cookies?.path || '—')}
                </span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12 }}>
                <span className="muted">文件大小</span>
                <span className="mono">{cookies?.exists ? formatBytes(cookies.size) : '未生成'}</span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12 }}>
                <span className="muted">更新时间</span>
                <span className="mono">{cookies?.exists ? formatTimestamp(cookies.updated_at) : '—'}</span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
                <span className="muted">关键字段检测</span>
                <div style={{ display: 'inline-flex', gap: 6, flexWrap: 'wrap' }}>
                  <span className={`badge ${cookies?.has_auth_token ? 'badge--done' : 'badge--failed'}`} style={{ height: 22, fontSize: 11 }}>
                    <i className="dot" /> auth_token {cookies?.has_auth_token ? '已检测' : '缺失'}
                  </span>
                  <span className={`badge ${cookies?.has_ct0 ? 'badge--done' : 'badge--failed'}`} style={{ height: 22, fontSize: 11 }}>
                    <i className="dot" /> ct0 {cookies?.has_ct0 ? '已检测' : '缺失'}
                  </span>
                </div>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12 }}>
                <span className="muted">浏览器直读模式</span>
                <span className="mono">
                  {cookies?.browser_mode ? cookies.browser_mode : '未启用（Docker 推荐粘贴保存）'}
                </span>
              </div>
            </div>

            {/* 模式切换 */}
            <div className="subnav" style={{ marginBottom: 14 }}>
              <button
                type="button"
                className={`subnav__btn ${cookieMode === 'tokens' ? 'is-active' : ''}`}
                style={{ height: 30, fontSize: 12 }}
                onClick={() => {
                  setCookieMode('tokens')
                  setCookieFeedback(null)
                }}
              >
                粘贴 auth_token + ct0
              </button>
              <button
                type="button"
                className={`subnav__btn ${cookieMode === 'txt' ? 'is-active' : ''}`}
                style={{ height: 30, fontSize: 12 }}
                onClick={() => {
                  setCookieMode('txt')
                  setCookieFeedback(null)
                }}
              >
                粘贴 Netscape cookies.txt
              </button>
            </div>

            <form onSubmit={handleSaveCookies}>
              {cookieMode === 'tokens' ? (
                <>
                  <div
                    style={{
                      fontSize: 12.5,
                      color: 'var(--text-muted)',
                      background: 'var(--primary-soft)',
                      border: '1px solid var(--line)',
                      borderRadius: 8,
                      padding: '9px 12px',
                      marginBottom: 12,
                      lineHeight: 1.55,
                    }}
                  >
                    获取指引：浏览器登录 <code className="mono">x.com</code> → 按 <code className="mono">F12</code> →{' '}
                    <b>Application / 存储</b> → <b>Cookies</b> → 复制 <code className="mono">auth_token</code> 与{' '}
                    <code className="mono">ct0</code> 的值。保存后服务端会安全写入 Netscape Cookie 文件，此处不回显明文。
                  </div>

                  <div className="form-row">
                    <label htmlFor="xlikes-auth-token">auth_token（提交成功后自动清空）</label>
                    <input
                      id="xlikes-auth-token"
                      type="password"
                      className="field mono"
                      value={authToken}
                      onChange={(e) => setAuthToken(e.target.value)}
                      placeholder="粘贴 x.com 的 auth_token"
                      autoComplete="new-password"
                      spellCheck={false}
                    />
                  </div>

                  <div className="form-row">
                    <label htmlFor="xlikes-ct0">ct0</label>
                    <input
                      id="xlikes-ct0"
                      type="text"
                      className="field mono"
                      value={ct0}
                      onChange={(e) => setCt0(e.target.value)}
                      placeholder="粘贴 x.com 的 ct0"
                      autoComplete="off"
                      spellCheck={false}
                    />
                  </div>
                </>
              ) : (
                <div className="form-row">
                  <label htmlFor="xlikes-cookies-txt">Netscape HTTP Cookie File 内容</label>
                  <textarea
                    id="xlikes-cookies-txt"
                    className="field mono"
                    rows={7}
                    style={{ height: 'auto', padding: '10px 12px', resize: 'vertical', lineHeight: 1.5, whiteSpace: 'pre' }}
                    value={cookiesTxt}
                    onChange={(e) => setCookiesTxt(e.target.value)}
                    placeholder={'# Netscape HTTP Cookie File\n.x.com\tTRUE\t/\tTRUE\t...\tauth_token\t...\n.x.com\tTRUE\t/\tTRUE\t...\tct0\t...'}
                    autoComplete="off"
                    spellCheck={false}
                  />
                </div>
              )}

              {cookieFeedback && (
                <div
                  role="status"
                  aria-live="polite"
                  style={{
                    padding: '9px 12px',
                    borderRadius: 8,
                    border: '1px solid transparent',
                    fontSize: 12.5,
                    marginBottom: 12,
                    ...noticeStyle(cookieFeedback.kind),
                  }}
                >
                  {cookieFeedback.text}
                </div>
              )}

              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                <button
                  type="submit"
                  className="btn btn--primary"
                  disabled={busy !== ''}
                >
                  <Icon name="check-circle" size={14} /> {busy === 'save-cookies' ? '保存中…' : '保存 Cookie'}
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() => void handleTestCookies()}
                  disabled={busy !== ''}
                >
                  <Icon name="activity" size={14} /> {busy === 'test-cookies' ? '检测中…' : '一键测试登录态'}
                </button>
                <button
                  type="button"
                  className="btn btn--ghost"
                  style={{ color: 'var(--danger)' }}
                  onClick={() => void handleClearCookies()}
                  disabled={busy !== '' || !cookies?.exists}
                >
                  <Icon name="trash" size={14} /> {busy === 'clear-cookies' ? '清除中…' : '清除 Cookie'}
                </button>
              </div>
            </form>
          </div>

          {/* 历史去重库管理卡片 */}
          <div className="card" style={{ padding: '20px 22px' }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, marginBottom: 14 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <Icon name="disk" size={16} style={{ color: 'var(--primary-on)' }} />
                <h2 className="display" style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>
                  历史去重库管理
                </h2>
              </div>
              <span className={`badge ${archive?.exists ? 'badge--done' : 'badge--queued'}`}>
                <i className="dot" /> {archive?.exists ? `${archive.count} 条记录` : '尚未初始化'}
              </span>
            </div>

            <div
              style={{
                background: 'var(--surface-2)',
                border: '1px solid var(--line-soft)',
                borderRadius: 8,
                padding: '12px 14px',
                marginBottom: 14,
                fontSize: 12.5,
                display: 'flex',
                flexDirection: 'column',
                gap: 7,
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12 }}>
                <span className="muted">去重库路径</span>
                <span className="mono" style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: '68%' }} title={privacyMode ? undefined : (archive?.path || '')}>
                  {privacyMode ? MASK_TEXT : (archive?.path || '—')}
                </span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12 }}>
                <span className="muted">文件大小</span>
                <span className="mono">{archive?.exists ? formatBytes(archive.size_bytes) : '0 B'}</span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12 }}>
                <span className="muted">已记录条数</span>
                <span className="mono" style={{ fontWeight: 600, color: 'var(--primary-on)' }}>
                  {archive ? `${archive.count} 条` : '—'}
                </span>
              </div>
            </div>

            <p style={{ margin: '0 0 16px', fontSize: 13, color: 'var(--text-muted)', lineHeight: 1.65 }}>
              去重库（<code className="mono">archive.sqlite3</code>）独立于下载目录存放，视频移入{' '}
              <code className="mono">PeachVault</code> 或被点踩删除后也不会重复下载。支持从桌面工具迁入已有去重库（如原工具的 609 条记录），导入采用增量{' '}
              <code className="mono">INSERT OR IGNORE</code> 合并，不会覆盖现有记录。
            </p>

            <input
              ref={archiveInputRef}
              type="file"
              accept=".sqlite3,.db,.sqlite"
              style={{ display: 'none' }}
              onChange={(e) => void handleImportArchive(e)}
            />

            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <button
                type="button"
                className="btn btn--primary"
                onClick={() => archiveInputRef.current?.click()}
                disabled={busy !== ''}
              >
                <Icon name="folder-plus" size={14} />{' '}
                {busy === 'import-archive' ? '导入合并中…' : '导入 .sqlite3 去重库'}
              </button>
              <span className="faint" style={{ fontSize: 12 }}>
                支持 .sqlite3 / .db / .sqlite
              </span>
            </div>

            {archiveResult && (
              <div
                role="status"
                aria-live="polite"
                style={{
                  marginTop: 14,
                  padding: '10px 12px',
                  borderRadius: 8,
                  border: '1px solid transparent',
                  fontSize: 12.5,
                  ...noticeStyle(archiveResult.ok ? 'success' : 'error'),
                }}
              >
                <div style={{ fontWeight: 500 }}>{archiveResult.message}</div>
                {archiveResult.ok &&
                  (archiveResult.imported !== undefined ||
                    archiveResult.skipped !== undefined ||
                    archiveResult.total !== undefined) && (
                    <div className="mono" style={{ marginTop: 6, fontSize: 12 }}>
                      新增：{archiveResult.imported ?? 0} · 跳过重复：{archiveResult.skipped ?? 0} · 当前总计：{archiveResult.total ?? 0}
                    </div>
                  )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* ==================== Tab 3: 点赞索引 ==================== */}
      {tab === 'tweets' && (
        <>
          <form className="toolbar" onSubmit={handleSearchTweets}>
            <input
              type="search"
              className="field"
              style={{ maxWidth: 340, height: 34, fontSize: 13 }}
              value={tweetInput}
              onChange={(e) => setTweetInput(e.target.value)}
              placeholder="按作者、昵称、正文或推文 ID 搜索…"
              aria-label="搜索点赞推文索引"
            />
            <button type="submit" className="btn btn--primary btn--sm" disabled={tweetsLoading}>
              <Icon name="scan" size={13} /> 搜索
            </button>
            {(tweetQuery || tweetInput) && (
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                onClick={handleResetTweetSearch}
                disabled={tweetsLoading}
              >
                重置
              </button>
            )}
            <button
              type="button"
              className="btn btn--sm"
              onClick={() => void loadTweets(tweetPage, tweetQuery)}
              disabled={tweetsLoading}
            >
              <Icon name="refresh" size={13} /> 刷新
            </button>
            <span className="toolbar__spacer" />
            {privacyMode && (
              <span className="faint" style={{ fontSize: 12 }}>导出 CSV 包含原始推文与链接</span>
            )}
            <a
              className="btn btn--sm"
              href={api.exportXLikesCsvUrl()}
              download
              style={{ textDecoration: 'none' }}
            >
              <Icon name="download" size={13} /> 导出 CSV 索引
            </a>
          </form>

          <div className="tablecard">
            <table className="tbl">
              <thead>
                <tr>
                  <th style={{ width: 148 }}>发布日期</th>
                  <th style={{ width: 190 }}>作者</th>
                  <th>推文正文摘要</th>
                  <th style={{ width: 185 }}>互动数（赞 / 转 / 看）</th>
                  <th style={{ width: 100, textAlign: 'right' }}>原推文</th>
                </tr>
              </thead>
              <tbody>
                {tweetsLoading && tweetItems.length === 0 && (
                  <tr>
                    <td colSpan={5} className="empty">正在读取点赞索引…</td>
                  </tr>
                )}
                {!tweetsLoading && tweetItems.length === 0 && (
                  <tr>
                    <td colSpan={5} className="empty">
                      {tweetQuery ? `未找到匹配「${tweetQuery}」的推文记录` : '暂无点赞元数据记录，执行同步后将自动入库'}
                    </td>
                  </tr>
                )}
                {tweetItems.map((item) => {
                  const safeUrl = safeExternalUrl(item.url)
                  const rowKey = item.tweet_id || `${item.author}-${item.date}-${item.filename || ''}`
                  return (
                    <tr key={rowKey}>
                      <td className="mono muted" style={{ fontSize: 12 }}>
                        {formatTweetDate(item.date)}
                      </td>
                      <td>
                        <div className="mono" style={{ fontWeight: 600, fontSize: 12.5, color: 'var(--text)' }}>
                          {privacyMode ? MASK_TEXT : (item.author ? `@${item.author}` : '—')}
                        </div>
                        {item.nick && !privacyMode && (
                          <div
                            className="muted"
                            title={item.nick}
                            style={{
                              fontSize: 12,
                              maxWidth: 168,
                              overflow: 'hidden',
                              textOverflow: 'ellipsis',
                              whiteSpace: 'nowrap',
                            }}
                          >
                            {item.nick}
                          </div>
                        )}
                      </td>
                      <td>
                        <div
                          title={privacyMode ? undefined : (item.content || undefined)}
                          style={{
                            maxWidth: 440,
                            fontSize: 13,
                            lineHeight: 1.45,
                            color: item.content ? 'var(--text)' : 'var(--text-faint)',
                            display: '-webkit-box',
                            WebkitLineClamp: 2,
                            WebkitBoxOrient: 'vertical',
                            overflow: 'hidden',
                            wordBreak: 'break-word',
                          }}
                        >
                          {privacyMode ? '隐私模式已隐藏正文' : (item.content || '（无正文）')}
                        </div>
                      </td>
                      <td className="mono muted" style={{ fontSize: 12 }}>
                        {formatCount(item.favorite_count)} / {formatCount(item.retweet_count)} / {formatCount(item.view_count)}
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        {safeUrl ? (
                          <a
                            href={safeUrl}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="btn btn--sm btn--ghost"
                            style={{ color: 'var(--primary-on)', textDecoration: 'none' }}
                          >
                            查看 <Icon name="external" size={12} />
                          </a>
                        ) : (
                          <span className="faint">—</span>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>

          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 12,
              flexWrap: 'wrap',
              marginTop: 14,
              fontSize: 12.5,
            }}
          >
            <span className="muted mono">
              共 {tweetsTotal} 条 · 第 {tweetPage + 1} / {totalPages} 页（每页 {PAGE_SIZE} 条）
            </span>
            <div style={{ display: 'inline-flex', gap: 8 }}>
              <button
                type="button"
                className="btn btn--sm"
                disabled={tweetsLoading || tweetPage === 0}
                onClick={() => setTweetPage((p) => Math.max(0, p - 1))}
              >
                上一页
              </button>
              <button
                type="button"
                className="btn btn--sm"
                disabled={tweetsLoading || tweetPage + 1 >= totalPages}
                onClick={() => setTweetPage((p) => Math.min(totalPages - 1, p + 1))}
              >
                下一页
              </button>
            </div>
          </div>
        </>
      )}
    </>
  )
}
