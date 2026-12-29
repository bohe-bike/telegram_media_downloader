import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, AuthRequiredError } from '../api/client'
import type {
  PeachLibraryExecuteResponse,
  PeachMaintenancePayload,
  PeachPreviewItemsResponse,
  PeachPreviewSummary,
  PeachStatusPayload,
  PeachStorageProbe,
  PeachTaskSnapshot,
  PeachTrashPayload,
  PeachUndoBatchStatus,
  PeachUndoBlockedDetail,
  PeachUndoResult,
  PeachWorkbench,
} from '../api/types'
import { Icon } from '../components/Icon'
import { PeachInboxTab } from '../components/PeachInboxTab'
import { PeachLibraryTab } from '../components/PeachLibraryTab'
import { usePrivacy } from '../lib/usePrivacy'

const VALID_PEACH_TABS: readonly PeachTab[] = [
  'workbench',
  'inbox',
  'library',
  'organize',
  'cleanup',
  'tags',
  'maintenance',
  'undo',
]

function parsePeachTab(raw: string | null): PeachTab {
  if (raw && (VALID_PEACH_TABS as readonly string[]).includes(raw)) {
    return raw as PeachTab
  }
  return 'workbench'
}

interface Props {
  onAuthRequired: () => void
}

type PeachTab = 'workbench' | 'inbox' | 'library' | 'organize' | 'cleanup' | 'tags' | 'maintenance' | 'undo'
type PreviewSlot = 'organize' | 'cleanup:duplicate' | 'cleanup:dislike' | 'clean-tags'
type CleanupMode = 'duplicate' | 'dislike'
type TagFilter = 'ALL' | 'UPDATE_NFO' | 'CREATE_NFO' | 'ERROR'

interface ResultEntry {
  data: Record<string, any>
  execute: boolean
  count: number
  ready: boolean
  stale: boolean
  previewId: string
  createdAt: number
}

interface NoticeState {
  kind: 'info' | 'success' | 'warning' | 'danger'
  message: string
}

interface DupGroupFile {
  path: string
  source: string
  is_keeper: boolean
  nlink: number
  sidecars: string[]
}

interface DupGroupItem {
  group_id: string
  size: number
  reason: string
  skipped: boolean
  files: DupGroupFile[]
}

const MASK_PATH = '••••/••••'
const ORGANIZE_PAGE_SIZE = 100
const CLEANUP_PAGE_SIZE = 50
const TAGS_PAGE_SIZE = 100
const TRASH_PAGE_SIZE = 50

const ORGANIZE_CATEGORIES: Array<{ key: string; label: string; desc: string }> = [
  { key: '01_可刮削影视', label: '可刮削影视', desc: '识别番号，交由 Peach 刮削' },
  { key: '02_素人_社媒', label: '素人 / 社媒', desc: '社媒短视频与原创内容' },
  { key: '03_动漫_3D', label: '动漫 / 3D', desc: '3D 与动漫类作品' },
  { key: '04_待整理_Inbox', label: '待整理 Inbox', desc: '需人工确认归类' },
]

const KIND_LABELS: Record<string, string> = {
  inbox: '待整理分组',
  'inbox-execute': '待整理执行',
  library: '库内整理',
  'library-execute': '库内整理执行',
  organize: '归档整理',
  cleanup: '媒体清理',
  'clean-tags': '标签清洗',
  maintenance: '馆藏维护',
}

const CACHE_STATUS_MESSAGES: Record<string, string> = {
  idle: '打开资源同步，先检查文件',
  running: 'Peach 正在检查文件',
  applied: '上次检查已清理，重新检查可查看剩余缓存',
  failed: '上次检查失败，请在 Peach 中重试',
  unavailable: '读取报告失败，请检查 Peach 地址和口令配置',
  unconfigured: '闲置缓存数量可在 Peach 的检查报告中查看',
}

function kindToTab(kind?: string): PeachTab {
  if (kind === 'inbox' || kind === 'inbox-execute') return 'inbox'
  if (kind === 'library' || kind === 'library-execute') return 'library'
  if (kind === 'organize') return 'organize'
  if (kind === 'cleanup') return 'cleanup'
  if (kind === 'clean-tags') return 'tags'
  if (kind === 'maintenance') return 'maintenance'
  return 'workbench'
}

function mapTargetPage(target?: string): PeachTab {
  if (target === 'workbench' || target === 'inbox' || target === 'library' || target === 'organize' || target === 'cleanup' || target === 'tags' || target === 'maintenance' || target === 'undo') {
    return target
  }
  if (target === 'rules') return 'tags'
  return 'organize'
}

function isPreviewSlot(key: string): key is PreviewSlot {
  return key === 'organize' || key === 'cleanup:duplicate' || key === 'cleanup:dislike' || key === 'clean-tags'
}

function asNum(v: unknown, fallback = 0): number {
  const n = Number(v)
  return Number.isFinite(n) ? n : fallback
}

function asStr(v: unknown, fallback = ''): string {
  return typeof v === 'string' ? v : v == null ? fallback : String(v)
}

function asStrArray(v: unknown): string[] {
  return Array.isArray(v) ? v.map((item) => asStr(item)) : []
}

function asRecord(v: unknown): Record<string, any> {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, any>) : {}
}

function formatMiB(bytes?: number | null): string {
  const val = asNum(bytes, 0)
  if (val <= 0) return '0.0 MiB'
  if (val >= 1024 * 1024 * 1024) return `${(val / (1024 * 1024 * 1024)).toFixed(2)} GiB`
  return `${(val / (1024 * 1024)).toFixed(1)} MiB`
}

function formatDecimalBytes(bytes?: number | null): string {
  const val = asNum(bytes, 0)
  if (val <= 0) return '0 MB'
  if (val >= 1e9) return `${(val / 1e9).toFixed(2)} GB`
  return `${(val / 1e6).toFixed(1)} MB`
}

function formatDuration(sec?: number | null): string {
  if (sec == null || !Number.isFinite(sec) || sec < 0) return '估算中'
  const total = Math.round(sec)
  if (total < 60) return `${total} 秒`
  const m = Math.floor(total / 60)
  const s = total % 60
  if (m < 60) return `${m} 分 ${s} 秒`
  const h = Math.floor(m / 60)
  return `${h} 小时 ${m % 60} 分`
}

function formatTimestamp(ts?: number | null): string {
  if (!ts || !Number.isFinite(ts) || ts <= 0) return '—'
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}

function formatTimeOnly(ts?: number | null): string {
  if (!ts || !Number.isFinite(ts) || ts <= 0) return '—'
  return new Date(ts * 1000).toLocaleTimeString('zh-CN', { hour12: false })
}

function formatRemainingDays(createdTs: number, retentionSec: number): string {
  const remainSec = createdTs + retentionSec - Date.now() / 1000
  if (remainSec <= 0) return '即将清理'
  const days = remainSec / 86400
  if (days >= 1) return `剩余 ${Math.ceil(days)} 天`
  const hours = Math.max(1, Math.ceil(remainSec / 3600))
  return `剩余 ${hours} 小时`
}

function buildSafePeachUrl(rawUrl: string | undefined, suffixPath: string): string | null {
  const base = (rawUrl || '').trim() || `http://${window.location.hostname}:8900`
  try {
    const parsed = new URL(base)
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null
    const cleanPath = parsed.pathname.replace(/\/+$/, '')
    return `${parsed.origin}${cleanPath}${suffixPath}`
  } catch {
    return null
  }
}

function buildResultEntry(
  slot: PreviewSlot,
  data: Record<string, any>,
  execute: boolean,
  stale: boolean,
  fallbackPreviewId = '',
  fallbackCreatedAt = 0,
): ResultEntry {
  const previewId = asStr(data.preview_id) || fallbackPreviewId
  const createdAt = asNum(data.created_at, fallbackCreatedAt)
  if (slot === 'clean-tags') {
    const stats = asRecord(data.stats)
    const count = asNum(stats.updated_nfo) + asNum(stats.created_nfo)
    return {
      data,
      execute,
      count,
      ready: !execute && count > 0 && Boolean(previewId) && !stale,
      stale,
      previewId,
      createdAt,
    }
  }
  const count = asNum(data.planned)
  return {
    data,
    execute,
    count,
    ready: !execute && count > 0 && Boolean(previewId) && !stale,
    stale,
    previewId,
    createdAt,
  }
}

function parseDupGroups(rawItems: Array<Record<string, any>>): DupGroupItem[] {
  return rawItems.map((group) => {
    const filesRaw = Array.isArray(group.files) ? group.files : []
    return {
      group_id: asStr(group.group_id),
      size: asNum(group.size),
      reason: asStr(group.reason),
      skipped: Boolean(group.skipped),
      files: filesRaw.map((f) => {
        const rec = asRecord(f)
        return {
          path: asStr(rec.path),
          source: asStr(rec.source),
          is_keeper: Boolean(rec.is_keeper),
          nlink: asNum(rec.nlink, 1),
          sidecars: asStrArray(rec.sidecars),
        }
      }),
    }
  })
}

export function PeachPage({ onAuthRequired }: Props) {
  const [searchParams, setSearchParams] = useSearchParams()
  const tab = parsePeachTab(searchParams.get('tab'))
  const setTab = useCallback((next: PeachTab) => {
    setSearchParams((prev) => {
      const copy = new URLSearchParams(prev)
      if (next === 'workbench') copy.delete('tab')
      else copy.set('tab', next)
      return copy
    }, { replace: false })
  }, [setSearchParams])
  const { privacyMode } = usePrivacy()
  const [showStorageDetail, setShowStorageDetail] = useState(false)
  const [notice, setNotice] = useState<NoticeState | null>(null)
  const [refreshing, setRefreshing] = useState(false)

  // 全局状态
  const [status, setStatus] = useState<PeachStatusPayload | null>(null)
  const [workbench, setWorkbench] = useState<PeachWorkbench | null>(null)
  const [activeTask, setActiveTask] = useState<PeachTaskSnapshot | null>(null)
  const [cancelRequested, setCancelRequested] = useState(false)
  const [inboxRefreshTick, setInboxRefreshTick] = useState(0)
  const [libraryRefreshTick, setLibraryRefreshTick] = useState(0)
  const [lastLibraryExecuteResult, setLastLibraryExecuteResult] = useState<PeachLibraryExecuteResponse | null>(null)
  const [results, setResults] = useState<Partial<Record<PreviewSlot, ResultEntry>>>({})
  const [pagedData, setPagedData] = useState<Partial<Record<PreviewSlot, PeachPreviewItemsResponse>>>({})
  const [loadingPage, setLoadingPage] = useState<PreviewSlot | null>(null)
  const [startingAction, setStartingAction] = useState(false)

  // Tab 1: 存储探测
  const [probe, setProbe] = useState<PeachStorageProbe | null>(null)
  const [probing, setProbing] = useState(false)
  const [markingStep, setMarkingStep] = useState(false)

  // Tab 2: 归档复核与外部源
  const [reviewCodes, setReviewCodes] = useState(true)
  const [selectedSources, setSelectedSources] = useState<Set<string>>(new Set())
  const [cleanNames, setCleanNames] = useState(true)
  const [skipExactDups, setSkipExactDups] = useState(true)
  const [cleanupEmptySubdirs, setCleanupEmptySubdirs] = useState(true)
  const [orgForceRecheck, setOrgForceRecheck] = useState(false)
  const [orgCategory, setOrgCategory] = useState('')
  const [selectedVideos, setSelectedVideos] = useState<Set<string>>(new Set())
  const [selectingAllVideos, setSelectingAllVideos] = useState(false)

  // Tab 3: 媒体清理与回收站
  const [cleanupMode, setCleanupMode] = useState<CleanupMode>('duplicate')
  const [cleanupForceRecheck, setCleanupForceRecheck] = useState(false)
  const [dupKeepOverrides, setDupKeepOverrides] = useState<Record<string, string>>({})
  const [dupSkipGroups, setDupSkipGroups] = useState<Set<string>>(new Set())
  const [dupSelectionDirty, setDupSelectionDirty] = useState(false)
  const [trash, setTrash] = useState<PeachTrashPayload | null>(null)
  const [trashLoading, setTrashLoading] = useState(false)
  const [trashPage, setTrashPage] = useState(0)
  const [restoringId, setRestoringId] = useState<string | null>(null)

  // Tab 4: 标签清洗与规则编辑器
  const [createMissingNfo, setCreateMissingNfo] = useState(true)
  const [backupNfo, setBackupNfo] = useState(true)
  const [tagsForceRecheck, setTagsForceRecheck] = useState(false)
  const [tagFilter, setTagFilter] = useState<TagFilter>('ALL')
  const [rulesText, setRulesText] = useState('')
  const [rulesLoaded, setRulesLoaded] = useState(false)
  const [rulesDirty, setRulesDirty] = useState(false)
  const [rulesError, setRulesError] = useState('')
  const [rulesSaving, setRulesSaving] = useState(false)

  // Tab 5: 馆藏维护
  const [maintenance, setMaintenance] = useState<PeachMaintenancePayload | null>(null)
  const [maintenanceLoading, setMaintenanceLoading] = useState(false)

  // Tab 6: 回滚记录
  const [undoLogs, setUndoLogs] = useState<string[]>([])
  const [undoStatuses, setUndoStatuses] = useState<Record<string, PeachUndoBatchStatus>>({})
  const [undoLoading, setUndoLoading] = useState(false)
  const [rollingBackLog, setRollingBackLog] = useState<string | null>(null)
  const [lastUndoResult, setLastUndoResult] = useState<{ logName: string; result: PeachUndoResult } | null>(null)
  const [blockedUndo, setBlockedUndo] = useState<{
    logName: string
    blockedBy: string[]
    details: PeachUndoBlockedDetail[]
    errors: string[]
  } | null>(null)

  const sourcesInitializedRef = useRef(false)
  const selectAllSourcesRef = useRef<HTMLInputElement | null>(null)
  const rulesSectionRef = useRef<HTMLDivElement | null>(null)
  const dupBaseStaleRef = useRef<boolean>(false)
  const tabRef = useRef<PeachTab>(tab)
  const onAuthRef = useRef(onAuthRequired)
  const privacyRef = useRef(privacyMode)
  const activeTaskMetaRef = useRef<PeachTaskSnapshot | null>(null)
  const mountedRef = useRef(true)

  useEffect(() => {
    tabRef.current = tab
  }, [tab])
  useEffect(() => {
    onAuthRef.current = onAuthRequired
  }, [onAuthRequired])
  useEffect(() => {
    privacyRef.current = privacyMode
    if (privacyMode) {
      // 切换进入隐私模式时清空顶部已有提示，避免残留分组名、路径或报错原文
      setNotice(null)
    }
  }, [privacyMode])
  useEffect(() => {
    activeTaskMetaRef.current = activeTask
  }, [activeTask])
  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  const reportError = useCallback((err: unknown, fallback = '操作失败') => {
    if (err instanceof AuthRequiredError) {
      onAuthRef.current()
      return
    }
    const raw = err instanceof Error ? err.message : fallback
    setNotice({
      kind: 'danger',
      message: privacyRef.current ? '操作失败（已开启隐私模式，关闭后可查看错误详情）' : raw,
    })
  }, [])

  const markAllPreviewsStale = useCallback(() => {
    setResults((prev) => {
      const next: Partial<Record<PreviewSlot, ResultEntry>> = {}
      for (const [k, v] of Object.entries(prev)) {
        if (v && isPreviewSlot(k)) {
          next[k] = { ...v, ready: false, stale: true }
        }
      }
      return next
    })
  }, [])

  const handleInboxNotice = useCallback((kind: NoticeState['kind'], message: string) => {
    setNotice({ kind, message })
  }, [])

  const handleInboxScanStarted = useCallback((
    taskId: string,
    reused?: boolean,
    kind: 'inbox' | 'inbox-execute' = 'inbox',
  ) => {
    const isExecKind = kind === 'inbox-execute'
    setCancelRequested(false)
    setActiveTask({
      id: taskId,
      kind,
      execute: isExecKind,
      status: 'running',
      progress: {
        stage: isExecKind ? '移动待整理文件' : '扫描待整理目录',
        directories: 0,
        files: 0,
        bytes_read: 0,
        cache_hits: 0,
      },
      elapsed: 0,
    })
    if (isExecKind) markAllPreviewsStale()
    setNotice({
      kind: 'info',
      message: reused
        ? '已有相同任务正在运行，已接管进度'
        : (isExecKind ? '已启动待整理批量移动任务' : '已启动待整理只读分组扫描'),
    })
  }, [markAllPreviewsStale])

  const handleLibraryScanStarted = useCallback((
    taskId: string,
    reused?: boolean,
    kind: 'library' | 'library-execute' = 'library',
  ) => {
    const isExecKind = kind === 'library-execute'
    setCancelRequested(false)
    setActiveTask({
      id: taskId,
      kind,
      execute: isExecKind,
      status: 'running',
      progress: {
        stage: isExecKind ? '移动库内媒体文件' : '扫描已入库媒体清单',
        directories: 0,
        files: 0,
        bytes_read: 0,
        cache_hits: 0,
      },
      elapsed: 0,
    })
    if (isExecKind) {
      markAllPreviewsStale()
      setLastLibraryExecuteResult(null)
    }
    setNotice({
      kind: 'info',
      message: reused
        ? '已有相同任务正在运行，已接管进度'
        : (isExecKind ? '已启动库内整理批量移动任务' : '已启动库内只读清单扫描'),
    })
  }, [markAllPreviewsStale])

  const handleLibraryExecuteStarted = useCallback((taskId: string, reused?: boolean) => {
    handleLibraryScanStarted(taskId, reused, 'library-execute')
  }, [handleLibraryScanStarted])

  const markSinglePreviewStale = useCallback((slot: PreviewSlot) => {
    setResults((prev) => {
      const existing = prev[slot]
      if (!existing) return prev
      return {
        ...prev,
        [slot]: { ...existing, ready: false, stale: true },
      }
    })
  }, [])

  const loadPreviewPage = useCallback(
    async (slot: PreviewSlot, offset: number, category = '') => {
      const limit = slot === 'organize' ? ORGANIZE_PAGE_SIZE : slot === 'clean-tags' ? TAGS_PAGE_SIZE : CLEANUP_PAGE_SIZE
      setLoadingPage(slot)
      try {
        const res = await api.getPeachPreviewItems(slot, offset, limit, slot === 'organize' ? category : '')
        if (!mountedRef.current) return
        setPagedData((prev) => ({ ...prev, [slot]: res }))
        if (slot === 'organize') setOrgCategory(category)
      } catch (err) {
        if (mountedRef.current) reportError(err, '读取预览明细失败')
      } finally {
        if (mountedRef.current) setLoadingPage((cur) => (cur === slot ? null : cur))
      }
    },
    [reportError],
  )

  const loadWorkbench = useCallback(async () => {
    try {
      const data = await api.getPeachWorkbench()
      if (!mountedRef.current) return
      setWorkbench(data)
    } catch (err) {
      if (mountedRef.current) reportError(err, '读取工作台状态失败')
    }
  }, [reportError])

  const loadStatus = useCallback(async () => {
    try {
      const data = await api.getPeachStatus()
      if (!mountedRef.current) return
      setStatus(data)
      const names = (data.source_items || []).map((item) => item.name)
      setSelectedSources((prev) => {
        if (!sourcesInitializedRef.current) {
          sourcesInitializedRef.current = true
          return new Set(names)
        }
        return new Set(names.filter((name) => prev.has(name)))
      })
    } catch (err) {
      if (mountedRef.current) reportError(err, '读取 Peach 状态失败')
    }
  }, [reportError])

  const loadTrash = useCallback(async () => {
    setTrashLoading(true)
    try {
      const data = await api.getPeachTrash()
      if (!mountedRef.current) return
      setTrash(data)
      setTrashPage(0)
    } catch (err) {
      if (mountedRef.current) reportError(err, '读取回收站失败')
    } finally {
      if (mountedRef.current) setTrashLoading(false)
    }
  }, [reportError])

  const loadMaintenance = useCallback(async () => {
    setMaintenanceLoading(true)
    try {
      const data = await api.getPeachMaintenance()
      if (!mountedRef.current) return
      setMaintenance(data)
    } catch (err) {
      if (mountedRef.current) reportError(err, '读取馆藏维护报告失败')
    } finally {
      if (mountedRef.current) setMaintenanceLoading(false)
    }
  }, [reportError])

  const loadUndoLogs = useCallback(async () => {
    setUndoLoading(true)
    try {
      const data = await api.getPeachUndoLogs()
      if (!mountedRef.current) return
      setUndoLogs(data.logs || [])
      setUndoStatuses(data.statuses || {})
    } catch (err) {
      if (mountedRef.current) reportError(err, '读取回滚记录失败')
    } finally {
      if (mountedRef.current) setUndoLoading(false)
    }
  }, [reportError])

  const loadRules = useCallback(
    async (confirmDiscard = false) => {
      if (privacyRef.current) return
      if (confirmDiscard && rulesDirty && !window.confirm('当前规则有未保存修改，确定重新加载并覆盖吗？')) {
        return
      }
      setRulesError('')
      try {
        const data = await api.getPeachRules()
        if (!mountedRef.current) return
        setRulesText(JSON.stringify(data, null, 2))
        setRulesLoaded(true)
        setRulesDirty(false)
      } catch (err) {
        if (mountedRef.current) reportError(err, '读取标签规则失败')
      }
    },
    [reportError, rulesDirty],
  )

  const restoreTasksAndPreviews = useCallback(async () => {
    try {
      const snapshot = await api.getPeachTasks()
      if (!mountedRef.current) return
      const previews = asRecord(snapshot.previews)
      const nextResults: Partial<Record<PreviewSlot, ResultEntry>> = {}
      const loadedSlots: PreviewSlot[] = []

      for (const [slotKey, rawEntry] of Object.entries(previews)) {
        if (!isPreviewSlot(slotKey)) continue
        const summary = rawEntry as PeachPreviewSummary | undefined
        if (!summary?.result) continue
        const data = asRecord(summary.result)
        const isExec = asStr(data.mode) === 'EXECUTE'
        const entry = buildResultEntry(slotKey, data, isExec, Boolean(summary.stale), summary.preview_id, summary.created_at)
        nextResults[slotKey] = entry
        loadedSlots.push(slotKey)

        if (slotKey === 'organize') {
          const opts = asRecord(data.options || summary.options)
          if ('review_codes' in opts) {
            setReviewCodes(Boolean(opts.review_codes))
          }
          if (Array.isArray(opts.selected_sources) && !opts.review_codes) {
            setSelectedSources(new Set(asStrArray(opts.selected_sources)))
          }
          if ('clean_names' in opts) setCleanNames(Boolean(opts.clean_names))
          if ('skip_exact_dups' in opts) setSkipExactDups(Boolean(opts.skip_exact_dups))
          if ('cleanup_empty_subdirs' in opts) setCleanupEmptySubdirs(Boolean(opts.cleanup_empty_subdirs))
        } else if (slotKey === 'clean-tags') {
          const opts = asRecord(data.options || summary.options)
          if ('create_missing_nfo' in opts) setCreateMissingNfo(Boolean(opts.create_missing_nfo))
          if ('backup_nfo' in opts) setBackupNfo(Boolean(opts.backup_nfo))
        } else if (slotKey === 'cleanup:duplicate') {
          const opts = asRecord(data.options || summary.options)
          if (opts.keep_overrides && typeof opts.keep_overrides === 'object' && !Array.isArray(opts.keep_overrides)) {
            const ov: Record<string, string> = {}
            for (const [gk, gv] of Object.entries(opts.keep_overrides as Record<string, unknown>)) {
              if (typeof gv === 'string') ov[gk] = gv
            }
            setDupKeepOverrides(ov)
          }
          if (Array.isArray(opts.skip_groups)) {
            setDupSkipGroups(new Set(asStrArray(opts.skip_groups)))
          }
          setDupSelectionDirty(false)
        }
      }

      if (loadedSlots.length > 0) {
        setResults((prev) => ({ ...prev, ...nextResults }))
      }

      if (snapshot.active?.id && snapshot.active.status === 'running') {
        setActiveTask(snapshot.active)
        setCancelRequested(Boolean(snapshot.active.progress?.cancel_requested))
      } else {
        setActiveTask(null)
        setCancelRequested(false)
      }

      // 预拉取各预览槽第 1 页明细
      for (const slotKey of loadedSlots) {
        const entry = nextResults[slotKey]
        if (entry && !entry.execute) {
          void loadPreviewPage(slotKey, 0, '')
        }
      }
    } catch (err) {
      if (mountedRef.current) reportError(err, '同步任务与预览状态失败')
    }
  }, [loadPreviewPage, reportError])

  const handleRefreshAll = useCallback(async () => {
    setRefreshing(true)
    setNotice(null)
    try {
      await Promise.all([loadStatus(), loadWorkbench(), restoreTasksAndPreviews()])
      const curTab = tabRef.current
      if (curTab === 'inbox') setInboxRefreshTick((t) => t + 1)
      else if (curTab === 'library') setLibraryRefreshTick((t) => t + 1)
      else if (curTab === 'cleanup') await loadTrash()
      else if (curTab === 'maintenance') await loadMaintenance()
      else if (curTab === 'undo') await loadUndoLogs()
      else if (curTab === 'tags' && !privacyRef.current && !rulesDirty) await loadRules(false)
    } finally {
      if (mountedRef.current) setRefreshing(false)
    }
  }, [loadMaintenance, loadRules, loadStatus, loadTrash, loadUndoLogs, loadWorkbench, restoreTasksAndPreviews, rulesDirty])

  // 初始化加载
  useEffect(() => {
    void loadStatus()
    void loadWorkbench()
    void restoreTasksAndPreviews()
  }, [loadStatus, loadWorkbench, restoreTasksAndPreviews])

  // 切换 Tab 时按需加载
  useEffect(() => {
    if (tab === 'workbench') {
      void loadWorkbench()
    } else if (tab === 'cleanup') {
      void loadTrash()
    } else if (tab === 'maintenance') {
      void loadMaintenance()
    } else if (tab === 'undo') {
      void loadUndoLogs()
    } else if (tab === 'tags') {
      if (!rulesLoaded && !privacyMode) {
        void loadRules(false)
      }
    }
  }, [tab, loadWorkbench, loadTrash, loadMaintenance, loadUndoLogs, loadRules, rulesLoaded, privacyMode])

  // 隐私模式关闭时如未加载规则且在标签页，自动加载
  useEffect(() => {
    if (!privacyMode && tab === 'tags' && !rulesLoaded) {
      void loadRules(false)
    }
  }, [privacyMode, tab, rulesLoaded, loadRules])

  // 全选来源目录 checkbox 的 indeterminate 状态
  useEffect(() => {
    const total = status?.source_items?.length || 0
    if (selectAllSourcesRef.current) {
      selectAllSourcesRef.current.indeterminate = selectedSources.size > 0 && selectedSources.size < total
    }
  }, [selectedSources, status?.source_items])

  // 运行中任务轮询（每 1.5s，页面隐藏时暂停）
  const activeTaskId = activeTask?.status === 'running' ? activeTask.id : null
  useEffect(() => {
    if (!activeTaskId) return
    let stopped = false
    let finished = false
    let timerId: number | null = null

    const handleFinish = async (snap: PeachTaskSnapshot) => {
      if (finished || !mountedRef.current) return
      finished = true
      setActiveTask(null)
      setCancelRequested(false)

      const kind = asStr(snap.kind || activeTaskMetaRef.current?.kind)
      const mode = asStr(snap.mode || activeTaskMetaRef.current?.mode)
      const isExec = Boolean(snap.execute || activeTaskMetaRef.current?.execute)
      const label = KIND_LABELS[kind] || '后台任务'

      if (snap.status === 'completed') {
        const resData = asRecord(snap.result)
        if (resData.error) {
          setNotice({
            kind: 'danger',
            message: privacyRef.current ? `${label}失败（关闭隐私模式查看详情）` : `${label}失败：${asStr(resData.error)}`,
          })
        } else if (kind === 'maintenance') {
          setNotice({ kind: 'success', message: '馆藏维护检查已完成' })
          await loadMaintenance()
        } else if (kind === 'inbox') {
          setInboxRefreshTick((t) => t + 1)
          setNotice({ kind: 'success', message: '待整理分组扫描完成' })
        } else if (kind === 'library') {
          setLibraryRefreshTick((t) => t + 1)
          setNotice({ kind: 'success', message: '库内清单扫描完成' })
        } else if (kind === 'library-execute') {
          markAllPreviewsStale()
          setLibraryRefreshTick((t) => t + 1)
          void loadUndoLogs()
          setLastLibraryExecuteResult({
            task_id: snap.id,
            status: snap.status,
            result: resData,
          })
          const okG = asNum(resData.succeeded_groups)
          const skG = asNum(resData.skipped_groups)
          const flG = asNum(resData.failed_groups)
          const mv = asNum(resData.moved)
          const logName = asStr(resData.undo_log_name || resData.batch_name || resData.log_name)
          const safeLogText = logName && !privacyRef.current ? ` · 回滚日志 ${logName}` : ''
          setNotice({
            kind: resData.stopped_early || flG > 0 ? 'warning' : 'success',
            message: `库内整理执行完成：成功 ${okG} 组（${mv} 个文件），跳过 ${skG} 组，失败 ${flG} 组${safeLogText}${resData.stopped_early ? '（已按请求安全停止）' : ''}`,
          })
        } else if (kind === 'inbox-execute') {
          markAllPreviewsStale()
          setInboxRefreshTick((t) => t + 1)
          setLibraryRefreshTick((t) => t + 1)
          void loadUndoLogs()
          const okG = asNum(resData.succeeded_groups)
          const skG = asNum(resData.skipped_groups)
          const flG = asNum(resData.failed_groups)
          const mv = asNum(resData.moved)
          setNotice({
            kind: resData.stopped_early || flG > 0 ? 'warning' : 'success',
            message: `待整理执行完成：成功 ${okG} 组（${mv} 个文件），跳过 ${skG} 组，失败 ${flG} 组${resData.stopped_early ? '（已按请求安全停止）' : ''}`,
          })
        } else {
          const slot: PreviewSlot | null =
            kind === 'organize'
              ? 'organize'
              : kind === 'clean-tags'
                ? 'clean-tags'
                : kind === 'cleanup'
                  ? mode === 'dislike'
                    ? 'cleanup:dislike'
                    : 'cleanup:duplicate'
                  : null

          if (slot) {
            if (isExec) {
              markAllPreviewsStale()
            }
            const entry = buildResultEntry(slot, resData, isExec, false)
            setResults((prev) => ({ ...prev, [slot]: entry }))
            if (slot === 'organize') {
              setSelectedVideos(new Set())
              setOrgCategory('')
            }
            if (slot === 'cleanup:duplicate' && !isExec) {
              setDupSelectionDirty(false)
            }
            if (!isExec) {
              await loadPreviewPage(slot, 0, '')
            }
          }
          if (kind === 'organize' && isExec) {
            setLibraryRefreshTick((t) => t + 1)
            void loadUndoLogs()
          }
          if (kind === 'cleanup' && isExec) {
            setInboxRefreshTick((t) => t + 1)
            setLibraryRefreshTick((t) => t + 1)
            void loadTrash()
          }
          setNotice({
            kind: resData.stopped_early ? 'warning' : 'success',
            message: `${label}${isExec ? '执行' : '预览'}${resData.stopped_early ? '已安全提前停止' : '完成'}`,
          })
        }
      } else if (snap.status === 'cancelled') {
        if (kind === 'inbox-execute') {
          setInboxRefreshTick((t) => t + 1)
          setLibraryRefreshTick((t) => t + 1)
          void loadUndoLogs()
        } else if (kind === 'library-execute') {
          setLibraryRefreshTick((t) => t + 1)
          void loadUndoLogs()
        }
        setNotice({ kind: 'warning', message: `${label}已取消` })
      } else if (snap.status === 'failed' || snap.status === 'interrupted') {
        setNotice({
          kind: 'danger',
          message: privacyRef.current
            ? `${label}中断或失败（关闭隐私模式查看详情）`
            : `${label}失败：${snap.error || '未知错误'}`,
        })
      }

      void loadWorkbench()
      void loadStatus()
    }

    const pollOnce = async () => {
      if (stopped || document.hidden) return
      try {
        const snap = await api.getPeachTask(activeTaskId)
        if (stopped || !mountedRef.current) return
        if (snap.status === 'running') {
          setActiveTask(snap)
          if (snap.progress?.cancel_requested) {
            setCancelRequested(true)
          }
        } else {
          stopped = true
          if (timerId !== null) {
            window.clearInterval(timerId)
            timerId = null
          }
          await handleFinish(snap)
        }
      } catch (err) {
        if (stopped || !mountedRef.current) return
        if (err instanceof AuthRequiredError) {
          stopped = true
          if (timerId !== null) {
            window.clearInterval(timerId)
            timerId = null
          }
          onAuthRef.current()
        }
      }
    }

    const onVisibility = () => {
      if (!document.hidden && !stopped) {
        void pollOnce()
      }
    }

    document.addEventListener('visibilitychange', onVisibility)
    timerId = window.setInterval(() => {
      void pollOnce()
    }, 1500)

    return () => {
      stopped = true
      finished = true
      document.removeEventListener('visibilitychange', onVisibility)
      if (timerId !== null) {
        window.clearInterval(timerId)
      }
    }
  }, [activeTaskId, loadMaintenance, loadPreviewPage, loadStatus, loadTrash, loadUndoLogs, loadWorkbench, markAllPreviewsStale])

  const handleCancelTask = useCallback(async () => {
    if (!activeTask?.id) return
    setCancelRequested(true)
    try {
      await api.cancelPeachTask(activeTask.id)
      setNotice({
        kind: 'info',
        message: activeTask.execute ? '已请求停止，将在处理完当前文件后安全退出' : '已发送取消信号，正在停止扫描…',
      })
    } catch (err) {
      setCancelRequested(false)
      reportError(err, '取消任务失败')
    }
  }, [activeTask, reportError])

  const startTask = useCallback(
    async (
      endpoint: 'organize' | 'cleanup' | 'clean-tags' | 'maintenance',
      payload: Record<string, any>,
      meta: { kind: string; mode?: string; execute?: boolean },
    ) => {
      if (activeTask?.status === 'running' || startingAction) return
      setStartingAction(true)
      setNotice(null)
      try {
        const started = await api.startPeachAction(endpoint, payload)
        if (!mountedRef.current) return
        setCancelRequested(false)
        setActiveTask({
          id: started.task_id,
          kind: meta.kind,
          mode: meta.mode,
          execute: Boolean(meta.execute),
          status: 'running',
          progress: {
            stage: meta.execute ? '正在准备执行' : '正在启动扫描',
            directories: 0,
            files: 0,
            bytes_read: 0,
            cache_hits: 0,
          },
          elapsed: 0,
        })
        if (meta.execute) {
          markAllPreviewsStale()
        }
        setNotice({
          kind: 'info',
          message: started.reused ? '已有相同任务正在运行，已接管实时进度' : `已启动${KIND_LABELS[meta.kind] || '后台任务'}`,
        })
      } catch (err) {
        reportError(err, '启动任务失败')
      } finally {
        if (mountedRef.current) setStartingAction(false)
      }
    },
    [activeTask?.status, markAllPreviewsStale, reportError, startingAction],
  )

  // ---- Tab 1 Actions ----
  const handleProbeStorage = useCallback(async () => {
    setProbing(true)
    setNotice(null)
    try {
      const data = await api.probePeachStorage()
      if (!mountedRef.current) return
      setProbe(data)
    } catch (err) {
      reportError(err, '探测同卷硬链接能力失败')
    } finally {
      if (mountedRef.current) setProbing(false)
    }
  }, [reportError])

  const handleMarkStep = useCallback(
    async (step: 'peach_scrape' | 'peach_refresh') => {
      setMarkingStep(true)
      try {
        await api.markPeachWorkbenchStep(step)
        setNotice({ kind: 'success', message: '已标记此步骤完成' })
        await loadWorkbench()
      } catch (err) {
        reportError(err, '标记步骤完成失败')
      } finally {
        if (mountedRef.current) setMarkingStep(false)
      }
    },
    [loadWorkbench, reportError],
  )

  // ---- Tab 2 Actions ----
  const handleRunOrganize = useCallback(
    async (execute: boolean) => {
      const prev = results.organize
      if (execute) {
        if (!prev?.ready || prev.stale || !prev.previewId) return
        if (reviewCodes) {
          if (privacyMode || selectedVideos.size === 0) return
          if (!window.confirm(`确认调整已勾选的 ${selectedVideos.size} 部影片及其配套文件吗？系统会生成回滚记录。`)) return
        } else {
          if (!window.confirm(`确认执行整理并移动 ${prev.count} 个文件吗？系统会生成回滚记录。`)) return
        }
      } else {
        if (!reviewCodes && selectedSources.size === 0) {
          setNotice({ kind: 'warning', message: '请至少选择一个外部来源目录' })
          return
        }
        setSelectedVideos(new Set())
      }

      const payload: Record<string, any> = {
        execute,
        selected_sources: [...selectedSources],
        review_codes: reviewCodes,
        clean_names: cleanNames,
        skip_exact_dups: skipExactDups,
        cleanup_empty_subdirs: cleanupEmptySubdirs,
        force_recheck: orgForceRecheck,
      }
      if (execute && prev?.previewId) {
        payload.preview_id = prev.previewId
      }
      if (reviewCodes && execute) {
        payload.selected_videos = [...selectedVideos]
      }
      await startTask('organize', payload, { kind: 'organize', execute })
    },
    [cleanNames, cleanupEmptySubdirs, orgForceRecheck, privacyMode, results.organize, reviewCodes, selectedSources, selectedVideos, skipExactDups, startTask],
  )

  const handleSelectAllOrganizeVideos = useCallback(async () => {
    const orgEntry = results.organize
    if (!orgEntry?.previewId || orgEntry.stale) return
    setSelectingAllVideos(true)
    try {
      const res = await api.getPeachPreviewVideos(orgCategory)
      if (!mountedRef.current) return
      if (res.stale || res.preview_id !== orgEntry.previewId) {
        setNotice({ kind: 'warning', message: '整理预览已过期或更新，请重新预览后再选择' })
        return
      }
      setSelectedVideos((prev) => {
        const next = new Set(prev)
        for (const v of res.videos || []) next.add(v)
        return next
      })
    } catch (err) {
      reportError(err, '获取全部候选影片失败')
    } finally {
      if (mountedRef.current) setSelectingAllVideos(false)
    }
  }, [orgCategory, reportError, results.organize])

  // ---- Tab 3 Actions ----
  const handleRunCleanup = useCallback(
    async (execute: boolean) => {
      const slot: PreviewSlot = cleanupMode === 'dislike' ? 'cleanup:dislike' : 'cleanup:duplicate'
      const prev = results[slot]
      if (execute) {
        if (!prev?.ready || prev.stale || !prev.previewId) return
        if (cleanupMode === 'duplicate' && dupSelectionDirty) {
          setNotice({ kind: 'warning', message: '保留项或跳过分组已更改，请先重新预览再执行清理' })
          return
        }
        const ok = window.confirm(
          `确认将本次预览的 ${prev.count} 个文件移入回收站吗？\n文件将保留 ${Math.round((trash?.retention || 7 * 86400) / 86400)} 天，到期后自动永久删除。`,
        )
        if (!ok) return
      }

      const payload: Record<string, any> = {
        execute,
        mode: cleanupMode,
        force_recheck: cleanupForceRecheck,
      }
      if (execute && prev?.previewId) {
        payload.preview_id = prev.previewId
      }
      if (cleanupMode === 'duplicate') {
        payload.keep_overrides = { ...dupKeepOverrides }
        payload.skip_groups = [...dupSkipGroups]
      }
      await startTask('cleanup', payload, { kind: 'cleanup', mode: cleanupMode, execute })
    },
    [cleanupForceRecheck, cleanupMode, dupKeepOverrides, dupSelectionDirty, dupSkipGroups, results, startTask, trash?.retention],
  )

  const handleRestoreTrash = useCallback(
    async (id: string) => {
      if (restoringId) return
      setRestoringId(id)
      setNotice(null)
      try {
        await api.restorePeachTrash(id)
        if (!mountedRef.current) return
        markAllPreviewsStale()
        setNotice({ kind: 'success', message: '文件已恢复到原位置，同一次点踩不会再次触发删除' })
        await loadTrash()
        void loadWorkbench()
      } catch (err) {
        reportError(err, '恢复文件失败')
      } finally {
        if (mountedRef.current) setRestoringId(null)
      }
    },
    [loadTrash, loadWorkbench, markAllPreviewsStale, reportError, restoringId],
  )

  // ---- Tab 4 Actions ----
  const handleRunTags = useCallback(
    async (execute: boolean) => {
      const prev = results['clean-tags']
      if (execute) {
        if (!prev?.ready || prev.stale || !prev.previewId) return
        if (!window.confirm(`确认按当前规则写入标签吗？本次预计涉及 ${prev.count} 份 NFO 文件。`)) return
      }
      const payload: Record<string, any> = {
        execute,
        create_missing_nfo: createMissingNfo,
        backup_nfo: backupNfo,
        force_recheck: tagsForceRecheck,
      }
      if (execute && prev?.previewId) {
        payload.preview_id = prev.previewId
      }
      await startTask('clean-tags', payload, { kind: 'clean-tags', execute })
    },
    [backupNfo, createMissingNfo, results, startTask, tagsForceRecheck],
  )

  const handleValidateRules = useCallback(() => {
    try {
      JSON.parse(rulesText)
      setRulesError('')
      setNotice({ kind: 'success', message: 'JSON 格式校验通过' })
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'JSON 解析失败'
      setRulesError(msg)
      setNotice({ kind: 'danger', message: `JSON 校验失败：${msg}` })
    }
  }, [rulesText])

  const handleSaveRules = useCallback(async () => {
    let parsed: Record<string, any>
    try {
      const raw = JSON.parse(rulesText)
      if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
        throw new Error('规则根节点必须是 JSON 对象')
      }
      parsed = raw as Record<string, any>
      setRulesError('')
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'JSON 解析失败'
      setRulesError(msg)
      setNotice({ kind: 'danger', message: `保存前校验失败：${msg}` })
      return
    }
    setRulesSaving(true)
    setNotice(null)
    try {
      await api.savePeachRules(parsed)
      if (!mountedRef.current) return
      setRulesDirty(false)
      markSinglePreviewStale('clean-tags')
      setNotice({ kind: 'success', message: '标签规则已保存并生效，建议重新预览标签清洗' })
    } catch (err) {
      reportError(err, '保存标签规则失败')
    } finally {
      if (mountedRef.current) setRulesSaving(false)
    }
  }, [markSinglePreviewStale, reportError, rulesText])

  // ---- Tab 6 Actions ----
  const handleUndoLog = useCallback(
    async (logName: string) => {
      if (rollingBackLog) return
      const isLibraryBatch = undoStatuses[logName]?.origin === 'library'
      const isInboxBatch = undoStatuses[logName]?.origin === 'inbox'
      const isCodeReview = logName.startsWith('undo_log_codes_')
      const typeLabel = isLibraryBatch ? '库内整理' : isInboxBatch ? '待整理工作台' : isCodeReview ? '归档复核' : '普通整理'
      const ok = window.confirm(
        `确认回滚批次「${logName}」吗？\n类型：${typeLabel}。遇到同名文件时将跳过并保留现有文件。`,
      )
      if (!ok) return
      setRollingBackLog(logName)
      setNotice(null)
      setBlockedUndo(null)
      try {
        const res = await api.undoPeachLog(logName)
        if (!mountedRef.current) return
        if (Array.isArray(res.blocked_by) && res.blocked_by.length > 0) {
          setBlockedUndo({
            logName,
            blockedBy: res.blocked_by,
            details: Array.isArray(res.blocked_by_details) ? res.blocked_by_details : [],
            errors: Array.isArray(res.errors) ? res.errors : [],
          })
          setNotice({
            kind: 'warning',
            message: `回滚已阻断：请先撤回后续批次 ${res.blocked_by.join('、')}`,
          })
          return
        }
        setLastUndoResult({ logName, result: res })
        markAllPreviewsStale()
        if (res.library_needs_rescan || res.library_refreshed) {
          setLibraryRefreshTick((t) => t + 1)
        }
        const rescanHint = res.library_refreshed
          ? ' · 已同步更新库内清单并重开对应复查项'
          : res.library_needs_rescan
            ? ' · 已重开对应复查项，建议前往「库内整理」刷新核对'
            : ''
        const undoStatus = res.status || (res.failed > 0 ? 'needs_review' : 'completed')
        if (undoStatus === 'waiting_retry') {
          setNotice({
            kind: 'warning',
            message: `回滚等待重试：部分文件暂时不可见或挂载异常（本次恢复 ${res.restored} 个，未标为完成）${rescanHint}`,
          })
        } else if (undoStatus === 'running' || res.batch_running) {
          setNotice({
            kind: 'warning',
            message: '该整理批次仍在执行中，请等待批次结束后再回滚',
          })
        } else if (undoStatus === 'needs_review' || res.failed > 0) {
          setNotice({
            kind: 'warning',
            message: `回滚待人工核对：恢复 ${res.restored} 个文件，失败/待核对 ${res.failed} 个${rescanHint}`,
          })
        } else {
          setNotice({
            kind: 'success',
            message: `回滚完成：恢复 ${res.restored} 个文件，失败 ${res.failed} 个${rescanHint}`,
          })
        }
        await loadUndoLogs()
        void loadWorkbench()
      } catch (err) {
        const typedErr = err as Error & {
          status?: number
          blocked_by?: string[]
          blocked_by_details?: PeachUndoBlockedDetail[]
          errors?: string[]
        }
        const blockedBy = Array.isArray(typedErr?.blocked_by) ? typedErr.blocked_by : []
        const details = Array.isArray(typedErr?.blocked_by_details) ? typedErr.blocked_by_details : []
        if (typedErr?.status === 409 || blockedBy.length > 0 || details.length > 0) {
          const allNames = blockedBy.length > 0 ? blockedBy : details.map((d) => d.batch_name).filter(Boolean)
          setBlockedUndo({
            logName,
            blockedBy: allNames,
            details,
            errors: Array.isArray(typedErr?.errors) ? typedErr.errors : [typedErr?.message || '回滚被后续批次阻断'],
          })
          setNotice({
            kind: 'warning',
            message: allNames.length > 0
              ? `回滚已阻断：请先撤回后续批次 ${allNames.join('、')}`
              : '回滚已阻断（409）：存在依赖冲突或后续批次变更，未执行回滚',
          })
          return
        }
        reportError(err, '回滚失败')
      } finally {
        if (mountedRef.current) setRollingBackLog(null)
      }
    },
    [loadUndoLogs, loadWorkbench, markAllPreviewsStale, reportError, rollingBackLog, undoStatuses],
  )

  const busy = activeTask?.status === 'running' || startingAction

  // 派生视图数据
  const orgResult = results.organize
  const orgPaged = pagedData.organize
  const orgItems = useMemo(() => {
    if (orgPaged?.items) return orgPaged.items
    const sample = orgResult?.data?.sample_items
    return Array.isArray(sample) ? (sample as Array<Record<string, any>>) : []
  }, [orgPaged, orgResult])

  const orgPageVideos = useMemo(
    () =>
      orgItems
        .filter((item) => asStr(item.status) === 'PLANNED' && asStr(item.video_group) && asStr(item.video_group) === asStr(item.src))
        .map((item) => asStr(item.src)),
    [orgItems],
  )

  const cleanupSlot: PreviewSlot = cleanupMode === 'dislike' ? 'cleanup:dislike' : 'cleanup:duplicate'
  const cleanupResult = results[cleanupSlot]
  const cleanupPaged = pagedData[cleanupSlot]

  const dupGroups = useMemo(() => {
    if (cleanupMode !== 'duplicate') return []
    const raw = cleanupPaged?.items ?? (Array.isArray(cleanupResult?.data?.groups) ? cleanupResult.data.groups : [])
    return parseDupGroups(raw as Array<Record<string, any>>)
  }, [cleanupMode, cleanupPaged, cleanupResult])

  const dislikeItems = useMemo(() => {
    if (cleanupMode !== 'dislike') return []
    const raw = cleanupPaged?.items ?? (Array.isArray(cleanupResult?.data?.items) ? cleanupResult.data.items : [])
    return raw as Array<Record<string, any>>
  }, [cleanupMode, cleanupPaged, cleanupResult])

  const tagsResult = results['clean-tags']
  const tagsPaged = pagedData['clean-tags']
  const tagAllItems = useMemo(() => {
    if (tagsPaged?.items) return tagsPaged.items
    const changes = tagsResult?.data?.changes
    return Array.isArray(changes) ? (changes as Array<Record<string, any>>) : []
  }, [tagsPaged, tagsResult])

  const filteredTagItems = useMemo(() => {
    if (tagFilter === 'ALL') return tagAllItems
    return tagAllItems.filter((item) => asStr(item.action) === tagFilter)
  }, [tagAllItems, tagFilter])

  const peachSyncUrl = useMemo(() => buildSafePeachUrl(maintenance?.url, '/data-cleanup/resource-sync'), [maintenance?.url])
  const peachOrphanUrl = useMemo(() => buildSafePeachUrl(maintenance?.url, '/data-cleanup/orphan-records'), [maintenance?.url])

  const trashItems = trash?.items || []
  const trashTotalPages = Math.max(1, Math.ceil(trashItems.length / TRASH_PAGE_SIZE))
  const visibleTrashItems = useMemo(
    () => trashItems.slice(trashPage * TRASH_PAGE_SIZE, (trashPage + 1) * TRASH_PAGE_SIZE),
    [trashItems, trashPage],
  )

  const orgVideoCounts = asRecord(orgResult?.data?.video_counts)
  const isOrgReviewResult = Boolean(orgResult?.data?.options?.review_codes)
  const orgCandidateVideos = asNum(orgResult?.data?.candidate_videos)

  const orgCanExecute = Boolean(
    !busy &&
      orgResult?.ready &&
      !orgResult.stale &&
      orgResult.previewId &&
      (!reviewCodes || (selectedVideos.size > 0 && !privacyMode && isOrgReviewResult)),
  )

  const cleanupCanExecute = Boolean(
    !busy &&
      cleanupResult?.ready &&
      !cleanupResult.stale &&
      cleanupResult.previewId &&
      (cleanupMode !== 'duplicate' || !dupSelectionDirty),
  )

  const tagsCanExecute = Boolean(!busy && tagsResult?.ready && !tagsResult.stale && tagsResult.previewId)

  const noticeColors = (kind: NoticeState['kind']) => {
    if (kind === 'success') return { bg: 'var(--success-soft)', border: 'var(--success)', text: 'var(--success)' }
    if (kind === 'warning') return { bg: 'var(--warning-soft)', border: 'var(--warning-border)', text: 'var(--warning)' }
    if (kind === 'danger') return { bg: 'var(--danger-soft)', border: 'var(--danger)', text: 'var(--danger)' }
    return { bg: 'var(--info-soft)', border: 'var(--info)', text: 'var(--info)' }
  }

  const renderPager = (slot: PreviewSlot, totalFallback: number, pageSize: number) => {
    const pg = pagedData[slot]
    const total = pg?.total ?? totalFallback
    if (total <= pageSize) return null
    const offset = pg?.offset ?? 0
    const limit = pg?.limit ?? pageSize
    const currentPage = Math.floor(offset / limit) + 1
    const totalPages = Math.max(1, Math.ceil(total / limit))
    const isLoading = loadingPage === slot
    return (
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 12,
          padding: '12px 16px',
          borderTop: '1px solid var(--line-soft)',
          background: 'var(--surface)',
          flexWrap: 'wrap',
        }}
      >
        <span className="muted" style={{ fontSize: 12 }}>
          第 <span className="mono">{currentPage}</span> / <span className="mono">{totalPages}</span> 页 · 共 <span className="mono">{total}</span> 项
        </span>
        <div style={{ display: 'flex', gap: 8 }}>
          <button
            type="button"
            className="btn btn--sm"
            disabled={isLoading || offset <= 0}
            onClick={() => void loadPreviewPage(slot, Math.max(0, offset - limit), slot === 'organize' ? orgCategory : '')}
          >
            上一页
          </button>
          <button
            type="button"
            className="btn btn--sm"
            disabled={isLoading || offset + limit >= total}
            onClick={() => void loadPreviewPage(slot, offset + limit, slot === 'organize' ? orgCategory : '')}
          >
            下一页
          </button>
        </div>
      </div>
    )
  }

  const renderActiveTaskBar = () => {
    if (!activeTask || activeTask.status !== 'running') return null
    const p = activeTask.progress
    const kindLabel = KIND_LABELS[activeTask.kind || ''] || '后台任务'
    const isMoveStage = Boolean(activeTask.execute && asNum(p?.planned_files) > 0)
    const curTotal = asNum(p?.current_total)
    const curBytes = asNum(p?.current_bytes)
    const curPct = curTotal > 0 ? Math.min(100, (curBytes / curTotal) * 100) : 0
    const speedMbps = asNum(p?.recent_speed_bps) > 0 ? (asNum(p?.recent_speed_bps) / 1e6).toFixed(1) : ''
    const taskTab = kindToTab(activeTask.kind)
    const stallState = p?.stall_state || ''

    return (
      <section
        className="card"
        style={{
          padding: '14px 18px',
          marginBottom: 18,
          borderColor: stallState === 'stalled' ? 'var(--warning)' : 'var(--primary)',
          background: stallState === 'stalled' ? 'var(--warning-soft)' : 'var(--primary-soft)',
          display: 'flex',
          flexDirection: 'column',
          gap: 10,
        }}
        aria-live="polite"
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span className="badge badge--downloading">
            <span className="dot" />
            {kindLabel} · {activeTask.execute ? '执行中' : '预览扫描中'}
          </span>
          <span style={{ fontSize: 13, fontWeight: 600 }}>{p?.stage || '处理中'}</span>
          <span className="muted mono" style={{ fontSize: 12 }}>
            已用 {formatDuration(activeTask.elapsed)}
          </span>
          {stallState === 'stalled' && (
            <span className="badge badge--conflict">疑似停滞{p?.stall_seconds ? `（${p.stall_seconds} 秒）` : ''}</span>
          )}
          {stallState === 'waiting_disk' && (
            <span className="badge badge--retrying">等待磁盘响应{p?.stall_seconds ? `（已静默 ${p.stall_seconds} 秒）` : ''}</span>
          )}
          <div style={{ flex: 1 }} />
          {taskTab !== tab && (
            <button type="button" className="btn btn--sm" onClick={() => setTab(taskTab)}>
              <Icon name="arrow-right" size={14} />
              查看进度
            </button>
          )}
          <button
            type="button"
            className="btn btn--danger btn--sm"
            disabled={cancelRequested || Boolean(p?.cancel_requested)}
            onClick={() => void handleCancelTask()}
          >
            <Icon name="x" size={14} />
            {cancelRequested || p?.cancel_requested
              ? '正在停止…'
              : activeTask.execute
                ? '处理完当前文件后停止'
                : '取消扫描'}
          </button>
        </div>

        <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', fontSize: 12, color: 'var(--text-muted)' }}>
          <span>目录 <b className="mono">{asNum(p?.directories)}</b></span>
          <span>文件 <b className="mono">{asNum(p?.files)}</b></span>
          <span>实读 <b className="mono">{formatMiB(p?.bytes_read)}</b></span>
          <span>索引命中 <b className="mono">{asNum(p?.cache_hits)}</b></span>
          {asNum(p?.speed_mbps) > 0 && <span>速率 <b className="mono">{asNum(p?.speed_mbps).toFixed(1)} MiB/s</b></span>}
          {isMoveStage && (
            <>
              <span>快速移动 <b className="mono">{asNum(p?.fast_moves)}</b></span>
              <span>复制回退 <b className="mono">{asNum(p?.copy_moves)}</b></span>
              <span>预计剩余 <b className="mono">{formatDuration(p?.eta_seconds)}</b></span>
            </>
          )}
        </div>

        {isMoveStage && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, fontSize: 12, flexWrap: 'wrap' }}>
              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: '72%' }}>
                第 <b className="mono">{asNum(p?.current_index, 1)}</b> / <b className="mono">{asNum(p?.planned_files)}</b> 个：
                <span className="mono" style={{ marginLeft: 4 }}>
                  {privacyMode ? MASK_PATH : p?.current_name || '准备中…'}
                </span>
              </span>
              <span className="muted mono">
                成功 {asNum(p?.succeeded_files)} · 失败 {asNum(p?.failed_files)}
                {asNum(p?.skipped_files) > 0 ? ` · 跳过 ${asNum(p?.skipped_files)}` : ''}
              </span>
            </div>
            <div className="progress">
              <div className="progress__bar" style={{ width: `${curTotal > 0 ? curPct : 8}%` }} />
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, color: 'var(--text-muted)' }}>
              <span className="mono">
                {curTotal > 0 ? `${formatDecimalBytes(curBytes)} / ${formatDecimalBytes(curTotal)}（${curPct.toFixed(1)}%）` : '等待单文件传输字节更新…'}
              </span>
              <span className="mono">
                {speedMbps ? `近 15s 均速 ${speedMbps} MB/s` : p?.move_mode ? `模式：${p.move_mode}` : ''}
              </span>
            </div>
          </div>
        )}
      </section>
    )
  }

  const renderWorkbenchTab = () => {
    const wbTask = activeTask?.status === 'running' ? activeTask : workbench?.active_task
    const nextStep = workbench?.next_step
    const batch = workbench?.latest_batch
    const batchPreview = batch?.preview
    const batchPreviewData = asRecord(batchPreview?.result)
    const lastExec = batch?.last_execute
    const lastExecData = asRecord(lastExec?.result)
    const daily = workbench?.daily
    const sync = daily?.sync
    const idx = workbench?.index
    const recentLogs = status?.recent_logs || []

    const canMarkExternal =
      nextStep?.external_step === 'peach_scrape' || nextStep?.external_step === 'peach_refresh'

    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 16 }}>
          {/* 卡片 1：当前任务 */}
          <section className="card" style={{ padding: 18, display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
              <span className="hud-kicker">
                <Icon name="clock" size={14} />
                当前任务
              </span>
              <span className={wbTask?.status === 'running' ? 'badge badge--downloading' : 'badge badge--queued'}>
                {wbTask?.status === 'running' && <span className="dot" />}
                {wbTask?.status === 'running' ? '运行中' : '空闲'}
              </span>
            </div>

            {wbTask?.status === 'running' ? (
              <>
                <div style={{ fontSize: 15, fontWeight: 600 }}>
                  {KIND_LABELS[wbTask.kind || ''] || '后台任务'} · {wbTask.progress?.stage || '处理中'}
                </div>
                <div className="muted" style={{ fontSize: 13 }}>
                  目录 <span className="mono">{asNum(wbTask.progress?.directories)}</span> · 文件{' '}
                  <span className="mono">{asNum(wbTask.progress?.files)}</span> · 索引命中{' '}
                  <span className="mono">{asNum(wbTask.progress?.cache_hits)}</span> · 实读{' '}
                  <span className="mono">{formatMiB(wbTask.progress?.bytes_read)}</span>
                </div>
                <div style={{ display: 'flex', gap: 8, marginTop: 'auto' }}>
                  <button type="button" className="btn btn--primary btn--sm" onClick={() => setTab(kindToTab(wbTask.kind))}>
                    查看进度
                  </button>
                  <button type="button" className="btn btn--danger btn--sm" onClick={() => void handleCancelTask()} disabled={cancelRequested}>
                    {wbTask.execute ? '当前文件后停止' : '取消扫描'}
                  </button>
                </div>
              </>
            ) : (
              <>
                <div style={{ fontSize: 14, color: 'var(--text-muted)' }}>当前无运行中的后台任务，可按右侧建议推进下一环节。</div>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 8, marginTop: 'auto' }}>
                  <div style={{ background: 'var(--surface-2)', borderRadius: 8, padding: '8px 10px' }}>
                    <div className="faint" style={{ fontSize: 11 }}>已索引文件</div>
                    <div className="mono" style={{ fontSize: 18, fontWeight: 700 }}>{asNum(idx?.indexed_files).toLocaleString()}</div>
                  </div>
                  <div style={{ background: 'var(--surface-2)', borderRadius: 8, padding: '8px 10px' }}>
                    <div className="faint" style={{ fontSize: 11 }}>已哈希</div>
                    <div className="mono" style={{ fontSize: 18, fontWeight: 700 }}>{asNum(idx?.hashed_files).toLocaleString()}</div>
                  </div>
                  <div style={{ background: 'var(--surface-2)', borderRadius: 8, padding: '8px 10px' }}>
                    <div className="faint" style={{ fontSize: 11 }}>缓存 NFO</div>
                    <div className="mono" style={{ fontSize: 18, fontWeight: 700 }}>{asNum(idx?.cached_nfos).toLocaleString()}</div>
                  </div>
                </div>
              </>
            )}
          </section>

          {/* 卡片 2：下一步建议 */}
          <section className="card" style={{ padding: 18, display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
              <span className="hud-kicker">
                <Icon name="play" size={14} />
                下一步建议
              </span>
              {nextStep?.external_step && <span className="badge badge--planned">外部操作</span>}
            </div>
            {nextStep ? (
              <>
                <div style={{ fontSize: 15, fontWeight: 600 }}>{nextStep.title}</div>
                <div className="muted" style={{ fontSize: 13 }}>{nextStep.detail}</div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 'auto' }}>
                  <button
                    type="button"
                    className="btn btn--primary btn--sm"
                    onClick={() => {
                      const nextTab = mapTargetPage(nextStep.target_page)
                      setTab(nextTab)
                      if (nextStep.target_page === 'rules') {
                        window.setTimeout(() => rulesSectionRef.current?.scrollIntoView({ behavior: 'smooth' }), 80)
                      }
                    }}
                  >
                    <Icon name="arrow-right" size={14} />
                    {nextStep.action_label || '前往处理'}
                  </button>
                  {canMarkExternal && (
                    <button
                      type="button"
                      className="btn btn--sm"
                      disabled={markingStep}
                      onClick={() => {
                        const step = nextStep.external_step
                        if (step === 'peach_scrape' || step === 'peach_refresh') {
                          void handleMarkStep(step)
                        }
                      }}
                    >
                      <Icon name="check-circle" size={14} />
                      我已完成此步骤
                    </button>
                  )}
                </div>
              </>
            ) : (
              <div className="muted" style={{ fontSize: 13 }}>正在读取工作台建议…</div>
            )}
          </section>

          {/* 卡片 3：最近整理批次 */}
          <section className="card" style={{ padding: 18, display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
              <span className="hud-kicker">
                <Icon name="folder" size={14} />
                最近整理批次
              </span>
              {batchPreview && (
                <span className={batchPreview.stale ? 'badge badge--conflict' : 'badge badge--success'}>
                  {batchPreview.stale ? '已过期' : '有效'}
                </span>
              )}
            </div>
            {batchPreview ? (
              <div style={{ fontSize: 13, display: 'flex', flexDirection: 'column', gap: 4 }}>
                <div style={{ fontWeight: 600 }}>
                  {batchPreviewData.options?.review_codes
                    ? `分类复核建议调整 ${asNum(batchPreviewData.candidate_videos)} 部（冲突 ${asNum(batchPreviewData.review_count)}）`
                    : `待移动 ${asNum(batchPreviewData.planned)} 个 · 跳过重复 ${Math.max(0, asNum(batchPreviewData.total) - asNum(batchPreviewData.planned))} 个`}
                </div>
                <div className="muted" style={{ fontSize: 12 }}>
                  预览时间 {formatTimestamp(batchPreview.created_at)}
                </div>
              </div>
            ) : (
              <div className="muted" style={{ fontSize: 13 }}>尚未生成整理批次预览。</div>
            )}
            <div style={{ fontSize: 12, color: 'var(--text-muted)', display: 'flex', flexDirection: 'column', gap: 3 }}>
              <span>
                最近执行：
                {lastExec
                  ? ` ${lastExec.status === 'completed' ? '已完成' : lastExec.status}（移动 ${asNum(lastExecData.moved)}，失败 ${asNum(lastExecData.failed)}）`
                  : ' 暂无'}
              </span>
              <span>
                回滚批次数：<b className="mono">{asNum(batch?.undo_count)}</b>
                {batch?.latest_undo ? ` · 最新 ${batch.latest_undo}` : ''}
              </span>
            </div>
            <div style={{ display: 'flex', gap: 8, marginTop: 'auto' }}>
              <button type="button" className="btn btn--sm" onClick={() => setTab('organize')}>查看整理计划</button>
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => setTab('undo')}>回滚记录</button>
            </div>
          </section>

          {/* 卡片 4：日常维护与回收站 */}
          <section className="card" style={{ padding: 18, display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
              <span className="hud-kicker">
                <Icon name="disk" size={14} />
                日常维护与回收站
              </span>
              <span
                className={
                  !daily?.configured
                    ? 'badge badge--skipped'
                    : sync?.error
                      ? 'badge badge--failed'
                      : 'badge badge--success'
                }
              >
                {!daily?.configured ? '未挂载' : sync?.error ? '同步异常' : '已连接'}
              </span>
            </div>
            <div style={{ fontSize: 13, display: 'flex', flexDirection: 'column', gap: 4 }}>
              <div style={{ fontWeight: 600 }}>
                回收站 <span className="mono">{asNum(daily?.trash_count)}</span> 个文件
                <span className="muted" style={{ fontWeight: 400, marginLeft: 8, fontSize: 12 }}>
                  {daily?.earliest_expiry ? `最早过期 ${formatTimestamp(daily.earliest_expiry)}` : '当前为空'}
                </span>
              </div>
              <div className="muted" style={{ fontSize: 12 }}>
                点踩同步周期：{asNum(daily?.interval) > 0 ? `每 ${asNum(daily?.interval)} 秒` : '已关闭'}
              </div>
              <div className="muted" style={{ fontSize: 12 }}>
                等待撤销期 <b className="mono">{asNum(sync?.pending)}</b> · 待处理 <b className="mono">{asNum(sync?.ready)}</b> · 跳过{' '}
                <b className="mono">{asNum(sync?.skipped)}</b>
                {sync?.checked_at ? ` · 上次 ${formatTimeOnly(sync.checked_at)}` : ''}
              </div>
            </div>
            <div style={{ display: 'flex', gap: 8, marginTop: 'auto' }}>
              <button type="button" className="btn btn--sm" onClick={() => setTab('cleanup')}>清理与回收站</button>
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => setTab('maintenance')}>馆藏维护</button>
            </div>
          </section>
        </div>

        {/* 同卷硬链接能力探测 */}
        <section className="card" style={{ padding: 18 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap', marginBottom: probe ? 14 : 0 }}>
            <div>
              <div className="hud-kicker">
                <Icon name="shield" size={14} />
                同卷硬链接与快速移动探测
              </div>
              <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                检测外部源目录与 Peach 目标库是否位于同一挂载卷，确认归档与回滚能否走瞬时移动 / 硬链接通道。
              </div>
            </div>
            <button type="button" className="btn btn--sm btn--primary" disabled={probing} onClick={() => void handleProbeStorage()}>
              <Icon name="scan" size={14} />
              {probing ? '探测中…' : '探测存储能力'}
            </button>
          </div>
          {probe && (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 }}>
              <div style={{ background: 'var(--surface-2)', borderRadius: 8, padding: 12 }}>
                <div className="faint" style={{ fontSize: 12, marginBottom: 6 }}>同卷判定（same_device）</div>
                <span className={probe.same_device ? 'badge badge--success' : 'badge badge--conflict'}>
                  {probe.same_device ? '同一文件系统（支持硬链接）' : '跨卷（回退为复制）'}
                </span>
                <div className="muted mono" style={{ fontSize: 11, marginTop: 8, wordBreak: 'break-all' }}>
                  源：{privacyMode ? MASK_PATH : probe.sources_dir || '—'}
                  {probe.sources_dev && !privacyMode ? ` (${probe.sources_dev})` : ''}
                </div>
                <div className="muted mono" style={{ fontSize: 11, marginTop: 3, wordBreak: 'break-all' }}>
                  目标：{privacyMode ? MASK_PATH : probe.target_dir || '—'}
                  {probe.target_dev && !privacyMode ? ` (${probe.target_dev})` : ''}
                </div>
              </div>
              <div style={{ background: 'var(--surface-2)', borderRadius: 8, padding: 12 }}>
                <div className="faint" style={{ fontSize: 12, marginBottom: 6 }}>归档快速移动（archive_fast）</div>
                <span className={probe.archive_fast ? 'badge badge--success' : 'badge badge--failed'}>
                  {probe.archive_fast ? '可用（瞬时移动）' : '不可用（需复制回退）'}
                </span>
                {probe.archive_error && (
                  <div style={{ fontSize: 12, color: 'var(--danger)', marginTop: 6, wordBreak: 'break-word' }}>
                    {privacyMode ? '错误详情已脱敏' : probe.archive_error}
                  </div>
                )}
              </div>
              <div style={{ background: 'var(--surface-2)', borderRadius: 8, padding: 12 }}>
                <div className="faint" style={{ fontSize: 12, marginBottom: 6 }}>回滚快速移动（undo_fast）</div>
                <span className={probe.undo_fast ? 'badge badge--success' : 'badge badge--failed'}>
                  {probe.undo_fast ? '可用（瞬时回滚）' : '不可用（需复制回退）'}
                </span>
                {probe.undo_error && (
                  <div style={{ fontSize: 12, color: 'var(--danger)', marginTop: 6, wordBreak: 'break-word' }}>
                    {privacyMode ? '错误详情已脱敏' : probe.undo_error}
                  </div>
                )}
              </div>
            </div>
          )}
        </section>

        {/* 最近调度日志 */}
        <section className="card" style={{ padding: 18 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 12 }}>
            <span className="hud-kicker">
              <Icon name="terminal" size={14} />
              最近调度日志
            </span>
            <span className="faint mono" style={{ fontSize: 12 }}>{recentLogs.length} 条</span>
          </div>
          {privacyMode ? (
            <div className="empty" style={{ padding: '24px 16px' }}>隐私模式已开启，已隐藏调度日志明文</div>
          ) : recentLogs.length === 0 ? (
            <div className="empty" style={{ padding: '24px 16px' }}>暂无调度日志</div>
          ) : (
            <div
              className="mono"
              style={{
                background: 'var(--surface-2)',
                border: '1px solid var(--line-soft)',
                borderRadius: 8,
                padding: '10px 12px',
                maxHeight: 240,
                overflowY: 'auto',
                fontSize: 12,
                lineHeight: 1.65,
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-word',
              }}
            >
              {recentLogs.map((line, i) => (
                <div key={`${i}-${line.slice(0, 24)}`} style={{ borderBottom: i === recentLogs.length - 1 ? 'none' : '1px solid var(--line-soft)', padding: '2px 0' }}>
                  {line}
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    )
  }

  const renderOrganizeTab = () => {
    const sourceItems = status?.source_items || []
    const allSourcesSelected = sourceItems.length > 0 && selectedSources.size === sourceItems.length
    const orgData = orgResult?.data
    const orgErrors = asStrArray(orgData?.errors)
    const fallbackErrs = Object.entries(asRecord(orgData?.fallback_errors))

    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        {/* 模式切换与选项 */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 16 }}>
          <section className="card" style={{ padding: 18, display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
              <span className="hud-kicker">
                <Icon name="folder" size={14} />
                整理范围与模式
              </span>
              {status && (
                <span className="faint" style={{ fontSize: 12 }}>
                  定时整理：{status.auto_organize_minutes ? `每 ${status.auto_organize_minutes} 分钟` : '已关闭'}
                </span>
              )}
            </div>

            <div className="subnav" style={{ marginBottom: 0, display: 'flex', width: '100%' }}>
              <button
                type="button"
                className={reviewCodes ? 'subnav__btn is-active' : 'subnav__btn'}
                style={{ flex: 1, justifyContent: 'center' }}
                disabled={busy}
                onClick={() => {
                  if (!reviewCodes) {
                    setReviewCodes(true)
                    setSelectedVideos(new Set())
                    markSinglePreviewStale('organize')
                  }
                }}
              >
                <Icon name="scan" size={14} />
                复核已归档分类
              </button>
              <button
                type="button"
                className={!reviewCodes ? 'subnav__btn is-active' : 'subnav__btn'}
                style={{ flex: 1, justifyContent: 'center' }}
                disabled={busy}
                onClick={() => {
                  if (reviewCodes) {
                    setReviewCodes(false)
                    setSelectedVideos(new Set())
                    markSinglePreviewStale('organize')
                  }
                }}
              >
                <Icon name="download" size={14} />
                整理外部来源目录
              </button>
            </div>

            {reviewCodes ? (
              <div style={{ background: 'var(--surface-2)', border: '1px solid var(--line-soft)', borderRadius: 8, padding: 14, fontSize: 13, color: 'var(--text-muted)', lineHeight: 1.6 }}>
                复核模式会扫描 <b className="mono">PeachVault</b> 下的 <b className="mono">01~04</b> 分类目录，找出建议重新分流的影片。预览完成后可按分类筛选并逐部勾选，再点「调整已选」。
                {privacyMode && (
                  <div style={{ color: 'var(--warning)', marginTop: 8 }}>
                    提示：当前为隐私模式，需关闭隐私模式后才可勾选影片并执行调整。
                  </div>
                )}
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', fontSize: 12 }}>
                  <label className="check-line">
                    <input
                      ref={selectAllSourcesRef}
                      type="checkbox"
                      className="rowcheck"
                      checked={allSourcesSelected}
                      disabled={busy || sourceItems.length === 0}
                      onChange={(e) => {
                        setSelectedSources(e.target.checked ? new Set(sourceItems.map((item) => item.name)) : new Set())
                        markSinglePreviewStale('organize')
                      }}
                    />
                    全选外部来源目录
                  </label>
                  <span className="muted mono">
                    已选 {selectedSources.size} / {sourceItems.length}
                  </span>
                </div>
                {sourceItems.length === 0 ? (
                  <div className="empty" style={{ padding: '20px 12px' }}>未发现可整理的外部来源目录</div>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 240, overflowY: 'auto' }}>
                    {sourceItems.map((item, idx) => (
                      <label
                        key={item.name}
                        className="check-line"
                        style={{
                          padding: '8px 10px',
                          borderRadius: 8,
                          background: selectedSources.has(item.name) ? 'var(--primary-soft)' : 'var(--surface-2)',
                          border: `1px solid ${selectedSources.has(item.name) ? 'var(--primary)' : 'var(--line-soft)'}`,
                          justifyContent: 'space-between',
                        }}
                      >
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
                          <Icon name="folder" size={14} style={{ color: 'var(--primary-on)', flexShrink: 0 }} />
                          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                            {privacyMode ? `来源目录 ${idx + 1}` : item.name}
                          </span>
                        </span>
                        <input
                          type="checkbox"
                          className="rowcheck"
                          checked={selectedSources.has(item.name)}
                          disabled={busy}
                          onChange={(e) => {
                            const checked = e.target.checked
                            setSelectedSources((prev) => {
                              const next = new Set(prev)
                              if (checked) next.add(item.name)
                              else next.delete(item.name)
                              return next
                            })
                            markSinglePreviewStale('organize')
                          }}
                        />
                      </label>
                    ))}
                  </div>
                )}
              </div>
            )}
          </section>

          <section className="card" style={{ padding: 18, display: 'flex', flexDirection: 'column', gap: 12 }}>
            <span className="hud-kicker">
              <Icon name="sliders" size={14} />
              整理选项
            </span>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <label className="check-line" style={{ alignItems: 'flex-start' }}>
                <input
                  type="checkbox"
                  className="rowcheck"
                  style={{ marginTop: 2 }}
                  checked={cleanNames}
                  disabled={busy || reviewCodes}
                  onChange={(e) => {
                    setCleanNames(e.target.checked)
                    markSinglePreviewStale('organize')
                  }}
                />
                <span>
                  清理文件名
                  <div className="faint" style={{ fontSize: 12 }}>移除常见网址、广告前缀和多余空格</div>
                </span>
              </label>
              <label className="check-line" style={{ alignItems: 'flex-start' }}>
                <input
                  type="checkbox"
                  className="rowcheck"
                  style={{ marginTop: 2 }}
                  checked={skipExactDups}
                  disabled={busy || reviewCodes}
                  onChange={(e) => {
                    setSkipExactDups(e.target.checked)
                    markSinglePreviewStale('organize')
                  }}
                />
                <span>
                  跳过重复文件
                  <div className="faint" style={{ fontSize: 12 }}>用 SHA-256 比对本批次中大小相同的文件</div>
                </span>
              </label>
              <label className="check-line" style={{ alignItems: 'flex-start' }}>
                <input
                  type="checkbox"
                  className="rowcheck"
                  style={{ marginTop: 2 }}
                  checked={cleanupEmptySubdirs}
                  disabled={busy || reviewCodes}
                  onChange={(e) => {
                    setCleanupEmptySubdirs(e.target.checked)
                    markSinglePreviewStale('organize')
                  }}
                />
                <span>
                  清理空目录
                  <div className="faint" style={{ fontSize: 12 }}>保留顶层来源目录与 Peach 挂载点</div>
                </span>
              </label>
              <label className="check-line" style={{ alignItems: 'flex-start' }}>
                <input
                  type="checkbox"
                  className="rowcheck"
                  style={{ marginTop: 2 }}
                  checked={orgForceRecheck}
                  disabled={busy}
                  onChange={(e) => {
                    setOrgForceRecheck(e.target.checked)
                    markSinglePreviewStale('organize')
                  }}
                />
                <span>
                  强制全量校验（force_recheck）
                  <div className="faint" style={{ fontSize: 12 }}>跳过共享索引缓存，重新读取文件内容计算摘要</div>
                </span>
              </label>
            </div>
            <div style={{ display: 'flex', gap: 10, marginTop: 'auto', flexWrap: 'wrap' }}>
              <button
                type="button"
                className={orgCanExecute ? 'btn' : 'btn btn--primary'}
                disabled={busy || (!reviewCodes && selectedSources.size === 0)}
                onClick={() => void handleRunOrganize(false)}
              >
                <Icon name="scan" size={15} />
                {reviewCodes ? '预览复核' : '预览整理'}
              </button>
              <button
                type="button"
                className={orgCanExecute ? 'btn btn--primary' : 'btn'}
                disabled={!orgCanExecute}
                onClick={() => void handleRunOrganize(true)}
              >
                <Icon name="play" size={15} />
                {reviewCodes ? `调整已选（${selectedVideos.size}）` : '执行整理'}
              </button>
            </div>
          </section>
        </div>

        {/* 分类统计卡片 */}
        {orgResult && !orgResult.execute && (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 12 }}>
            {ORGANIZE_CATEGORIES.map((cat) => {
              const cnt = asNum(orgVideoCounts[cat.key])
              const active = orgCategory === cat.key
              return (
                <button
                  key={cat.key}
                  type="button"
                  className="card"
                  onClick={() => void loadPreviewPage('organize', 0, active ? '' : cat.key)}
                  style={{
                    padding: '14px 16px',
                    textAlign: 'left',
                    cursor: 'pointer',
                    borderColor: active ? 'var(--primary)' : 'var(--line)',
                    background: active ? 'var(--primary-soft)' : 'var(--surface)',
                  }}
                >
                  <div className="faint mono" style={{ fontSize: 11 }}>{cat.key}</div>
                  <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', marginTop: 6 }}>
                    <span style={{ fontSize: 14, fontWeight: 600 }}>{cat.label}</span>
                    <span className="mono" style={{ fontSize: 22, fontWeight: 700, color: 'var(--primary-on)' }}>{cnt}</span>
                  </div>
                  <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>{cat.desc}</div>
                </button>
              )
            })}
          </div>
        )}

        {/* 结果区域 */}
        <section className="tablecard">
          <div style={{ padding: '14px 16px', borderBottom: '1px solid var(--line-soft)', display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
              <span className="hud-kicker">
                <Icon name="list" size={14} />
                {orgResult?.execute ? '整理执行结果' : '整理预览明细'}
              </span>
              {orgResult ? (
                <span
                  className={
                    orgResult.stale
                      ? 'badge badge--conflict'
                      : asNum(orgData?.failed) > 0
                        ? 'badge badge--failed'
                        : 'badge badge--success'
                  }
                >
                  {orgResult.stale ? '预览已过期，请重新预览' : orgResult.execute ? '执行完成' : '预览就绪'}
                </span>
              ) : (
                <span className="badge badge--queued">尚未生成预览</span>
              )}
            </div>

            {orgResult && orgData && (
              <>
                <div style={{ fontSize: 14, fontWeight: 600 }}>
                  {orgResult.execute
                    ? `已移动 ${asNum(orgData.moved)} 个文件，清理 ${asNum(orgData.removed_empty_dirs)} 个空目录，失败 ${asNum(orgData.failed)} 个${orgData.stopped_early ? `（未处理 ${asNum(orgData.unprocessed)} 个）` : ''}`
                    : isOrgReviewResult
                      ? `复核 ${asNum(orgData.checked_videos)} 部影片，建议调整 ${orgCandidateVideos} 部，涉及 ${orgResult.count} 个文件，冲突 ${asNum(orgData.review_count)} 部`
                      : orgResult.count === 0
                        ? `共扫描 ${asNum(orgData.total)} 个文件，没有待移动的新文件`
                        : `共扫描 ${asNum(orgData.total)} 个文件，待移动 ${orgResult.count} 个，跳过 ${Math.max(0, asNum(orgData.total) - orgResult.count)} 个重复文件`}
                </div>
                <div className="muted" style={{ fontSize: 12, display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                  {orgResult.createdAt > 0 && <span>预览时间 {formatTimestamp(orgResult.createdAt)}</span>}
                  {asNum(orgData.cache_hits) > 0 && <span>索引命中 {asNum(orgData.cache_hits)} 次</span>}
                  {orgData.bytes_read != null && <span>本次实读 {formatMiB(asNum(orgData.bytes_read))}</span>}
                  {orgResult.execute && (orgData.fast_moves != null || orgData.copy_moves != null) && (
                    <span>
                      快速移动 {asNum(orgData.fast_moves)} · 复制回退 {asNum(orgData.copy_moves)}
                      {fallbackErrs.length > 0 ? `（${fallbackErrs.map(([k, v]) => `${k}×${v}`).join(', ')}）` : ''}
                    </span>
                  )}
                  {orgResult.execute && (orgData.archived_bytes != null || orgData.copied_bytes != null) && (
                    <span>已归档 {formatDecimalBytes(asNum(orgData.archived_bytes))} · 实际复制 {formatDecimalBytes(asNum(orgData.copied_bytes))}</span>
                  )}
                  {orgData.csv_report && !privacyMode && <span className="mono">报告：{asStr(orgData.csv_report)}</span>}
                  {orgCategory && (
                    <button type="button" className="btn btn--ghost btn--sm" style={{ height: 22, padding: '0 8px' }} onClick={() => void loadPreviewPage('organize', 0, '')}>
                      清除筛选（显示全部）
                    </button>
                  )}
                </div>
              </>
            )}

            {/* 复核模式批量勾选工具条 */}
            {orgResult && !orgResult.execute && !orgResult.stale && isOrgReviewResult && orgCandidateVideos > 0 && !privacyMode && (
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                  flexWrap: 'wrap',
                  padding: '10px 12px',
                  borderRadius: 8,
                  background: 'var(--primary-soft)',
                  border: '1px solid var(--primary)',
                  marginTop: 4,
                }}
              >
                <button
                  type="button"
                  className="btn btn--sm"
                  disabled={busy || orgPageVideos.length === 0}
                  onClick={() => {
                    setSelectedVideos((prev) => {
                      const next = new Set(prev)
                      for (const v of orgPageVideos) next.add(v)
                      return next
                    })
                  }}
                >
                  全选本页
                </button>
                <button
                  type="button"
                  className="btn btn--sm"
                  disabled={busy || selectingAllVideos}
                  onClick={() => void handleSelectAllOrganizeVideos()}
                >
                  {selectingAllVideos ? '加载中…' : orgCategory ? '全选当前分类' : '全选全部'}
                </button>
                <button
                  type="button"
                  className="btn btn--sm"
                  disabled={busy || selectedVideos.size === 0}
                  onClick={() => setSelectedVideos(new Set())}
                >
                  取消全选
                </button>
                <span className="muted mono" style={{ fontSize: 12, marginLeft: 4 }}>
                  已选 {selectedVideos.size} / {orgCandidateVideos} 部
                </span>
                <div style={{ flex: 1 }} />
                <button
                  type="button"
                  className="btn btn--primary btn--sm"
                  disabled={!orgCanExecute}
                  onClick={() => void handleRunOrganize(true)}
                >
                  <Icon name="play" size={14} />
                  调整已选（{selectedVideos.size}）
                </button>
              </div>
            )}
          </div>

          {!orgResult ? (
            <div className="empty">尚未生成预览，请选择模式与来源后点击「{reviewCodes ? '预览复核' : '预览整理'}」。</div>
          ) : orgItems.length === 0 ? (
            <div className="empty">{orgCategory ? '该分类下暂无待处理文件' : '当前无明细项可展示'}</div>
          ) : (
            <table className="tbl">
              <thead>
                <tr>
                  {isOrgReviewResult && !orgResult.execute && <th style={{ width: 42 }}>选</th>}
                  <th style={{ width: 100 }}>状态</th>
                  <th>来源文件</th>
                  <th>计划去向与分类依据</th>
                </tr>
              </thead>
              <tbody>
                {orgItems.map((item, idx) => {
                  const src = asStr(item.src)
                  const dst = asStr(item.dst)
                  const st = asStr(item.status)
                  const reason = asStr(item.reason)
                  const videoGroup = asStr(item.video_group)
                  const selectable =
                    !privacyMode &&
                    !orgResult.execute &&
                    !orgResult.stale &&
                    isOrgReviewResult &&
                    st === 'PLANNED' &&
                    Boolean(videoGroup) &&
                    videoGroup === src

                  return (
                    <tr key={`${src || idx}-${idx}`}>
                      {isOrgReviewResult && !orgResult.execute && (
                        <td>
                          {selectable ? (
                            <input
                              type="checkbox"
                              className="rowcheck"
                              checked={selectedVideos.has(src)}
                              disabled={busy}
                              onChange={(e) => {
                                const checked = e.target.checked
                                setSelectedVideos((prev) => {
                                  const next = new Set(prev)
                                  if (checked) next.add(src)
                                  else next.delete(src)
                                  return next
                                })
                              }}
                            />
                          ) : (
                            <span className="faint">—</span>
                          )}
                        </td>
                      )}
                      <td>
                        <span
                          className={
                            st === 'PLANNED'
                              ? 'badge badge--planned'
                              : st === 'REVIEW'
                                ? 'badge badge--conflict'
                                : st === 'FAILED' || st === 'ERROR'
                                  ? 'badge badge--failed'
                                  : 'badge badge--skipped'
                          }
                        >
                          {st === 'PLANNED' ? '待移动' : st === 'REVIEW' ? '需核对' : st || '跳过'}
                        </span>
                      </td>
                      <td className="mono" style={{ fontSize: 12, wordBreak: 'break-all', maxWidth: 360 }}>
                        {privacyMode ? MASK_PATH : src}
                      </td>
                      <td style={{ fontSize: 12, wordBreak: 'break-all' }}>
                        <div className="mono">
                          {st === 'PLANNED' ? (privacyMode ? MASK_PATH : dst) : st === 'REVIEW' ? '原位保留' : '跳过'}
                        </div>
                        {reason && (
                          <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
                            {privacyMode ? '分类依据已脱敏' : reason}
                          </div>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}

          {orgResult && !orgResult.execute && renderPager('organize', orgPaged?.total ?? asNum(orgData?.total), ORGANIZE_PAGE_SIZE)}

          {orgErrors.length > 0 && (
            <div style={{ padding: '12px 16px', borderTop: '1px solid var(--line-soft)', background: 'var(--danger-soft)', color: 'var(--danger)', fontSize: 12 }}>
              {privacyMode
                ? `发生 ${orgErrors.length} 条错误（已开启隐私模式，关闭后可查看详情）`
                : orgErrors.map((msg, i) => <div key={i}>{msg}</div>)}
            </div>
          )}
        </section>
      </div>
    )
  }

  const renderCleanupTab = () => {
    const data = cleanupResult?.data
    const space = asRecord(data?.space)
    const sync = trash?.sync
    const retentionSec = trash?.retention || 7 * 86400
    const graceSec = trash?.grace || 0
    const cleanupErrors = asStrArray(data?.errors)

    let syncSummary = '自动同步已关闭，可手动预览'
    if (trash && !trash.configured) syncSummary = '未连接 Peach，请检查数据库与配置文件挂载'
    else if (sync?.error) syncSummary = '同步异常，请检查 Peach 挂载与读取权限'
    else if (trash && trash.interval > 0) {
      syncSummary = `每 ${trash.interval} 秒检查新增点踩，保留 ${Math.round(graceSec / 60)} 分钟撤销期`
      if (sync?.checked_at) {
        syncSummary += ` · 上次 ${formatTimeOnly(sync.checked_at)} · 等待 ${sync.pending} · 待处理 ${sync.ready || 0} · 跳过 ${sync.skipped}`
      }
    }

    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        {/* 清理模式选择 */}
        <section className="card" style={{ padding: 18, display: 'flex', flexDirection: 'column', gap: 14 }}>
          <span className="hud-kicker">
            <Icon name="trash" size={14} />
            媒体清理范围
          </span>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 12 }}>
            <label
              style={{
                display: 'flex',
                alignItems: 'flex-start',
                gap: 10,
                padding: 14,
                borderRadius: 10,
                border: `1px solid ${cleanupMode === 'duplicate' ? 'var(--primary)' : 'var(--line)'}`,
                background: cleanupMode === 'duplicate' ? 'var(--primary-soft)' : 'var(--surface-2)',
                cursor: 'pointer',
              }}
            >
              <input
                type="radio"
                name="peach-cleanup-mode"
                checked={cleanupMode === 'duplicate'}
                disabled={busy}
                onChange={() => setCleanupMode('duplicate')}
                style={{ marginTop: 3, accentColor: 'var(--primary)' }}
              />
              <div>
                <div style={{ fontWeight: 600, fontSize: 14, display: 'flex', alignItems: 'center', gap: 6 }}>
                  <Icon name="copy" size={14} />
                  重复视频和图片
                </div>
                <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                  扫描媒体库和全部可整理来源，按完整 SHA-256 比对，优先保留媒体库中的一份，自动考虑硬链接真实空间。
                </div>
              </div>
            </label>

            <label
              style={{
                display: 'flex',
                alignItems: 'flex-start',
                gap: 10,
                padding: 14,
                borderRadius: 10,
                border: `1px solid ${cleanupMode === 'dislike' ? 'var(--primary)' : 'var(--line)'}`,
                background: cleanupMode === 'dislike' ? 'var(--primary-soft)' : 'var(--surface-2)',
                cursor: 'pointer',
              }}
            >
              <input
                type="radio"
                name="peach-cleanup-mode"
                checked={cleanupMode === 'dislike'}
                disabled={busy}
                onChange={() => setCleanupMode('dislike')}
                style={{ marginTop: 3, accentColor: 'var(--primary)' }}
              />
              <div>
                <div style={{ fontWeight: 600, fontSize: 14, display: 'flex', alignItems: 'center', gap: 6 }}>
                  <Icon name="heart" size={14} />
                  Peach 不合口味
                </div>
                <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>{syncSummary}</div>
              </div>
            </label>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
            <label className="check-line">
              <input
                type="checkbox"
                className="rowcheck"
                checked={cleanupForceRecheck}
                disabled={busy}
                onChange={(e) => {
                  setCleanupForceRecheck(e.target.checked)
                  markSinglePreviewStale(cleanupSlot)
                }}
              />
              强制全量校验（跳过索引缓存重新读取）
            </label>

            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
              <button
                type="button"
                className={cleanupCanExecute ? 'btn' : 'btn btn--primary'}
                disabled={busy}
                onClick={() => void handleRunCleanup(false)}
              >
                <Icon name="scan" size={15} />
                预览清理
              </button>
              <button
                type="button"
                className={cleanupCanExecute ? 'btn btn--danger' : 'btn'}
                disabled={!cleanupCanExecute}
                onClick={() => void handleRunCleanup(true)}
              >
                <Icon name="trash" size={15} />
                移入回收站
              </button>
            </div>
          </div>
        </section>

        {/* 重复文件空间 KPI */}
        {cleanupMode === 'duplicate' && cleanupResult && !cleanupResult.execute && data && (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 12 }}>
            <div className="card" style={{ padding: '14px 16px' }}>
              <div className="faint" style={{ fontSize: 12 }}>逻辑大小</div>
              <div className="mono" style={{ fontSize: 22, fontWeight: 700, marginTop: 4 }}>{formatMiB(asNum(data.bytes))}</div>
            </div>
            <div className="card" style={{ padding: '14px 16px' }}>
              <div className="faint" style={{ fontSize: 12 }}>硬链接真实可释放空间</div>
              <div className="mono" style={{ fontSize: 22, fontWeight: 700, marginTop: 4, color: 'var(--primary-on)' }}>
                {formatMiB(asNum(space.reclaimable_bytes))}
              </div>
            </div>
            <div className="card" style={{ padding: '14px 16px' }}>
              <div className="faint" style={{ fontSize: 12 }}>共享硬链接数</div>
              <div className="mono" style={{ fontSize: 22, fontWeight: 700, marginTop: 4 }}>{asNum(space.shared_links)}</div>
            </div>
            <div className="card" style={{ padding: '14px 16px' }}>
              <div className="faint" style={{ fontSize: 12 }}>重复分组总数</div>
              <div className="mono" style={{ fontSize: 22, fontWeight: 700, marginTop: 4 }}>
                {asNum(space.group_count ?? data.total_groups)}
                {asNum(space.skipped_groups) > 0 && (
                  <span className="muted" style={{ fontSize: 12, fontWeight: 400, marginLeft: 6 }}>
                    （跳过 {asNum(space.skipped_groups)} 组）
                  </span>
                )}
              </div>
            </div>
          </div>
        )}

        {/* 重复分组覆盖提示 */}
        {cleanupMode === 'duplicate' && dupSelectionDirty && (
          <div
            className="card"
            style={{
              padding: '12px 16px',
              background: 'var(--warning-soft)',
              borderColor: 'var(--warning-border)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 12,
              flexWrap: 'wrap',
            }}
          >
            <span style={{ color: 'var(--warning)', fontSize: 13 }}>
              已修改保留项或跳过分组，请重新预览以重新计算真实可释放空间并更新执行清单。
            </span>
            <div style={{ display: 'flex', gap: 8 }}>
              <button
                type="button"
                className="btn btn--sm"
                disabled={busy}
                onClick={() => {
                  const savedOpts = asRecord(cleanupResult?.data?.options)
                  const ovRaw = savedOpts.keep_overrides
                  const restoredOv: Record<string, string> = {}
                  if (ovRaw && typeof ovRaw === 'object' && !Array.isArray(ovRaw)) {
                    for (const [gk, gv] of Object.entries(ovRaw as Record<string, unknown>)) {
                      if (typeof gv === 'string') restoredOv[gk] = gv
                    }
                  }
                  const restoredSkip = Array.isArray(savedOpts.skip_groups)
                    ? new Set(asStrArray(savedOpts.skip_groups))
                    : new Set<string>()
                  setDupKeepOverrides(restoredOv)
                  setDupSkipGroups(restoredSkip)
                  setDupSelectionDirty(false)
                  if (!dupBaseStaleRef.current && cleanupResult && cleanupResult.previewId && cleanupResult.count > 0) {
                    setResults((prev) => {
                      const cur = prev['cleanup:duplicate']
                      if (!cur) return prev
                      return {
                        ...prev,
                        'cleanup:duplicate': { ...cur, ready: true, stale: false },
                      }
                    })
                  }
                }}
              >
                撤销本地调整
              </button>
              <button type="button" className="btn btn--primary btn--sm" disabled={busy} onClick={() => void handleRunCleanup(false)}>
                重新预览
              </button>
            </div>
          </div>
        )}

        {/* 清理预览/执行结果 */}
        <section className="tablecard">
          <div style={{ padding: '14px 16px', borderBottom: '1px solid var(--line-soft)', display: 'flex', flexDirection: 'column', gap: 6 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
              <span className="hud-kicker">
                <Icon name="list" size={14} />
                {cleanupResult?.execute ? '清理执行结果' : cleanupMode === 'duplicate' ? '重复文件分组明细' : '不合口味清理明细'}
              </span>
              {cleanupResult && (
                <span className={cleanupResult.stale || dupSelectionDirty ? 'badge badge--conflict' : asNum(data?.failed) > 0 ? 'badge badge--failed' : 'badge badge--success'}>
                  {cleanupResult.stale || dupSelectionDirty ? '待重新预览' : cleanupResult.execute ? '执行完成' : '预览就绪'}
                </span>
              )}
            </div>
            {cleanupResult && data && (
              <div style={{ fontSize: 14, fontWeight: 600 }}>
                {cleanupResult.execute
                  ? `已移入回收站 ${asNum(data.removed)} 个文件，失败 ${asNum(data.failed)} 个${data.stopped_early ? `（未处理 ${asNum(data.unprocessed)} 个）` : ''}`
                  : cleanupResult.count === 0
                    ? cleanupMode === 'duplicate'
                      ? '未发现重复文件'
                      : '暂无符合条件的 Peach 不合口味文件'
                    : `待移除 ${cleanupResult.count} 个文件，逻辑大小 ${formatMiB(asNum(data.bytes))}${cleanupMode === 'dislike' ? ` · 撤销期等待 ${asNum(data.pending)} · 跳过 ${asNum(data.skipped)}` : ''}`}
              </div>
            )}
            {cleanupResult && data && (
              <div className="muted" style={{ fontSize: 12, display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                {cleanupResult.createdAt > 0 && <span>预览时间 {formatTimestamp(cleanupResult.createdAt)}</span>}
                {asNum(data.cache_hits) > 0 && <span>索引命中 {asNum(data.cache_hits)} 次</span>}
                {cleanupMode === 'duplicate' && data.bytes_read != null && <span>本次实读 {formatMiB(asNum(data.bytes_read))}</span>}
              </div>
            )}
          </div>

          {!cleanupResult ? (
            <div className="empty">尚未生成该模式的清理预览，点击「预览清理」开始扫描。</div>
          ) : cleanupResult.execute ? (
            <div className="empty">已将文件移入下方回收站，可随时恢复。</div>
          ) : cleanupMode === 'duplicate' ? (
            dupGroups.length === 0 ? (
              <div className="empty">无重复文件分组</div>
            ) : (
              <div style={{ padding: 14, display: 'flex', flexDirection: 'column', gap: 12 }}>
                {dupGroups.map((group) => {
                  const isSkipped = dupSelectionDirty ? dupSkipGroups.has(group.group_id) : group.skipped || dupSkipGroups.has(group.group_id)
                  const overrideKeeper = dupKeepOverrides[group.group_id]
                  return (
                    <div
                      key={group.group_id}
                      style={{
                        border: '1px solid var(--line)',
                        borderRadius: 10,
                        overflow: 'hidden',
                        opacity: isSkipped ? 0.62 : 1,
                        background: 'var(--surface)',
                      }}
                    >
                      <div
                        style={{
                          padding: '10px 14px',
                          background: 'var(--surface-2)',
                          borderBottom: '1px solid var(--line-soft)',
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: 10,
                          flexWrap: 'wrap',
                        }}
                      >
                        <div style={{ fontSize: 13 }}>
                          <b className="mono">{formatMiB(group.size)}</b> · {group.files.length} 份副本
                          {group.reason && !privacyMode ? <span className="muted"> · {group.reason}</span> : null}
                        </div>
                        <label className="check-line" style={{ fontSize: 12 }}>
                          <input
                            type="checkbox"
                            className="rowcheck"
                            checked={isSkipped}
                            disabled={busy}
                            onChange={(e) => {
                              const checked = e.target.checked
                              setDupSkipGroups((prev) => {
                                const next = new Set(prev)
                                if (!dupSelectionDirty) {
                                  for (const g of dupGroups) {
                                    if (g.skipped) next.add(g.group_id)
                                  }
                                }
                                if (checked) next.add(group.group_id)
                                else next.delete(group.group_id)
                                return next
                              })
                              if (!dupSelectionDirty) {
                                dupBaseStaleRef.current = Boolean(cleanupResult?.stale)
                              }
                              setDupSelectionDirty(true)
                              markSinglePreviewStale('cleanup:duplicate')
                            }}
                          />
                          跳过整组
                        </label>
                      </div>
                      <div style={{ display: 'flex', flexDirection: 'column' }}>
                        {group.files.map((f, fIdx) => {
                          const effectiveKeeper = overrideKeeper ? f.path === overrideKeeper : f.is_keeper
                          return (
                            <div
                              key={`${group.group_id}-${fIdx}`}
                              style={{
                                display: 'flex',
                                alignItems: 'center',
                                justifyContent: 'space-between',
                                gap: 10,
                                padding: '9px 14px',
                                borderBottom: fIdx === group.files.length - 1 ? 'none' : '1px solid var(--line-soft)',
                                flexWrap: 'wrap',
                              }}
                            >
                              <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0, flex: 1, flexWrap: 'wrap' }}>
                                <span className={effectiveKeeper ? 'badge badge--success' : 'badge badge--failed'}>
                                  {effectiveKeeper ? '保留' : '待移除'}
                                </span>
                                <span className="badge badge--queued">
                                  {privacyMode ? '来源已隐藏' : f.source || '来源'}
                                </span>
                                {f.nlink > 1 && (
                                  <span className="badge badge--retrying mono">硬链接×{f.nlink}</span>
                                )}
                                <span className="mono" style={{ fontSize: 12, wordBreak: 'break-all' }}>
                                  {privacyMode ? MASK_PATH : f.path}
                                </span>
                                {f.sidecars.length > 0 && (
                                  <span className="faint" style={{ fontSize: 11 }}>
                                    （配套保护：{privacyMode ? `${f.sidecars.length} 个文件` : f.sidecars.join(', ')}）
                                  </span>
                                )}
                              </div>
                              {!effectiveKeeper && !isSkipped && (
                                <button
                                  type="button"
                                  className="btn btn--sm"
                                  disabled={busy}
                                  onClick={() => {
                                    if (!dupSelectionDirty) {
                                      dupBaseStaleRef.current = Boolean(cleanupResult?.stale)
                                    }
                                    setDupKeepOverrides((prev) => ({ ...prev, [group.group_id]: f.path }))
                                    setDupSelectionDirty(true)
                                    markSinglePreviewStale('cleanup:duplicate')
                                  }}
                                >
                                  设为保留
                                </button>
                              )}
                            </div>
                          )
                        })}
                      </div>
                    </div>
                  )
                })}
              </div>
            )
          ) : dislikeItems.length === 0 ? (
            <div className="empty">当前无待清理的点踩文件</div>
          ) : (
            <table className="tbl">
              <thead>
                <tr>
                  <th>待移除文件</th>
                  <th style={{ width: 220 }}>清理原因</th>
                </tr>
              </thead>
              <tbody>
                {dislikeItems.map((item, idx) => (
                  <tr key={idx}>
                    <td className="mono" style={{ fontSize: 12, wordBreak: 'break-all' }}>
                      {privacyMode ? MASK_PATH : asStr(item.path)}
                    </td>
                    <td className="muted" style={{ fontSize: 12 }}>
                      {privacyMode ? 'Peach 不合口味' : asStr(item.keep) || 'Peach 不合口味'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}

          {cleanupResult && !cleanupResult.execute && renderPager(
            cleanupSlot,
            cleanupMode === 'duplicate' ? asNum(data?.total_groups, dupGroups.length) : cleanupResult.count,
            CLEANUP_PAGE_SIZE,
          )}

          {cleanupErrors.length > 0 && (
            <div style={{ padding: '12px 16px', borderTop: '1px solid var(--line-soft)', background: 'var(--danger-soft)', color: 'var(--danger)', fontSize: 12 }}>
              {privacyMode
                ? `发生 ${cleanupErrors.length} 条错误（已开启隐私模式）`
                : cleanupErrors.map((msg, i) => <div key={i}>{msg}</div>)}
            </div>
          )}
        </section>

        {/* 回收站面板 */}
        <section className="tablecard">
          <div style={{ padding: '14px 16px', borderBottom: '1px solid var(--line-soft)', display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
            <div>
              <span className="hud-kicker">
                <Icon name="history" size={14} />
                回收站（{trashItems.length} 个文件）
              </span>
              <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                文件保留 {Math.round(retentionSec / 86400)} 天，到期自动永久删除释放空间；恢复后同一次点踩不会再次触发删除。
              </div>
            </div>
            <button type="button" className="btn btn--sm" disabled={trashLoading} onClick={() => void loadTrash()}>
              <Icon name="refresh" size={14} />
              刷新回收站
            </button>
          </div>

          {trashItems.length === 0 ? (
            <div className="empty">回收站为空</div>
          ) : (
            <table className="tbl">
              <thead>
                <tr>
                  <th>原路径</th>
                  <th style={{ width: 130 }}>来源</th>
                  <th style={{ width: 170 }}>入站时间</th>
                  <th style={{ width: 120 }}>剩余保留</th>
                  <th style={{ width: 100 }}>操作</th>
                </tr>
              </thead>
              <tbody>
                {visibleTrashItems.map((item) => {
                  const isDisliked = Boolean(item.disliked)
                  return (
                    <tr key={item.id}>
                      <td className="mono" style={{ fontSize: 12, wordBreak: 'break-all' }}>
                        {privacyMode ? MASK_PATH : item.original}
                      </td>
                      <td>
                        <span className={isDisliked ? 'badge badge--retrying' : 'badge badge--queued'}>
                          {isDisliked ? '点踩移除' : '查重移除'}
                        </span>
                      </td>
                      <td className="mono muted" style={{ fontSize: 12 }}>{formatTimestamp(item.created)}</td>
                      <td className="mono" style={{ fontSize: 12 }}>{formatRemainingDays(item.created, retentionSec)}</td>
                      <td>
                        <button
                          type="button"
                          className="btn btn--sm"
                          disabled={busy || restoringId === item.id}
                          onClick={() => void handleRestoreTrash(item.id)}
                        >
                          <Icon name="rotate-ccw" size={13} />
                          {restoringId === item.id ? '恢复中…' : '恢复'}
                        </button>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}

          {trashItems.length > TRASH_PAGE_SIZE && (
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '12px 16px', borderTop: '1px solid var(--line-soft)' }}>
              <span className="muted" style={{ fontSize: 12 }}>
                第 <span className="mono">{trashPage + 1}</span> / <span className="mono">{trashTotalPages}</span> 页 · 共 <span className="mono">{trashItems.length}</span> 项
              </span>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="btn btn--sm" disabled={trashPage <= 0} onClick={() => setTrashPage((p) => Math.max(0, p - 1))}>
                  上一页
                </button>
                <button type="button" className="btn btn--sm" disabled={trashPage + 1 >= trashTotalPages} onClick={() => setTrashPage((p) => Math.min(trashTotalPages - 1, p + 1))}>
                  下一页
                </button>
              </div>
            </div>
          )}
        </section>
      </div>
    )
  }

  const renderTagsTab = () => {
    const data = tagsResult?.data
    const stats = asRecord(data?.stats)
    const tagsErrors = asStrArray(data?.errors)

    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        {/* 清洗选项 */}
        <section className="card" style={{ padding: 18, display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
            <span className="hud-kicker">
              <Icon name="tag" size={14} />
              NFO 标签清洗选项
            </span>
            {status && (
              <span className="faint" style={{ fontSize: 12 }}>
                定时清洗：{status.auto_clean_tags_minutes ? `每 ${status.auto_clean_tags_minutes} 分钟` : '已关闭'}
              </span>
            )}
          </div>

          <div style={{ display: 'flex', gap: 20, flexWrap: 'wrap' }}>
            <label className="check-line">
              <input
                type="checkbox"
                className="rowcheck"
                checked={createMissingNfo}
                disabled={busy}
                onChange={(e) => {
                  setCreateMissingNfo(e.target.checked)
                  markSinglePreviewStale('clean-tags')
                }}
              />
              补齐缺失的 NFO（create_missing_nfo）
            </label>
            <label className="check-line">
              <input
                type="checkbox"
                className="rowcheck"
                checked={backupNfo}
                disabled={busy}
                onChange={(e) => {
                  setBackupNfo(e.target.checked)
                  markSinglePreviewStale('clean-tags')
                }}
              />
              备份原始 NFO（backup_nfo）
            </label>
            <label className="check-line">
              <input
                type="checkbox"
                className="rowcheck"
                checked={tagsForceRecheck}
                disabled={busy}
                onChange={(e) => {
                  setTagsForceRecheck(e.target.checked)
                  markSinglePreviewStale('clean-tags')
                }}
              />
              强制全量重解析（force_recheck）
            </label>
          </div>

          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
            <button
              type="button"
              className={tagsCanExecute ? 'btn' : 'btn btn--primary'}
              disabled={busy}
              onClick={() => void handleRunTags(false)}
            >
              <Icon name="scan" size={15} />
              预览标签
            </button>
            <button
              type="button"
              className={tagsCanExecute ? 'btn btn--primary' : 'btn'}
              disabled={!tagsCanExecute}
              onClick={() => void handleRunTags(true)}
            >
              <Icon name="play" size={15} />
              写入标签
            </button>
          </div>
        </section>

        {/* 统计与分页差异表 */}
        <section className="tablecard">
          <div style={{ padding: '14px 16px', borderBottom: '1px solid var(--line-soft)', display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
              <span className="hud-kicker">
                <Icon name="list" size={14} />
                {tagsResult?.execute ? '标签写入结果' : '标签差异预览'}
              </span>
              {tagsResult && (
                <span className={tagsResult.stale ? 'badge badge--conflict' : asNum(stats.errors) > 0 ? 'badge badge--failed' : 'badge badge--success'}>
                  {tagsResult.stale ? '规则或文件已变动，请重新预览' : tagsResult.execute ? '执行完成' : '预览就绪'}
                </span>
              )}
            </div>

            {tagsResult && data && (
              <>
                <div style={{ fontSize: 14, fontWeight: 600 }}>
                  扫描 {asNum(stats.scanned_nfo)} 份 NFO，{tagsResult.execute ? '已' : '待'}更新 {asNum(stats.updated_nfo)} 份，
                  {tagsResult.execute ? '已' : '待'}新建 {asNum(stats.created_nfo)} 份，无变化 {asNum(stats.unchanged)} 份
                  {asNum(stats.errors) > 0 ? `，异常 ${asNum(stats.errors)} 份` : ''}
                </div>
                <div className="muted" style={{ fontSize: 12, display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                  {tagsResult.createdAt > 0 && <span>预览时间 {formatTimestamp(tagsResult.createdAt)}</span>}
                  {asNum(data.cache_hits) > 0 && <span>NFO 缓存命中 {asNum(data.cache_hits)} 份</span>}
                </div>
              </>
            )}

            {tagAllItems.length > 0 && (
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 2 }}>
                {(
                  [
                    ['ALL', `全部（${tagAllItems.length}）`],
                    ['UPDATE_NFO', 'UPDATE_NFO · 待更新'],
                    ['CREATE_NFO', 'CREATE_NFO · 待新建'],
                    ['ERROR', 'ERROR · 解析异常'],
                  ] as Array<[TagFilter, string]>
                ).map(([code, label]) => (
                  <button
                    key={code}
                    type="button"
                    className={tagFilter === code ? 'btn btn--primary btn--sm' : 'btn btn--sm'}
                    onClick={() => setTagFilter(code)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            )}
          </div>

          {!tagsResult ? (
            <div className="empty">尚未生成标签预览，点击「预览标签」查看 NFO 增减差异。</div>
          ) : filteredTagItems.length === 0 ? (
            <div className="empty">当前筛选下无差异项</div>
          ) : (
            <table className="tbl">
              <thead>
                <tr>
                  <th style={{ width: 130 }}>操作</th>
                  <th>NFO 文件</th>
                  <th>新增标签</th>
                  <th>移除标签</th>
                </tr>
              </thead>
              <tbody>
                {filteredTagItems.map((item, idx) => {
                  const action = asStr(item.action)
                  const added = asStrArray(item.added)
                  const removed = asStrArray(item.removed)
                  const errText = asStr(item.error)
                  return (
                    <tr key={`${asStr(item.nfo_path)}-${idx}`}>
                      <td>
                        <span
                          className={
                            action === 'ERROR'
                              ? 'badge badge--failed'
                              : action === 'CREATE_NFO'
                                ? 'badge badge--planned'
                                : 'badge badge--success'
                          }
                        >
                          {action || 'UPDATE_NFO'}
                        </span>
                      </td>
                      <td className="mono" style={{ fontSize: 12, wordBreak: 'break-all' }}>
                        {privacyMode ? MASK_PATH : asStr(item.nfo_path)}
                        {errText && (
                          <div style={{ color: 'var(--danger)', fontSize: 11, marginTop: 2 }}>
                            {privacyMode ? '解析错误详情已脱敏' : errText}
                          </div>
                        )}
                      </td>
                      <td style={{ fontSize: 12 }}>
                        {added.length === 0 ? (
                          <span className="faint">—</span>
                        ) : privacyMode ? (
                          <span className="badge badge--success">+{added.length} 项</span>
                        ) : (
                          <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                            {added.map((t, i) => (
                              <span key={i} className="badge badge--success" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                                + {t}
                              </span>
                            ))}
                          </div>
                        )}
                      </td>
                      <td style={{ fontSize: 12 }}>
                        {removed.length === 0 ? (
                          <span className="faint">—</span>
                        ) : privacyMode ? (
                          <span className="badge badge--failed">−{removed.length} 项</span>
                        ) : (
                          <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                            {removed.map((t, i) => (
                              <span key={i} className="badge badge--failed" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                                − {t}
                              </span>
                            ))}
                          </div>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}

          {tagsResult && !tagsResult.execute && renderPager('clean-tags', tagsPaged?.total ?? asNum(data?.total_changes, tagAllItems.length), TAGS_PAGE_SIZE)}

          {tagsErrors.length > 0 && (
            <div style={{ padding: '12px 16px', borderTop: '1px solid var(--line-soft)', background: 'var(--danger-soft)', color: 'var(--danger)', fontSize: 12 }}>
              {privacyMode
                ? `发生 ${tagsErrors.length} 条错误（已开启隐私模式）`
                : tagsErrors.map((msg, i) => <div key={i}>{msg}</div>)}
            </div>
          )}
        </section>

        {/* NFO 标签规则 JSON 编辑器 */}
        <section ref={rulesSectionRef} className="card" style={{ padding: 18, display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <span className="hud-kicker">
                <Icon name="sliders" size={14} />
                NFO 标签规则编辑器
              </span>
              <code className="mono" style={{ fontSize: 12, background: 'var(--surface-2)', padding: '2px 8px', borderRadius: 6, border: '1px solid var(--line-soft)' }}>
                tag_rules.json
              </code>
              {rulesDirty && !privacyMode && <span className="badge badge--conflict">未保存</span>}
            </div>
            {!privacyMode && (
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <button type="button" className="btn btn--sm" disabled={rulesSaving} onClick={() => void loadRules(true)}>
                  <Icon name="refresh" size={14} />
                  重新加载
                </button>
                <button type="button" className="btn btn--sm" disabled={!rulesLoaded} onClick={handleValidateRules}>
                  <Icon name="check-circle" size={14} />
                  校验 JSON
                </button>
                <button type="button" className="btn btn--primary btn--sm" disabled={!rulesLoaded || !rulesDirty || rulesSaving} onClick={() => void handleSaveRules()}>
                  {rulesSaving ? '保存中…' : '保存规则'}
                </button>
              </div>
            )}
          </div>

          {privacyMode ? (
            <div
              className="empty"
              style={{
                background: 'var(--surface-2)',
                border: '1px dashed var(--line-strong)',
                borderRadius: 8,
                padding: '32px 18px',
              }}
            >
              隐私模式已开启，已遮蔽 <span className="mono">tag_rules.json</span> 内容。关闭隐私模式后可查看和编辑规则。
            </div>
          ) : (
            <>
              <textarea
                aria-label="标签规则 JSON"
                spellCheck={false}
                className="field mono"
                value={rulesText}
                readOnly={!rulesLoaded}
                onChange={(e) => {
                  setRulesText(e.target.value)
                  setRulesDirty(true)
                  setRulesError('')
                }}
                style={{
                  minHeight: 300,
                  padding: '12px 14px',
                  lineHeight: 1.6,
                  fontSize: 12.5,
                  resize: 'vertical',
                  whiteSpace: 'pre',
                }}
                placeholder="正在加载 tag_rules.json…"
              />
              {rulesError && (
                <div style={{ color: 'var(--danger)', fontSize: 12, background: 'var(--danger-soft)', padding: '8px 12px', borderRadius: 6 }}>
                  JSON 语法错误：{rulesError}
                </div>
              )}
            </>
          )}
        </section>
      </div>
    )
  }

  const renderMaintenanceTab = () => {
    const latest = maintenance?.latest
    const sum = latest?.summary
    const sources = sum?.sources || []
    const cache = maintenance?.cache
    const cacheText =
      cache?.status === 'complete'
        ? `Peach 上次检查发现闲置缓存 ${asNum(cache.files)} 个，合计 ${formatMiB(cache.bytes)}`
        : CACHE_STATUS_MESSAGES[cache?.status || 'unconfigured'] || '闲置缓存状态未知'

    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        {/* 配置状态与操作 */}
        <section className="card" style={{ padding: 18, display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 14, flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span className="hud-kicker">
                <Icon name="disk" size={14} />
                本地馆藏核对
              </span>
              <span className={maintenance?.configured ? 'badge badge--success' : 'badge badge--skipped'}>
                {maintenance?.configured ? '已配置' : '未配置挂载'}
              </span>
            </div>
            <div className="muted" style={{ fontSize: 13 }}>
              {maintenance?.configured
                ? `${maintenance.hours ? `每 ${maintenance.hours} 小时自动检查` : '手动检查'} · 上次检查：${latest ? formatTimestamp(latest.created_at) : '暂无记录'}`
                : '请先挂载 Peach 配置文件和数据库，当前仅可查看历史结果'}
            </div>
          </div>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn--sm"
              disabled={maintenanceLoading}
              onClick={() => void loadMaintenance()}
            >
              <Icon name="refresh" size={14} />
              刷新维护报告
            </button>
            <button
              type="button"
              className="btn btn--primary btn--sm"
              disabled={busy || !maintenance?.configured}
              onClick={() => void startTask('maintenance', {}, { kind: 'maintenance' })}
            >
              <Icon name="scan" size={14} />
              检查记录
            </button>
          </div>
        </section>

        {/* 汇总 KPI */}
        {sum ? (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 12 }}>
            {[
              { label: '疑似可清理 (missing)', value: sum.missing, color: 'var(--warning)' },
              { label: '带个人记录 (personal)', value: sum.personal, color: 'var(--info)' },
              { label: '已标为丢失 (vanished)', value: sum.vanished, color: 'var(--danger)' },
              { label: '未映射 (unmapped)', value: sum.unmapped, color: 'var(--text)' },
              { label: '离线来源 (offline)', value: sum.offline, color: 'var(--danger)' },
              { label: '未能核对 (unknown)', value: sum.unknown, color: 'var(--text-muted)' },
            ].map((stat) => (
              <div key={stat.label} className="card" style={{ padding: '14px 16px' }}>
                <div className="faint" style={{ fontSize: 12 }}>{stat.label}</div>
                <div className="mono" style={{ fontSize: 24, fontWeight: 700, color: stat.color, marginTop: 4 }}>
                  {asNum(stat.value).toLocaleString()}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div className="card empty">尚无馆藏检查记录，点击「检查记录」生成报告。</div>
        )}

        {/* 按来源表格 */}
        <section className="tablecard">
          <div style={{ padding: '14px 16px', borderBottom: '1px solid var(--line-soft)' }}>
            <span className="hud-kicker">
              <Icon name="server" size={14} />
              按来源目录统计
            </span>
          </div>
          {sources.length === 0 ? (
            <div className="empty">暂无来源统计数据</div>
          ) : (
            <table className="tbl">
              <thead>
                <tr>
                  <th>来源路径 (root)</th>
                  <th style={{ width: 100 }}>在线状态</th>
                  <th style={{ width: 100 }}>总计 (total)</th>
                  <th style={{ width: 110 }}>缺失 (missing)</th>
                  <th style={{ width: 120 }}>个人 (personal)</th>
                  <th style={{ width: 120 }}>未知 (unknown)</th>
                </tr>
              </thead>
              <tbody>
                {sources.map((src, idx) => (
                  <tr key={`${src.root}-${idx}`}>
                    <td className="mono" style={{ fontSize: 12, wordBreak: 'break-all' }}>
                      {privacyMode ? `来源 ${idx + 1} (${MASK_PATH})` : src.root}
                    </td>
                    <td>
                      <span className={src.online ? 'badge badge--success' : 'badge badge--failed'}>
                        {src.online ? '在线' : '离线'}
                      </span>
                    </td>
                    <td className="mono">{asNum(src.total).toLocaleString()}</td>
                    <td className="mono">{asNum(src.missing).toLocaleString()}</td>
                    <td className="mono">{asNum(src.personal).toLocaleString()}</td>
                    <td className="mono">{asNum(src.unknown).toLocaleString()}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>

        {/* Peach 缓存与外链 */}
        <section className="card" style={{ padding: 18, display: 'flex', flexDirection: 'column', gap: 14 }}>
          <span className="hud-kicker">
            <Icon name="external" size={14} />
            在 Peach 中完成清理
          </span>
          <div className="muted" style={{ fontSize: 13 }}>
            迁移时先在 Peach 添加并扫描新库，保留旧来源并确保可访问，核对完失效记录后再移除旧配置。
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 12 }}>
            <div style={{ background: 'var(--surface-2)', border: '1px solid var(--line-soft)', borderRadius: 10, padding: 14, display: 'flex', flexDirection: 'column', gap: 8 }}>
              <div style={{ fontWeight: 600, fontSize: 14 }}>资源同步</div>
              <div className="muted" style={{ fontSize: 12 }}>
                先执行「检查文件」，核对失效记录、空目录与闲置缓存，再确认「清理失效条目」。
              </div>
              <div style={{ fontSize: 12, color: cache?.status === 'complete' ? 'var(--primary-on)' : 'var(--text-faint)', fontWeight: cache?.status === 'complete' ? 600 : 400 }}>
                {cacheText}
              </div>
              {peachSyncUrl ? (
                <a className="btn btn--sm btn--primary" style={{ alignSelf: 'flex-start', textDecoration: 'none' }} href={peachSyncUrl} target="_blank" rel="noopener noreferrer">
                  <Icon name="external" size={14} />
                  资源同步 ↗
                </a>
              ) : (
                <span className="faint" style={{ fontSize: 12 }}>Peach 地址无效，无法生成安全外链</span>
              )}
            </div>

            <div style={{ background: 'var(--surface-2)', border: '1px solid var(--line-soft)', borderRadius: 10, padding: 14, display: 'flex', flexDirection: 'column', gap: 8 }}>
              <div style={{ fontWeight: 600, fontSize: 14 }}>文件已丢失的记录</div>
              <div className="muted" style={{ fontSize: 12 }}>
                核对剩余的个人记录，可转移到新文件，或勾选后在 Peach 中永久删除所选记录。
              </div>
              {peachOrphanUrl ? (
                <a className="btn btn--sm" style={{ alignSelf: 'flex-start', textDecoration: 'none', marginTop: 'auto' }} href={peachOrphanUrl} target="_blank" rel="noopener noreferrer">
                  <Icon name="external" size={14} />
                  文件已丢失的记录 ↗
                </a>
              ) : (
                <span className="faint" style={{ fontSize: 12 }}>Peach 地址无效，无法生成安全外链</span>
              )}
            </div>
          </div>
        </section>
      </div>
    )
  }

  const renderUndoTab = () => (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {blockedUndo && (
        <section
          className="card"
          role="alert"
          style={{
            padding: 16,
            borderColor: 'var(--warning-border)',
            background: 'var(--warning-soft)',
            display: 'flex',
            flexDirection: 'column',
            gap: 8,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
            <span style={{ fontWeight: 700, fontSize: 14, color: 'var(--warning)' }}>
              无法回滚批次 <span className="mono">{blockedUndo.logName}</span>：存在后续变更批次
            </span>
            <button type="button" className="btn btn--ghost btn--sm" onClick={() => setBlockedUndo(null)}>
              <Icon name="x" size={14} />
            </button>
          </div>
          <div style={{ fontSize: 13 }}>
            请先按顺序撤回以下后续批次后，再重试回滚本批：
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {(blockedUndo.details.length > 0
              ? blockedUndo.details
              : blockedUndo.blockedBy.map((b): PeachUndoBlockedDetail => ({
                  batch_name: b,
                  count: 0,
                  origin: '',
                  sample_paths: [],
                }))
            ).map((d) => {
              const originText = d.origin === 'library' ? '库内整理' : d.origin === 'inbox' ? '待整理工作台' : ''
              return (
                <div
                  key={d.batch_name}
                  className="card"
                  style={{ padding: '8px 12px', background: 'var(--surface)', display: 'flex', flexDirection: 'column', gap: 4 }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    {originText && (
                      <span className={d.origin === 'library' ? 'badge badge--success' : 'badge badge--downloading'} style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                        {originText}
                      </span>
                    )}
                    <span className="mono" style={{ fontWeight: 600, fontSize: 12.5 }}>{d.batch_name}</span>
                    {d.count > 0 && <span className="muted num" style={{ fontSize: 12 }}>涉及 {d.count} 个文件</span>}
                    <div style={{ flex: 1 }} />
                    <Link
                      to={`/peach?tab=library&batch=${encodeURIComponent(d.batch_name)}`}
                      className="btn btn--ghost btn--sm"
                      style={{ textDecoration: 'none' }}
                    >
                      查看此批次 <Icon name="arrow-right" size={13} />
                    </Link>
                  </div>
                  {d.sample_paths && d.sample_paths.length > 0 && (
                    <div className="muted mono" style={{ fontSize: 11.5, wordBreak: 'break-all' }}>
                      示例：{privacyMode ? `${d.sample_paths.length} 条路径（隐私模式已隐藏）` : d.sample_paths.slice(0, 3).join('；')}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
          {blockedUndo.errors.length > 0 && (
            <div style={{ color: 'var(--danger)', fontSize: 12 }}>
              {privacyMode
                ? `共 ${blockedUndo.errors.length} 条阻断详情（已开启隐私模式）`
                : blockedUndo.errors.map((errMsg, i) => <div key={i}>{errMsg}</div>)}
            </div>
          )}
        </section>
      )}

      {lastUndoResult && (
        <section
          className="card"
          style={{
            padding: 16,
            borderColor: lastUndoResult.result.failed > 0 ? 'var(--warning)' : 'var(--success)',
            background: lastUndoResult.result.failed > 0 ? 'var(--warning-soft)' : 'var(--success-soft)',
            display: 'flex',
            flexDirection: 'column',
            gap: 6,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
            <span style={{ fontWeight: 600, fontSize: 14 }}>
              回滚批次 <span className="mono">{lastUndoResult.logName}</span> 完成
            </span>
            <button type="button" className="btn btn--ghost btn--sm" onClick={() => setLastUndoResult(null)}>
              <Icon name="x" size={14} />
            </button>
          </div>
          <div style={{ fontSize: 13 }}>
            成功恢复 <b className="mono">{lastUndoResult.result.restored}</b> 个文件，失败 <b className="mono">{lastUndoResult.result.failed}</b> 个。
            {(lastUndoResult.result.library_refreshed || lastUndoResult.result.library_needs_rescan) && (
              <span style={{ marginLeft: 8, fontWeight: 500 }}>
                {lastUndoResult.result.library_refreshed
                  ? '已同步更新库内清单并重开对应复查项。'
                  : '已重开对应复查项，建议前往「库内整理」刷新核对。'}
              </span>
            )}
          </div>
          {(lastUndoResult.result.library_refreshed || lastUndoResult.result.library_needs_rescan) && (
            <div>
              <Link to="/peach?tab=library" className="btn btn--sm" style={{ textDecoration: 'none' }}>
                前往库内整理 <Icon name="arrow-right" size={13} />
              </Link>
            </div>
          )}
          {lastUndoResult.result.errors?.length > 0 && (
            <div style={{ color: 'var(--danger)', fontSize: 12, marginTop: 4 }}>
              {privacyMode
                ? `共 ${lastUndoResult.result.errors.length} 条错误（已开启隐私模式）`
                : lastUndoResult.result.errors.map((errMsg, i) => <div key={i}>{errMsg}</div>)}
            </div>
          )}
        </section>
      )}

      <section className="tablecard">
        <div style={{ padding: '14px 16px', borderBottom: '1px solid var(--line-soft)', display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
          <div>
            <span className="hud-kicker">
              <Icon name="history" size={14} />
              整理与复核回滚批次
            </span>
            <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
              按批次恢复文件位置，遇到同名文件时自动跳过并报告冲突。
            </div>
          </div>
          <button type="button" className="btn btn--sm" disabled={undoLoading} onClick={() => void loadUndoLogs()}>
            <Icon name="refresh" size={14} />
            刷新记录
          </button>
        </div>

        {undoLoading && undoLogs.length === 0 ? (
          <div className="empty">正在读取回滚记录…</div>
        ) : undoLogs.length === 0 ? (
          <div className="empty">暂无回滚记录，执行整理或归档复核后会在此生成批次。</div>
        ) : (
          <table className="tbl">
            <thead>
              <tr>
                <th style={{ width: 118 }}>类型</th>
                <th style={{ width: 110 }}>状态</th>
                <th>批次日志文件</th>
                <th style={{ width: 224 }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {undoLogs.map((name) => {
                const isCodeReview = name.startsWith('undo_log_codes_')
                const batchInfo = undoStatuses[name]
                const isLibraryBatch = batchInfo?.origin === 'library'
                const isInboxBatch = batchInfo?.origin === 'inbox'
                const batchStatus = batchInfo?.status || (batchInfo?.completed ? 'completed' : 'ready')
                const statusLabelMap: Record<string, string> = {
                  running: '执行中',
                  ready: '可回滚',
                  undoing: '回滚中',
                  waiting_retry: '等待重试',
                  needs_review: '待核对',
                  completed: '已完成',
                }
                const statusClassMap: Record<string, string> = {
                  running: 'badge badge--downloading',
                  ready: 'badge badge--queued',
                  undoing: 'badge badge--planned',
                  waiting_retry: 'badge badge--retrying',
                  needs_review: 'badge badge--conflict',
                  completed: 'badge badge--done',
                }
                const disabledByState = batchStatus === 'running' || batchStatus === 'completed' || batchStatus === 'undoing'
                const btnLabel =
                  rollingBackLog === name
                    ? '回滚中…'
                    : batchStatus === 'running'
                      ? '执行中'
                      : batchStatus === 'completed'
                        ? '已回滚'
                        : batchStatus === 'waiting_retry'
                          ? '重试回滚'
                          : '一键回滚'
                return (
                  <tr key={name}>
                    <td>
                      <span className={isLibraryBatch ? 'badge badge--success' : isInboxBatch ? 'badge badge--downloading' : isCodeReview ? 'badge badge--planned' : 'badge badge--queued'}>
                        {isLibraryBatch ? '库内整理' : isInboxBatch ? '待整理工作台' : isCodeReview ? '归档复核' : '普通整理'}
                      </span>
                    </td>
                    <td>
                      <span className={statusClassMap[batchStatus] || 'badge badge--queued'}>
                        {statusLabelMap[batchStatus] || batchStatus}
                      </span>
                    </td>
                    <td className="mono" style={{ fontSize: 13 }}>{name}</td>
                    <td>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                        <Link
                          to={`/peach?tab=library&batch=${encodeURIComponent(name)}`}
                          className="btn btn--ghost btn--sm"
                          style={{ textDecoration: 'none' }}
                        >
                          查看本批
                        </Link>
                        <button
                          type="button"
                          className="btn btn--sm"
                          disabled={busy || rollingBackLog !== null || disabledByState}
                          onClick={() => void handleUndoLog(name)}
                        >
                          <Icon name="rotate-ccw" size={13} />
                          {btnLabel}
                        </button>
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
      </section>
    </div>
  )

  const tabHeadingMap: Record<PeachTab, { title: string; desc: string }> = {
    workbench: { title: '媒体库概览', desc: '查看运行中任务、待处理项与最近批次' },
    inbox: { title: '待整理', desc: '仅处理 04_待整理_Inbox' },
    library: { title: '库内整理', desc: '核对 01～03 已归档内容、预览调整并执行' },
    organize: { title: '归档复核', desc: '核对已归档分类或导入外部源目录' },
    cleanup: { title: '媒体清理', desc: '重复文件、不合口味与回收站管理' },
    tags: { title: '标签清洗', desc: '清洗 NFO 标签与维护规则' },
    maintenance: { title: '馆藏核对', desc: '只读检查 Peach 索引与文件路径一致性' },
    undo: { title: '操作记录', desc: '查看历史移动批次并整批回滚' },
  }
  const heading = tabHeadingMap[tab]
  const hideGenericHead = tab === 'inbox' || tab === 'library'

  return (
    <div>
      {/* 精简页头：待整理与库内整理页让出首屏空间给样图与分组 */}
      {!hideGenericHead && (
        <header className="topbar" style={{ marginBottom: 14 }}>
          <div className="topbar__title">
            <h1 style={{ margin: 0 }}>{heading.title}</h1>
            <p style={{ margin: '4px 0 0' }}>{heading.desc}</p>
          </div>
          <div className="topbar__spacer" />
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              aria-expanded={showStorageDetail}
              onClick={() => setShowStorageDetail((v) => !v)}
            >
              <Icon name="disk" size={14} />
              存储状态
            </button>
            <button type="button" className="btn btn--sm" disabled={refreshing} onClick={() => void handleRefreshAll()}>
              <Icon name="refresh" size={15} />
              {refreshing ? '刷新中…' : '刷新'}
            </button>
          </div>
        </header>
      )}

      {!hideGenericHead && showStorageDetail && (
        <div className="card" style={{ padding: '10px 14px', marginBottom: 14, fontSize: 13, display: 'flex', flexWrap: 'wrap', gap: 12, alignItems: 'center' }}>
          <span className="muted">目标库路径：</span>
          <span className="path-wrap" style={{ fontSize: 12.5 }}>
            {privacyMode ? MASK_PATH : status?.target || '未配置'}
          </span>
          <Link to="/settings?section=integrations" className="btn btn--ghost btn--sm" style={{ marginLeft: 'auto', textDecoration: 'none' }}>
            连接设置 <Icon name="arrow-right" size={13} />
          </Link>
        </div>
      )}

      {/* 提示消息 */}
      {notice && (() => {
        const c = noticeColors(notice.kind)
        return (
          <div
            role="status"
            className="card"
            style={{
              padding: '10px 14px',
              marginBottom: 14,
              background: c.bg,
              borderColor: c.border,
              color: c.text,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 12,
              fontSize: 13,
            }}
          >
            <span>{notice.message}</span>
            <button type="button" className="btn btn--ghost btn--sm" style={{ color: c.text, height: 24, padding: '0 6px' }} onClick={() => setNotice(null)} aria-label="关闭提示">
              <Icon name="x" size={14} />
            </button>
          </div>
        )
      })()}

      {/* 全局运行中任务进度条 */}
      {renderActiveTaskBar()}

      {tab === 'workbench' && renderWorkbenchTab()}
      {tab === 'inbox' && (
        <PeachInboxTab
          privacyMode={privacyMode}
          busy={activeTask?.status === 'running' || startingAction}
          refreshTick={inboxRefreshTick}
          onScanStarted={handleInboxScanStarted}
          onNotice={handleInboxNotice}
          onAuthRequired={onAuthRequired}
        />
      )}
      {tab === 'library' && (
        <PeachLibraryTab
          privacyMode={privacyMode}
          busy={activeTask?.status === 'running' || startingAction}
          refreshTick={libraryRefreshTick}
          onScanStarted={handleLibraryScanStarted}
          onExecuteStarted={handleLibraryExecuteStarted}
          onNavigateTab={(nextTab) => setTab(parsePeachTab(nextTab))}
          lastExecuteResult={lastLibraryExecuteResult}
          onDismissExecuteResult={() => setLastLibraryExecuteResult(null)}
          onNotice={handleInboxNotice}
          onAuthRequired={onAuthRequired}
        />
      )}
      {tab === 'organize' && renderOrganizeTab()}
      {tab === 'cleanup' && renderCleanupTab()}
      {tab === 'tags' && renderTagsTab()}
      {tab === 'maintenance' && renderMaintenanceTab()}
      {tab === 'undo' && renderUndoTab()}
    </div>
  )
}
