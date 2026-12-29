import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api, AuthRequiredError } from '../api/client'
import type {
  PeachInboxConflictPolicy,
  PeachInboxTargetChoice,
  PeachInboxTargetMode,
  PeachLibraryBatch,
  PeachLibraryCodeStatus,
  PeachLibraryDecision,
  PeachLibraryDraft,
  PeachLibraryDraftPayload,
  PeachLibraryExecuteResponse,
  PeachLibraryGroup,
  PeachLibraryGroupsResponse,
  PeachLibraryItem,
  PeachLibraryPreset,
  PeachLibraryPreviewRow,
  PeachLibraryPreviewStatusFilter,
  PeachLibraryPreviewSummary,
  PeachLibraryReviewStatus,
  PeachLibraryView,
} from '../api/types'
import { Icon } from './Icon'
import { ConfirmDialog } from './ConfirmDialog'
import { PathText } from './PathText'
import { MASK_TEXT } from '../lib/usePrivacy'

interface Props {
  privacyMode: boolean
  busy: boolean
  refreshTick: number
  onScanStarted: (taskId: string, reused?: boolean, kind?: 'library' | 'library-execute') => void
  onNotice: (kind: 'info' | 'success' | 'warning' | 'danger', message: string) => void
  onAuthRequired: () => void
  onExecuteStarted?: (taskId: string, reused?: boolean) => void
  onNavigateTab?: (tab: string) => void
  lastExecuteResult?: PeachLibraryExecuteResponse | null
  onDismissExecuteResult?: () => void
}

const GROUP_PAGE_SIZE = 30
const ITEM_PAGE_SIZE = 50
const PREVIEW_PAGE_SIZE = 100
const LARGE_SELECTION_THRESHOLD = 100

const PREVIEW_STATUS_TABS: Array<{ key: PeachLibraryPreviewStatusFilter; label: string }> = [
  { key: '', label: '全部' },
  { key: 'planned', label: '计划移动' },
  { key: 'conflict', label: '待核对' },
  { key: 'renamed', label: '重名改名' },
  { key: 'copy', label: '跨卷复制' },
  { key: 'skipped', label: '跳过' },
  { key: 'noop', label: '无需移动' },
]

const VIEW_TABS: Array<{ key: PeachLibraryView; label: string }> = [
  { key: 'dir', label: '按原目录' },
  { key: 'batch', label: '按历史批次' },
  { key: 'account', label: '按账号' },
  { key: 'collection', label: '按合集' },
  { key: 'actor', label: '按人物' },
  { key: 'loose', label: '散件' },
]

const CATEGORY_OPTIONS: Array<{ key: string; label: string; icon: Parameters<typeof Icon>[0]['name'] }> = [
  { key: '01_可刮削影视', label: '可刮削影视', icon: 'folder' },
  { key: '02_素人_社媒', label: '素人 / 社媒', icon: 'heart' },
  { key: '03_动漫_3D', label: '动漫 / 3D', icon: 'grid' },
]

const ALL_MODE_OPTIONS: Array<{ key: PeachInboxTargetMode; label: string }> = [
  { key: 'split_by_account', label: '按平台和账号' },
  { key: 'keep_collection', label: '保留原多级子合集' },
  { key: 'direct', label: '直接归入所选目录' },
]

const ANIME_SUBCATEGORIES = ['', 'MMD', '3D', '2D', '游戏动画']

const CODE_STATUS_OPTIONS: Array<{ key: PeachLibraryCodeStatus | ''; label: string }> = [
  { key: '', label: '全部番号状态' },
  { key: 'reliable', label: '可靠番号' },
  { key: 'manual', label: '人工确认' },
  { key: 'none', label: '无可靠番号' },
  { key: 'conflict', label: '多番号冲突' },
]

const EMPTY_TARGET_CHOICE: PeachInboxTargetChoice = {
  category: '',
  mode: '',
  source: '',
  subcategory: '',
  folder_name: '',
  confirmed: false,
}

function formatSize(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 MB'
  if (bytes >= 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GiB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`
}

function formatTime(ts?: number | string | null): string {
  if (ts === null || ts === undefined || ts === '') return '尚未检查'
  if (typeof ts === 'string') return ts
  if (!Number.isFinite(ts) || ts <= 0) return '尚未检查'
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}

function categoryShortLabel(category: string): string {
  if (category === '01_可刮削影视') return '可刮削影视'
  if (category === '02_素人_社媒') return '素人 / 社媒'
  if (category === '03_动漫_3D') return '动漫 / 3D'
  return '请选择去向'
}

function categoryTinyLabel(category: string): string {
  if (category === '01_可刮削影视') return '01'
  if (category === '02_素人_社媒') return '02'
  if (category === '03_动漫_3D') return '03'
  return category
}

function categoryMoveLabel(category: string): string {
  if (category === '01_可刮削影视') return '影视'
  if (category === '02_素人_社媒') return '社媒'
  if (category === '03_动漫_3D') return '动漫'
  return category
}

function formatCategoryBreakdown(categoryCounts?: Record<string, number>): string {
  if (!categoryCounts) return ''
  return Object.entries(categoryCounts)
    .filter(([, count]) => Number(count) > 0)
    .map(([cat, count]) => `${categoryMoveLabel(cat)} ${count}`)
    .join('、')
}

function fileNameFromRel(rel: string): string {
  const parts = String(rel || '').replace(/\\/g, '/').split('/')
  return parts[parts.length - 1] || rel
}

function parentDirFromRel(rel: string): string {
  const norm = String(rel || '').replace(/\\/g, '/')
  const idx = norm.lastIndexOf('/')
  return idx > 0 ? `${norm.slice(0, idx)}/` : norm
}

function safePreviewReason(row: PeachLibraryPreviewRow): string {
  const st = row.status || 'PLANNED'
  if (st === 'REVIEW') return '存在冲突、无番号拦截或配套文件变化，已原位保留（隐私模式已隐藏详情）'
  if (st === 'SKIPPED') return '已按规则跳过（隐私模式已隐藏详情）'
  if (st === 'NOOP') return '当前已在目标位置，无需移动'
  if (row.renamed) return '目标同名，已按规则整组改名保留'
  if (row.move_mode === 'copy') return '预计跨卷复制（隐私模式已隐藏详情）'
  return '预计同卷快速移动（隐私模式已隐藏详情）'
}

function modeOptionsForCategory(category: string): Array<{ key: PeachInboxTargetMode; label: string }> {
  if (category === '02_素人_社媒') return ALL_MODE_OPTIONS
  return ALL_MODE_OPTIONS.filter((m) => m.key !== 'split_by_account')
}

function exampleTargetPath(choice: PeachInboxTargetChoice): string {
  const cat = choice.category
  if (!cat) return '请先选择目标分类后查看路径示例'
  const source = choice.source.trim() || '其他来源'
  const folder = choice.folder_name.trim() || '示例合集'
  if (cat === '01_可刮削影视') {
    if (choice.mode === 'direct') return `01_可刮削影视/${choice.folder_name.trim() ? `${choice.folder_name.trim()}/` : ''}`
    return `01_可刮削影视/${choice.folder_name.trim() || 'ABC-123'}/`
  }
  if (cat === '02_素人_社媒') {
    if (choice.mode === 'split_by_account') return `02_素人_社媒/${source}/@示例账号/`
    if (choice.mode === 'direct') return `02_素人_社媒/${source}/${choice.folder_name.trim() ? `${choice.folder_name.trim()}/` : ''}`
    return `02_素人_社媒/${source}/${folder}/`
  }
  const parts = ['03_动漫_3D']
  if (choice.subcategory) parts.push(choice.subcategory)
  if (choice.mode !== 'direct') parts.push(folder)
  else if (choice.folder_name.trim()) parts.push(choice.folder_name.trim())
  return `${parts.join('/')}/`
}

function safeBatchName(name: string, privacyMode: boolean): string {
  if (!privacyMode) return name
  return /^undo_log_[A-Za-z0-9_.-]+$/.test(name) ? name : MASK_TEXT
}

function batchOriginBadgeClass(origin: PeachLibraryBatch['origin']): string {
  if (origin === 'inbox') return 'badge badge--downloading'
  if (origin === 'library') return 'badge badge--success'
  if (origin === 'inbox_legacy') return 'badge badge--conflict'
  if (origin === 'code_review') return 'badge badge--planned'
  return 'badge badge--skipped'
}

function codeStatusMeta(status: PeachLibraryCodeStatus): { label: string; className: string } {
  if (status === 'reliable') return { label: '可靠番号', className: 'badge badge--success' }
  if (status === 'manual') return { label: '人工确认', className: 'badge badge--planned' }
  if (status === 'conflict') return { label: '多番号冲突', className: 'badge badge--conflict' }
  return { label: '无可靠番号', className: 'badge badge--retrying' }
}

function reviewDecisionLabel(decision: PeachLibraryDecision): string {
  if (decision === 'keep') return '已留原处'
  if (decision === 'defer') return '已暂缓'
  return '待复查'
}

export function PeachLibraryTab({
  privacyMode,
  busy,
  refreshTick,
  onScanStarted,
  onNotice,
  onAuthRequired,
  onExecuteStarted,
  onNavigateTab,
  lastExecuteResult,
  onDismissExecuteResult,
}: Props) {
  const [searchParams, setSearchParams] = useSearchParams()
  const urlBatch = searchParams.get('batch') || ''
  const urlPreset: PeachLibraryPreset = searchParams.get('preset') === 'review_01' ? 'review_01' : ''

  const [view, setView] = useState<PeachLibraryView>('dir')
  const [categoryFilter, setCategoryFilter] = useState<string>(urlPreset === 'review_01' ? '01_可刮削影视' : '')
  const [dirFilter, setDirFilter] = useState<string>('all')
  const [batchFilter, setBatchFilter] = useState<string>(urlBatch)
  const [reviewStatus, setReviewStatus] = useState<PeachLibraryReviewStatus>('')
  const [codeStatus, setCodeStatus] = useState<PeachLibraryCodeStatus | ''>('')
  const [preset, setPreset] = useState<PeachLibraryPreset>(urlPreset)
  const [sampleSeed, setSampleSeed] = useState<number>(0)
  const [groupOffset, setGroupOffset] = useState<number>(0)

  const [data, setData] = useState<PeachLibraryGroupsResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [savingDraft, setSavingDraft] = useState(false)
  const [expandedGroup, setExpandedGroup] = useState<string>('')
  const [groupItems, setGroupItems] = useState<PeachLibraryItem[]>([])
  const [groupItemsTotal, setGroupItemsTotal] = useState(0)
  const [groupItemsOffset, setGroupItemsOffset] = useState(0)
  const [loadingItems, setLoadingItems] = useState(false)

  const [revealedIds, setRevealedIds] = useState<Record<string, boolean>>({})
  const [revealDraftInputs, setRevealDraftInputs] = useState(false)
  const [thumbFailed, setThumbFailed] = useState<Record<string, number>>({})
  const [videoPreviewId, setVideoPreviewId] = useState<string>('')

  const [sourceInput, setSourceInput] = useState('')
  const [folderInput, setFolderInput] = useState('')
  const [conflictPolicy, setConflictPolicy] = useState<PeachInboxConflictPolicy>('skip')
  const [allowConflicts, setAllowConflicts] = useState(false)
  const [excludeCopy, setExcludeCopy] = useState(false)
  const [previewResult, setPreviewResult] = useState<PeachLibraryPreviewSummary | null>(null)
  const [previewRows, setPreviewRows] = useState<PeachLibraryPreviewRow[]>([])
  const [previewRowsTotal, setPreviewRowsTotal] = useState(0)
  const [previewRowsOffset, setPreviewRowsOffset] = useState(0)
  const [previewStatusFilter, setPreviewStatusFilter] = useState<PeachLibraryPreviewStatusFilter>('')
  const [loadingPreviewRows, setLoadingPreviewRows] = useState(false)
  const [loadingPreview, setLoadingPreview] = useState(false)
  const [executing, setExecuting] = useState(false)
  const [scopeConfirmed, setScopeConfirmed] = useState(false)
  const [onlyPlannedHint, setOnlyPlannedHint] = useState(false)
  const [manualCodeDrafts, setManualCodeDrafts] = useState<Record<string, string>>({})
  const [showMoreOptions, setShowMoreOptions] = useState(false)
  const [showBatches, setShowBatches] = useState(Boolean(urlBatch))
  const [showDirDrawer, setShowDirDrawer] = useState(false)
  const [showTargetSheet, setShowTargetSheet] = useState(false)
  const [showMoreMenu, setShowMoreMenu] = useState(false)
  const [showScanDetail, setShowScanDetail] = useState(false)
  const [confirmFullScanOpen, setConfirmFullScanOpen] = useState(false)
  const [confirmFilteredOpen, setConfirmFilteredOpen] = useState(false)
  const [noteEditingId, setNoteEditingId] = useState<string>('')
  const [noteInput, setNoteInput] = useState<string>('')
  const [failedOtherOpsCount, setFailedOtherOpsCount] = useState(0)
  const [reloadingSelection, setReloadingSelection] = useState(false)

  const onNoticeRef = useRef(onNotice)
  const onAuthRequiredRef = useRef(onAuthRequired)
  const privacyModeRef = useRef(privacyMode)
  privacyModeRef.current = privacyMode
  const mobileTargetBtnRef = useRef<HTMLButtonElement | null>(null)
  const previewTriggerRef = useRef<HTMLElement | null>(null)
  const previewListRef = useRef<HTMLDivElement | null>(null)
  const scopeConfirmRef = useRef<HTMLDivElement | null>(null)
  const confirmExecuteBtnRef = useRef<HTMLButtonElement | null>(null)
  const sourceDirtyRef = useRef(false)
  const folderDirtyRef = useRef(false)
  const targetDirtyRef = useRef(false)
  const sourceInputRef = useRef('')
  const folderInputRef = useRef('')
  const latestChoiceRef = useRef<PeachInboxTargetChoice>(EMPTY_TARGET_CHOICE)
  const snapshotVersionRef = useRef(0)
  const draftRevisionRef = useRef<number | undefined>(undefined)
  const saveChainRef = useRef<Promise<void>>(Promise.resolve())
  const saveSeqRef = useRef(0)
  const inFlightSavesRef = useRef(0)
  const lastSaveErrorRef = useRef<{ kind: 'target' | 'other' | 'undo'; isConflict: boolean; message: string } | null>(null)
  const failedOtherOpsRef = useRef<Map<string, { label: string }>>(new Map())
  const loadGroupsSeqRef = useRef(0)
  const loadItemsSeqRef = useRef(0)
  const previewReqSeqRef = useRef(0)
  const previewPageSeqRef = useRef(0)
  const activePreviewIdRef = useRef('')
  activePreviewIdRef.current = previewResult?.preview_id || ''
  const lastSyncedUrlRef = useRef<{ batch: string; preset: PeachLibraryPreset }>({
    batch: urlBatch,
    preset: urlPreset,
  })

  const activeQueryRef = useRef({
    view,
    category: categoryFilter,
    dir: dirFilter === 'all' ? '' : dirFilter,
    batch: batchFilter,
    reviewStatus,
    codeStatus,
    preset,
    sampleSeed,
    offset: groupOffset,
  })
  activeQueryRef.current = {
    view,
    category: categoryFilter,
    dir: dirFilter === 'all' ? '' : dirFilter,
    batch: batchFilter,
    reviewStatus,
    codeStatus,
    preset,
    sampleSeed,
    offset: groupOffset,
  }
  const expandedGroupRef = useRef(expandedGroup)
  expandedGroupRef.current = expandedGroup
  const groupItemsOffsetRef = useRef(groupItemsOffset)
  groupItemsOffsetRef.current = groupItemsOffset

  useEffect(() => {
    onNoticeRef.current = onNotice
  }, [onNotice])
  useEffect(() => {
    onAuthRequiredRef.current = onAuthRequired
  }, [onAuthRequired])

  // 同步外部跳转来的 URL 参数（如操作记录 → 查看本批）
  useEffect(() => {
    const prev = lastSyncedUrlRef.current
    if (prev.batch === urlBatch && prev.preset === urlPreset) return
    lastSyncedUrlRef.current = { batch: urlBatch, preset: urlPreset }
    setBatchFilter(urlBatch)
    setPreset(urlPreset)
    if (urlPreset === 'review_01') {
      setCategoryFilter('01_可刮削影视')
    } else if (urlBatch) {
      setCategoryFilter('')
    }
    setDirFilter('all')
    setReviewStatus('')
    setCodeStatus('')
    setGroupOffset(0)
    setExpandedGroup('')
    setGroupItems([])
    if (urlBatch) setShowBatches(true)
  }, [urlBatch, urlPreset])

  const syncUrlParams = useCallback((nextBatch: string, nextPreset: PeachLibraryPreset) => {
    lastSyncedUrlRef.current = { batch: nextBatch, preset: nextPreset }
    setSearchParams((prev) => {
      const copy = new URLSearchParams(prev)
      copy.set('tab', 'library')
      if (nextBatch) copy.set('batch', nextBatch)
      else copy.delete('batch')
      if (nextPreset === 'review_01') copy.set('preset', 'review_01')
      else copy.delete('preset')
      return copy
    }, { replace: true })
  }, [setSearchParams])

  const clearPreviewState = useCallback((invalidateInFlight = true) => {
    if (invalidateInFlight) {
      previewReqSeqRef.current += 1
      previewPageSeqRef.current += 1
      setLoadingPreview(false)
    }
    activePreviewIdRef.current = ''
    setPreviewResult(null)
    setPreviewRows([])
    setPreviewRowsTotal(0)
    setPreviewRowsOffset(0)
    setPreviewStatusFilter('')
    setScopeConfirmed(false)
    setOnlyPlannedHint(false)
  }, [])

  useEffect(() => {
    if (privacyMode) {
      setRevealDraftInputs(false)
      setRevealedIds({})
      setVideoPreviewId('')
      setNoteEditingId('')
      setNoteInput('')
      setManualCodeDrafts({})
    }
  }, [privacyMode])

  const handleErr = useCallback((err: unknown, fallback: string) => {
    if (err instanceof AuthRequiredError) {
      onAuthRequiredRef.current()
      return
    }
    onNoticeRef.current(
      'danger',
      privacyModeRef.current ? `${fallback}（隐私模式已隐藏详情）` : (err instanceof Error ? err.message : fallback),
    )
  }, [])

  // 仅读取本地 SQLite 快照，绝不在挂载、切页或切筛选时扫描磁盘
  const loadGroups = useCallback(async (): Promise<boolean> => {
    const seq = ++loadGroupsSeqRef.current
    const req = {
      view,
      category: categoryFilter,
      dir: dirFilter === 'all' ? '' : dirFilter,
      batch: batchFilter,
      reviewStatus,
      codeStatus,
      preset,
      sampleSeed,
      offset: groupOffset,
    }
    setLoading(true)
    try {
      const res = await api.getPeachLibraryGroups({
        view: req.view,
        category: req.category,
        dir: req.dir,
        batch: req.batch,
        review_status: req.reviewStatus,
        code_status: req.codeStatus,
        preset: req.preset,
        sample_seed: req.sampleSeed,
        offset: req.offset,
        limit: GROUP_PAGE_SIZE,
      })
      const cur = activeQueryRef.current
      if (
        seq !== loadGroupsSeqRef.current
        || cur.view !== req.view
        || cur.category !== req.category
        || cur.dir !== req.dir
        || cur.batch !== req.batch
        || cur.reviewStatus !== req.reviewStatus
        || cur.codeStatus !== req.codeStatus
        || cur.preset !== req.preset
        || cur.sampleSeed !== req.sampleSeed
        || cur.offset !== req.offset
      ) return false

      const prevVersion = snapshotVersionRef.current
      snapshotVersionRef.current = res.version || 0
      draftRevisionRef.current = res.draft?.revision
      if (prevVersion > 0 && res.version > 0 && res.version !== prevVersion) {
        lastSaveErrorRef.current = null
        failedOtherOpsRef.current.clear()
        setFailedOtherOpsCount(0)
        targetDirtyRef.current = false
        sourceDirtyRef.current = false
        folderDirtyRef.current = false
        clearPreviewState()
      }
      setData((prev) => {
        if (inFlightSavesRef.current > 0 && prev?.draft) {
          return { ...res, draft: prev.draft }
        }
        if (targetDirtyRef.current && prev?.draft) {
          return {
            ...res,
            draft: {
              ...res.draft,
              target_choice: {
                ...latestChoiceRef.current,
                source: sourceInputRef.current,
                folder_name: folderInputRef.current,
              },
            },
          }
        }
        return res
      })
      return true
    } catch (err) {
      const cur = activeQueryRef.current
      if (
        seq !== loadGroupsSeqRef.current
        || cur.view !== req.view
        || cur.category !== req.category
        || cur.dir !== req.dir
        || cur.batch !== req.batch
        || cur.reviewStatus !== req.reviewStatus
        || cur.codeStatus !== req.codeStatus
        || cur.preset !== req.preset
        || cur.sampleSeed !== req.sampleSeed
        || cur.offset !== req.offset
      ) return false
      handleErr(err, '读取库内整理清单失败')
      return false
    } finally {
      if (seq === loadGroupsSeqRef.current) {
        setLoading(false)
      }
    }
  }, [batchFilter, categoryFilter, clearPreviewState, codeStatus, dirFilter, groupOffset, handleErr, preset, reviewStatus, sampleSeed, view])

  const loadGroupsRef = useRef<() => Promise<boolean>>(loadGroups)
  loadGroupsRef.current = loadGroups

  useEffect(() => {
    void loadGroups()
  }, [loadGroups, refreshTick])

  useEffect(() => {
    clearPreviewState()
  }, [clearPreviewState, refreshTick, view])

  const loadGroupItems = useCallback(async (groupKey: string, offset = 0) => {
    if (!groupKey) return
    const seq = ++loadItemsSeqRef.current
    const req = {
      view,
      category: categoryFilter,
      dir: dirFilter === 'all' ? '' : dirFilter,
      batch: batchFilter,
      reviewStatus,
      codeStatus,
      preset,
    }
    setLoadingItems(true)
    try {
      const res = await api.getPeachLibraryItems({
        view: req.view,
        category: req.category,
        dir: req.dir,
        batch: req.batch,
        group_key: groupKey,
        review_status: req.reviewStatus,
        code_status: req.codeStatus,
        preset: req.preset,
        offset,
        limit: ITEM_PAGE_SIZE,
      })
      const cur = activeQueryRef.current
      if (
        seq !== loadItemsSeqRef.current
        || expandedGroupRef.current !== groupKey
        || cur.view !== req.view
        || cur.category !== req.category
        || cur.dir !== req.dir
        || cur.batch !== req.batch
        || cur.reviewStatus !== req.reviewStatus
        || cur.codeStatus !== req.codeStatus
        || cur.preset !== req.preset
      ) return
      setGroupItems(res.items)
      setGroupItemsTotal(res.total)
      setGroupItemsOffset(res.offset)
    } catch (err) {
      if (seq !== loadItemsSeqRef.current) return
      handleErr(err, '读取组内影片明细失败')
    } finally {
      if (seq === loadItemsSeqRef.current) {
        setLoadingItems(false)
      }
    }
  }, [batchFilter, categoryFilter, codeStatus, dirFilter, handleErr, preset, reviewStatus, view])

  const loadGroupItemsRef = useRef(loadGroupItems)
  loadGroupItemsRef.current = loadGroupItems

  useEffect(() => {
    if (expandedGroup) {
      void loadGroupItems(expandedGroup, 0)
    }
  }, [expandedGroup, loadGroupItems, refreshTick])

  const draft: PeachLibraryDraft = useMemo(() => {
    return data?.draft || {
      version: 0,
      selected_items: [],
      excluded_items: [],
      item_overrides: {},
      target_choice: EMPTY_TARGET_CHOICE,
      can_undo: false,
    }
  }, [data?.draft])

  useEffect(() => {
    if (inFlightSavesRef.current > 0 || targetDirtyRef.current) return
    const tc = draft.target_choice || EMPTY_TARGET_CHOICE
    latestChoiceRef.current = {
      ...tc,
      source: sourceDirtyRef.current ? sourceInputRef.current : (tc.source || ''),
      folder_name: folderDirtyRef.current ? folderInputRef.current : (tc.folder_name || ''),
    }
    if (!sourceDirtyRef.current) {
      const nextSource = tc.source || ''
      sourceInputRef.current = nextSource
      setSourceInput(nextSource)
    }
    if (!folderDirtyRef.current) {
      const nextFolder = tc.folder_name || ''
      folderInputRef.current = nextFolder
      setFolderInput(nextFolder)
    }
  }, [draft.target_choice])

  const persistDraft = useCallback((
    patch: PeachLibraryDraftPayload,
    options?: { opLabel?: string; preservePreviewRequest?: boolean },
  ): Promise<boolean> => {
    clearPreviewState(!options?.preservePreviewRequest)
    const saveSeq = ++saveSeqRef.current
    const kind: 'target' | 'other' | 'undo' =
      patch.action === 'undo'
        ? 'undo'
        : (patch.target_choice || patch.action === 'clear_target' ? 'target' : 'other')
    const opKey = patch.action === 'select_group'
      ? `select_group:${patch.group_key || ''}`
      : patch.action === 'select_page'
        ? 'select_page'
        : patch.action === 'select_filtered'
          ? 'select_filtered'
          : patch.action === 'clear_selection'
            ? 'clear_selection'
            : patch.action === 'clear_hidden_selection'
              ? 'clear_hidden_selection'
              : patch.action === 'set_decision'
              ? `set_decision:${patch.decision || 'reopen'}`
              : patch.excluded_items !== undefined
                ? 'excluded_items'
                : patch.selected_items !== undefined
                  ? 'selected_items'
                  : patch.item_overrides !== undefined
                    ? 'item_overrides'
                    : 'other'
    const opLabel = options?.opLabel || (
      patch.action === 'select_group'
        ? '分组勾选'
        : patch.action === 'select_page'
          ? '本页勾选'
          : patch.action === 'select_filtered'
            ? '筛选结果全选'
            : patch.action === 'clear_selection'
              ? '清空选择'
              : patch.action === 'clear_hidden_selection'
                ? '清空筛选外'
                : patch.action === 'set_decision'
                ? '复查决定'
                : patch.excluded_items !== undefined
                  ? '排除设置'
                  : patch.item_overrides !== undefined
                    ? '单片分类覆盖'
                    : '草稿设置'
    )
    inFlightSavesRef.current += 1
    setSavingDraft(true)
    let resolveResult!: (ok: boolean) => void
    const resultPromise = new Promise<boolean>((resolve) => {
      resolveResult = resolve
    })

    const run = async (): Promise<void> => {
      try {
        const res = await api.savePeachLibraryDraft({
          version: snapshotVersionRef.current || data?.version || draft.version || 0,
          revision: draftRevisionRef.current,
          ...patch,
        })
        if (res.draft) {
          draftRevisionRef.current = res.draft.revision
          const serverChoice = res.draft.target_choice || EMPTY_TARGET_CHOICE
          if (kind === 'undo' || patch.action === 'clear_target') {
            if (saveSeq === saveSeqRef.current) {
              targetDirtyRef.current = false
              sourceDirtyRef.current = false
              folderDirtyRef.current = false
              const nextSource = serverChoice.source || ''
              const nextFolder = serverChoice.folder_name || ''
              sourceInputRef.current = nextSource
              folderInputRef.current = nextFolder
              setSourceInput(nextSource)
              setFolderInput(nextFolder)
              latestChoiceRef.current = { ...serverChoice }
              lastSaveErrorRef.current = null
              if (kind === 'undo') {
                failedOtherOpsRef.current.clear()
                setFailedOtherOpsCount(0)
              }
            }
          } else if (kind === 'target' && patch.target_choice) {
            if ((patch.target_choice.source || '') === sourceInputRef.current) {
              sourceDirtyRef.current = false
            }
            if ((patch.target_choice.folder_name || '') === folderInputRef.current) {
              folderDirtyRef.current = false
            }
            if (saveSeq === saveSeqRef.current) {
              if (!sourceDirtyRef.current && !folderDirtyRef.current) {
                targetDirtyRef.current = false
              }
              latestChoiceRef.current = {
                ...serverChoice,
                source: sourceDirtyRef.current ? sourceInputRef.current : (serverChoice.source || ''),
                folder_name: folderDirtyRef.current ? folderInputRef.current : (serverChoice.folder_name || ''),
              }
              if (lastSaveErrorRef.current?.kind === 'target' && !lastSaveErrorRef.current.isConflict) {
                lastSaveErrorRef.current = null
              }
            }
          } else if (kind === 'other') {
            if (failedOtherOpsRef.current.delete(opKey)) {
              setFailedOtherOpsCount(failedOtherOpsRef.current.size)
            }
            if (
              failedOtherOpsRef.current.size === 0
              && lastSaveErrorRef.current?.kind === 'other'
              && !lastSaveErrorRef.current.isConflict
            ) {
              lastSaveErrorRef.current = null
            }
          }
          if (saveSeq === saveSeqRef.current) {
            setData((prev) => {
              if (!prev) return prev
              const nextDraft = targetDirtyRef.current
                ? {
                    ...res.draft,
                    target_choice: {
                      ...latestChoiceRef.current,
                      source: sourceInputRef.current,
                      folder_name: folderInputRef.current,
                    },
                  }
                : res.draft
              return { ...prev, draft: nextDraft }
            })
          }
          if (inFlightSavesRef.current === 1) {
            void loadGroupsRef.current()
            if (expandedGroupRef.current) {
              void loadGroupItemsRef.current(expandedGroupRef.current, groupItemsOffsetRef.current)
            }
          }
        }
        resolveResult(true)
      } catch (err) {
        const status = (err as { status?: number } | null)?.status
        const msg = err instanceof Error ? err.message : '保存库内整理草稿失败'
        const isConflict = status === 409 || /清单已更新|修订|版本|已过期|conflict/i.test(msg)
        if (kind === 'other' && !isConflict) {
          failedOtherOpsRef.current.set(opKey, { label: opLabel })
          setFailedOtherOpsCount(failedOtherOpsRef.current.size)
        }
        if (kind !== 'undo' || isConflict) {
          lastSaveErrorRef.current = { kind, isConflict, message: msg }
        }
        if (isConflict) {
          onNoticeRef.current('warning', '草稿或清单版本已更新，请点击右上角「检查变化」或刷新后再试')
          void loadGroupsRef.current()
        } else {
          handleErr(err, '保存库内整理草稿失败')
        }
        if (kind === 'other' && inFlightSavesRef.current === 1) {
          void loadGroupsRef.current()
        }
        resolveResult(false)
      } finally {
        inFlightSavesRef.current = Math.max(0, inFlightSavesRef.current - 1)
        setSavingDraft(inFlightSavesRef.current > 0)
      }
    }

    saveChainRef.current = saveChainRef.current.then(run, run)
    return resultPromise
  }, [clearPreviewState, data?.version, draft.version, handleErr])

  const resetPagingAndExpand = () => {
    setGroupOffset(0)
    setExpandedGroup('')
    setGroupItems([])
  }

  const handleOpenReview01 = () => {
    setPreset('review_01')
    setCategoryFilter('01_可刮削影视')
    setReviewStatus('')
    setCodeStatus('')
    setBatchFilter('')
    setDirFilter('all')
    resetPagingAndExpand()
    syncUrlParams('', 'review_01')
  }

  const handleBrowseByDir = () => {
    setPreset('')
    setCategoryFilter('')
    setReviewStatus('')
    setCodeStatus('')
    setBatchFilter('')
    setDirFilter('all')
    setView('dir')
    resetPagingAndExpand()
    syncUrlParams('', '')
  }

  const handleSelectBatch = (batchName: string) => {
    setBatchFilter(batchName)
    setPreset('')
    setCategoryFilter('')
    setReviewStatus('')
    setCodeStatus('')
    setDirFilter('all')
    setView('dir')
    resetPagingAndExpand()
    syncUrlParams(batchName, '')
  }

  const handleScan = async (forceFull: boolean) => {
    setShowMoreMenu(false)
    setConfirmFullScanOpen(false)
    try {
      const started = await api.scanPeachLibrary(forceFull)
      onScanStarted(started.task_id, started.reused)
    } catch (err) {
      handleErr(err, '启动库内清单扫描失败')
    }
  }

  const toggleGroupSelected = (grp: PeachLibraryGroup, selectAllAcrossDirs = false, forceSelected?: boolean) => {
    const nextSelected = forceSelected !== undefined
      ? forceSelected
      : (selectAllAcrossDirs ? true : !grp.selected)
    if (selectAllAcrossDirs) {
      onNoticeRef.current('info', `已请求跨目录选中该组共 ${grp.total_video_count ?? grp.video_count} 部影片（不移动文件）`)
    }
    setData((prev) => {
      if (!prev) return prev
      const nextGroups = prev.groups.map((g) => {
        if (g.group_key !== grp.group_key) return g
        return {
          ...g,
          selected: nextSelected,
          ...(nextSelected ? {} : { partial_selected: false, selected_count: 0 }),
        }
      })
      return { ...prev, groups: nextGroups }
    })
    void persistDraft({
      action: 'select_group',
      group_key: grp.group_key,
      selected: nextSelected,
      view,
      category: categoryFilter,
      dir_filter: selectAllAcrossDirs ? '' : (dirFilter === 'all' ? '' : dirFilter),
      batch_filter: selectAllAcrossDirs ? '' : batchFilter,
      review_status: selectAllAcrossDirs ? '' : reviewStatus,
      code_status: selectAllAcrossDirs ? '' : codeStatus,
      preset: selectAllAcrossDirs ? '' : preset,
    }, { opLabel: privacyMode ? '分组' : (grp.label || grp.group_key) })
  }

  const toggleSingleItemSelected = (item: PeachLibraryItem, nextSelected: boolean) => {
    const curSel = new Set(draft.selected_items || [])
    const curEx = new Set(draft.excluded_items || [])
    if (nextSelected) {
      curSel.add(item.item_id)
      curEx.delete(item.item_id)
    } else {
      curSel.delete(item.item_id)
    }
    void persistDraft({
      selected_items: Array.from(curSel),
      excluded_items: Array.from(curEx),
    }, { opLabel: '单片勾选' })
  }

  const toggleItemExcluded = (item: PeachLibraryItem) => {
    const curSel = new Set(draft.selected_items || [])
    const curEx = new Set(draft.excluded_items || [])
    if (curEx.has(item.item_id)) {
      curEx.delete(item.item_id)
    } else {
      curEx.add(item.item_id)
      curSel.delete(item.item_id)
    }
    void persistDraft({
      selected_items: Array.from(curSel),
      excluded_items: Array.from(curEx),
    }, { opLabel: '排除设置' })
  }

  const handleTogglePageSelection = () => {
    const selectableIds = groupItems.filter((it) => !it.excluded).map((it) => it.item_id)
    if (selectableIds.length === 0) {
      onNoticeRef.current('info', '本页暂无可勾选的影片（已排除项不参与勾选）')
      return
    }
    const allSelected = selectableIds.every((id) => groupItems.find((it) => it.item_id === id)?.selected)
    void persistDraft({
      action: 'select_page',
      item_ids: selectableIds,
      selected: !allSelected,
    }, { opLabel: `本页 ${selectableIds.length} 部` })
  }

  const executeSelectFiltered = () => {
    setConfirmFilteredOpen(false)
    void persistDraft({
      action: 'select_filtered',
      view,
      category: categoryFilter,
      dir_filter: dirFilter === 'all' ? '' : dirFilter,
      batch_filter: batchFilter,
      review_status: reviewStatus,
      code_status: codeStatus,
      preset,
      selected: true,
    }, { opLabel: '筛选结果全选' })
  }

  const handleSetDecision = (itemIds: string[], decision: PeachLibraryDecision, note?: string) => {
    if (itemIds.length === 0) return
    void persistDraft({
      action: 'set_decision',
      item_ids: itemIds,
      decision,
      ...(note !== undefined ? { note } : {}),
    }, {
      opLabel: decision === 'keep' ? '确认留在原处' : decision === 'defer' ? '暂缓' : '重新打开复查',
    })
  }

  const setItemCategoryOverride = (item: PeachLibraryItem, nextCategory: string) => {
    const nextOverrides: Record<string, PeachInboxTargetChoice | null> = {
      ...(draft.item_overrides || {}),
    }
    if (!nextCategory) {
      nextOverrides[item.item_id] = null
    } else {
      const base = item.override || draft.target_choice
      const nextMode: PeachInboxTargetMode =
        nextCategory === '02_素人_社媒'
          ? (base.mode === 'keep_collection' || base.mode === 'direct' || base.mode === 'split_by_account' ? base.mode : 'split_by_account')
          : (base.mode === 'direct' ? 'direct' : 'keep_collection')
      nextOverrides[item.item_id] = {
        category: nextCategory,
        mode: nextMode,
        source: nextCategory === '02_素人_社媒' ? base.source : '',
        subcategory: nextCategory === '03_动漫_3D' ? base.subcategory : '',
        folder_name: base.folder_name || '',
        confirmed: true,
      }
    }
    void persistDraft({ item_overrides: nextOverrides }, { opLabel: '单片分类覆盖' })
  }

  const updateItemScrapableConfirm = async (
    item: PeachLibraryItem,
    patch: { manual_code?: string; confirm_no_code?: boolean },
  ) => {
    const nextOverrides: Record<string, PeachInboxTargetChoice | null> = {
      ...(draft.item_overrides || {}),
    }
    const prevOv = item.override
    const manualCode = patch.manual_code !== undefined
      ? patch.manual_code.trim()
      : (prevOv?.manual_code || '')
    const confirmNoCode = patch.confirm_no_code !== undefined
      ? patch.confirm_no_code
      : (patch.manual_code && patch.manual_code.trim() ? false : Boolean(prevOv?.confirm_no_code))
    nextOverrides[item.item_id] = {
      category: '01_可刮削影视',
      mode: prevOv?.mode === 'direct' ? 'direct' : 'keep_collection',
      source: '',
      subcategory: '',
      folder_name: manualCode || prevOv?.folder_name || '',
      confirmed: true,
      ...(manualCode ? { manual_code: manualCode } : {}),
      ...(confirmNoCode ? { confirm_no_code: true } : {}),
    }
    const ok = await persistDraft({ item_overrides: nextOverrides }, { opLabel: '人工确认番号' })
    if (ok && patch.manual_code !== undefined) {
      setManualCodeDrafts((prev) => {
        const copy = { ...prev }
        delete copy[item.item_id]
        return copy
      })
    }
  }

  const loadPreviewPage = useCallback(async (
    previewId: string,
    offset = 0,
    status: PeachLibraryPreviewStatusFilter = '',
  ) => {
    if (!previewId) return
    const pageSeq = ++previewPageSeqRef.current
    setLoadingPreviewRows(true)
    try {
      const page = await api.getPeachLibraryPreviewItems(previewId, {
        offset,
        limit: PREVIEW_PAGE_SIZE,
        status,
      })
      if (pageSeq !== previewPageSeqRef.current || activePreviewIdRef.current !== previewId) return
      setPreviewRows(page.items)
      setPreviewRowsTotal(page.total)
      setPreviewRowsOffset(page.offset)
      setPreviewStatusFilter(status)
    } catch (err) {
      if (pageSeq !== previewPageSeqRef.current || activePreviewIdRef.current !== previewId) return
      handleErr(err, '读取库内移动预览明细失败')
    } finally {
      if (pageSeq === previewPageSeqRef.current) {
        setLoadingPreviewRows(false)
      }
    }
  }, [handleErr])

  const handlePreview = async (overrideOpts?: {
    exclude_copy?: boolean
    conflict_policy?: PeachInboxConflictPolicy
    allow_conflicts?: boolean
    preserveTrigger?: boolean
  }) => {
    const curExcludedSet = new Set(draft.excluded_items || [])
    const curActiveSelected = (draft.selected_items || []).filter((id) => !curExcludedSet.has(id))
    const curOverrides = draft.item_overrides || {}
    const curAllOverridden = curActiveSelected.length > 0
      && curActiveSelected.length >= counts.selected
      && curActiveSelected.every((id) => Boolean(curOverrides[id]?.category))
    const curCat = latestChoiceRef.current.category || ''
    const curNeedsConfirm = (!curCat || Boolean(draft.needs_target_confirm)) && !curAllOverridden
    if (counts.selected === 0) {
      onNoticeRef.current('warning', '请先勾选要调整的分组或影片后再预览')
      return
    }
    if (curNeedsConfirm) {
      onNoticeRef.current('warning', '请先选择并确认目标去向，或为全部已选影片设置单片覆盖后再预览')
      return
    }
    const previewSeq = ++previewReqSeqRef.current
    const reqView = view
    const reqConflictPolicy = overrideOpts?.conflict_policy ?? conflictPolicy
    const reqAllowConflicts = overrideOpts?.allow_conflicts ?? allowConflicts
    const reqExcludeCopy = overrideOpts?.exclude_copy ?? excludeCopy
    if (!overrideOpts?.preserveTrigger) {
      const activeEl = document.activeElement instanceof HTMLElement && document.activeElement !== document.body
        ? document.activeElement
        : null
      previewTriggerRef.current = showTargetSheet && mobileTargetBtnRef.current
        ? mobileTargetBtnRef.current
        : activeEl
    }
    activePreviewIdRef.current = ''
    setLoadingPreview(true)
    setShowTargetSheet(false)
    setScopeConfirmed(false)
    setOnlyPlannedHint(false)
    try {
      await saveChainRef.current
      if (previewSeq !== previewReqSeqRef.current) return
      const pendingErr = lastSaveErrorRef.current
      if (pendingErr?.isConflict) {
        clearPreviewState(false)
        onNoticeRef.current('warning', '草稿或清单版本已更新，请点击右上角「检查变化」刷新后再预览')
        return
      }
      if (pendingErr?.kind === 'other' || failedOtherOpsRef.current.size > 0) {
        clearPreviewState(false)
        const failedLabels = Array.from(failedOtherOpsRef.current.values()).map((it) => it.label)
        const detail = !privacyModeRef.current && failedLabels.length > 0
          ? `（${failedLabels.join('、')}）`
          : (failedLabels.length > 0 ? `（共 ${failedLabels.length} 项）` : '')
        void loadGroupsRef.current()
        onNoticeRef.current('warning', `仍有未保存成功的选区或设置变更${detail}，已刷新实际勾选范围，请核对或重试后再预览`)
        return
      }
      const curSource = sourceInputRef.current
      const curFolder = folderInputRef.current
      const latest = latestChoiceRef.current
      if (
        (latest.category || curSource || curFolder)
        && (
          targetDirtyRef.current
          || sourceDirtyRef.current
          || folderDirtyRef.current
          || pendingErr?.kind === 'target'
          || curSource !== (latest.source || '')
          || curFolder !== (latest.folder_name || '')
        )
      ) {
        const merged: PeachInboxTargetChoice = {
          ...latest,
          source: curSource,
          folder_name: curFolder,
        }
        targetDirtyRef.current = true
        latestChoiceRef.current = merged
        const ok = await persistDraft({ target_choice: merged }, { preservePreviewRequest: true })
        if (!ok || previewSeq !== previewReqSeqRef.current) {
          if (previewSeq === previewReqSeqRef.current) clearPreviewState(false)
          return
        }
      }
      const res = await api.previewPeachLibrary({
        view: reqView,
        conflict_policy: reqConflictPolicy,
        allow_conflicts: reqAllowConflicts,
        exclude_copy: reqExcludeCopy,
        version: snapshotVersionRef.current || data?.version || draft.version || 0,
        revision: draftRevisionRef.current,
      })
      if (previewSeq !== previewReqSeqRef.current) return
      if (res.needs_target_confirm) {
        clearPreviewState(false)
        onNoticeRef.current('warning', res.notice || '请先确认本批目标去向后再预览移动')
        void loadGroupsRef.current()
        return
      }
      const normalized: PeachLibraryPreviewSummary = {
        ...res,
        conflict_policy: res.conflict_policy ?? reqConflictPolicy,
        allow_conflicts: res.allow_conflicts ?? reqAllowConflicts,
        exclude_copy: res.exclude_copy ?? reqExcludeCopy,
      }
      activePreviewIdRef.current = normalized.preview_id
      setScopeConfirmed(false)
      setPreviewResult(normalized)
      setPreviewRows(normalized.items.slice(0, PREVIEW_PAGE_SIZE))
      setPreviewRowsTotal(normalized.total_items ?? normalized.video_count)
      setPreviewRowsOffset(0)
      setPreviewStatusFilter('')
      void loadPreviewPage(normalized.preview_id, 0, '')
    } catch (err) {
      if (previewSeq !== previewReqSeqRef.current) return
      clearPreviewState(false)
      const status = (err as { status?: number } | null)?.status
      if (status === 409) {
        onNoticeRef.current('warning', '清单或草稿版本已更新，请核对最新选区后再重新预览')
        void loadGroupsRef.current()
      } else {
        handleErr(err, '生成库内移动预览失败')
      }
    } finally {
      if (previewSeq === previewReqSeqRef.current) {
        setLoadingPreview(false)
      }
    }
  }

  const handleExcludeAndRepreview = async (itemId: string) => {
    const nextExcluded = new Set(draft.excluded_items || [])
    nextExcluded.add(itemId)
    const ok = await persistDraft({ excluded_items: Array.from(nextExcluded) }, { opLabel: '排除并重预览' })
    if (!ok) return
    await handlePreview({ preserveTrigger: true })
  }

  const handleExecute = async () => {
    if (loadingPreview || executing) return
    if (!previewResult || !previewResult.execution_enabled) return
    if (activePreviewIdRef.current !== previewResult.preview_id) {
      onNoticeRef.current('warning', '预览正在更新或已失效，请等待新预览生成后再确认')
      return
    }
    const planned = previewResult.planned_video_count ?? 0
    if (planned <= 0) return
    if (previewResult.requires_scope_confirm && !scopeConfirmed) {
      onNoticeRef.current('warning', '请先勾选「我已核对涉及批次与移动数量」后再确认移动')
      scopeConfirmRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
      return
    }
    setExecuting(true)
    try {
      const res = await api.executePeachLibrary({
        preview_id: previewResult.preview_id,
        confirm_scope: previewResult.requires_scope_confirm ? true : undefined,
        background: true,
      })
      clearPreviewState()
      if (res.task_id && (!res.already_executed || res.reused)) {
        if (onExecuteStarted) {
          onExecuteStarted(res.task_id, Boolean(res.reused))
        } else {
          onScanStarted(res.task_id, Boolean(res.reused), 'library-execute')
        }
      } else if (res.already_executed) {
        onNoticeRef.current('info', res.error || '该预览批次已执行完成，已刷新当前列表')
        void loadGroupsRef.current()
      }
    } catch (err) {
      clearPreviewState()
      const status = (err as { status?: number } | null)?.status
      if (status === 409) {
        onNoticeRef.current('warning', '预览已过期或草稿/文件发生变动，请重新生成预览后再执行')
      } else {
        handleErr(err, '启动库内整理执行失败')
      }
      void loadGroupsRef.current()
    } finally {
      setExecuting(false)
    }
  }

  const updateChoice = (patch: Partial<PeachInboxTargetChoice>) => {
    const base: PeachInboxTargetChoice = {
      ...latestChoiceRef.current,
      source: sourceInputRef.current,
      folder_name: folderInputRef.current,
    }
    const nextCategory = patch.category ?? base.category
    let nextMode: PeachInboxTargetMode | '' = patch.mode ?? base.mode
    if (!nextCategory) {
      nextMode = ''
    } else if (nextCategory === '02_素人_社媒') {
      if (!nextMode) nextMode = 'split_by_account'
    } else if (!nextMode || nextMode === 'split_by_account') {
      nextMode = 'keep_collection'
    }
    const explicitConfirm = patch.confirmed === true || (patch.category !== undefined && Boolean(nextCategory))
    const nextConfirmed = nextCategory
      ? (explicitConfirm ? true : (patch.confirmed !== undefined ? patch.confirmed : Boolean((base.confirmed ?? true) && !draft.needs_target_confirm)))
      : false
    const next: PeachInboxTargetChoice = {
      ...base,
      ...patch,
      category: nextCategory,
      mode: nextMode,
      confirmed: nextConfirmed,
    }
    targetDirtyRef.current = true
    latestChoiceRef.current = next
    setData((prev) => (prev ? {
      ...prev,
      draft: {
        ...prev.draft,
        target_choice: next,
        ...(explicitConfirm ? { needs_target_confirm: false } : {}),
      },
    } : prev))
    void persistDraft({ target_choice: next })
  }

  const canShowMedia = (itemId: string) => !privacyMode || Boolean(revealedIds[itemId])
  const revealItem = (itemId: string) => setRevealedIds((prev) => ({ ...prev, [itemId]: true }))

  const counts = data?.counts || {
    total: 0,
    in_01: 0,
    in_02: 0,
    in_03: 0,
    suspicious_01: 0,
    manual_other_01: 0,
    unverified_01: 0,
    conflict: 0,
    selected: 0,
    hidden_selected: 0,
    excluded: 0,
    deferred: 0,
    kept: 0,
    pending: 0,
  }
  const groups: PeachLibraryGroup[] = data?.groups || []
  const batches: PeachLibraryBatch[] = data?.batches || []
  const totalGroups = data?.total_groups ?? groups.length
  const stats = data?.stats || {}
  const hasSnapshot = Boolean(data && data.version > 0)

  const targetCategory = draft.target_choice?.category || ''
  const needsTargetConfirm = !targetCategory || Boolean(draft.needs_target_confirm)
  const supportedModes = modeOptionsForCategory(targetCategory)
  const excludedIdSet = useMemo(() => new Set(draft.excluded_items || []), [draft.excluded_items])
  const activeSelectedIds = useMemo(
    () => (draft.selected_items || []).filter((id) => !excludedIdSet.has(id)),
    [draft.selected_items, excludedIdSet],
  )
  const selectedOverriddenCount = useMemo(
    () => activeSelectedIds.filter((id) => Boolean(draft.item_overrides?.[id]?.category)).length,
    [activeSelectedIds, draft.item_overrides],
  )
  const allSelectedOverridden = activeSelectedIds.length > 0
    && activeSelectedIds.length >= counts.selected
    && selectedOverriddenCount === activeSelectedIds.length
  const missingTarget = needsTargetConfirm && !allSelectedOverridden
  const previewDisabledReason = busy
    ? '当前有后台任务正在运行'
    : loadingPreview
      ? '正在生成预览…'
      : savingDraft
        ? '正在保存草稿…'
        : failedOtherOpsCount > 0
          ? '存在未保存成功的选区或设置变更，请先刷新确认实际选区'
          : counts.selected === 0
            ? '请先勾选左侧分组或影片'
            : missingTarget
              ? (targetCategory ? '请先确认沿用上次去向，或为全部已选影片设置单片覆盖' : '请先选择目标分类，或为全部已选影片设置单片覆盖')
              : ''

  const activeDirNode = dirFilter === 'all'
    ? null
    : (data?.dir_tree || []).find((d) => d.key === dirFilter) || null

  const loadedGroupsSelectableSum = useMemo(
    () => groups.reduce((acc, g) => acc + (g.selectable_count ?? g.video_count), 0),
    [groups],
  )
  const hasExactFilteredCount = totalGroups <= groups.length && groupOffset === 0
  const estimatedFilteredCount = hasExactFilteredCount
    ? loadedGroupsSelectableSum
    : (preset === 'review_01' && !batchFilter && dirFilter === 'all' && !reviewStatus && !codeStatus
        ? counts.suspicious_01
        : (reviewStatus === 'suspicious_01' ? counts.suspicious_01 : counts.total))
  const spansMultipleBatches = !batchFilter && batches.length > 1
  const needFilteredConfirm = estimatedFilteredCount > LARGE_SELECTION_THRESHOLD || spansMultipleBatches || !hasExactFilteredCount

  const pageSelectableIds = useMemo(
    () => groupItems.filter((it) => !it.excluded).map((it) => it.item_id),
    [groupItems],
  )
  const pageAllSelected = pageSelectableIds.length > 0
    && pageSelectableIds.every((id) => groupItems.find((it) => it.item_id === id)?.selected)
  const pageSelectedIds = useMemo(
    () => groupItems.filter((it) => it.selected && !it.excluded).map((it) => it.item_id),
    [groupItems],
  )

  const selectedGroupsWithSuspicious01 = useMemo(
    () => groups.filter((g) => (g.selected || g.partial_selected) && g.suspicious_01_count > 0),
    [groups],
  )
  const showNoCode01Reminder = targetCategory === '01_可刮削影视' && counts.selected > 0 && (
    selectedGroupsWithSuspicious01.length > 0
    || preset === 'review_01'
    || reviewStatus === 'suspicious_01'
    || codeStatus === 'none'
    || groupItems.some((it) => it.selected && it.code_status !== 'reliable' && it.code_status !== 'manual')
  )

  const hasLegacyBatch = batches.some((b) => b.origin === 'inbox_legacy')
  const hasLaterChangedBatch = batches.some((b) => b.has_later_changes)

  const handleClickSelectFiltered = () => {
    if (needFilteredConfirm) {
      setConfirmFilteredOpen(true)
      return
    }
    executeSelectFiltered()
  }

  const renderCluesSummary = (item: PeachLibraryItem) => {
    const srcParts: string[] = []
    if (item.platform_hint) srcParts.push(`平台: ${item.platform_hint}`)
    if (item.channel_folder) srcParts.push(`渠道: ${item.channel_folder}`)
    if (item.source_name) srcParts.push(`来源: ${item.source_name}`)
    if (item.source_tag) srcParts.push(`标签: ${item.source_tag}`)
    if (item.extra_hint) srcParts.push(item.extra_hint)

    const codeMeta = codeStatusMeta(item.code_status)
    const platCand = item.clues?.platform_candidate || ''
    const formatClue = (val?: string | string[]): string => {
      if (Array.isArray(val)) return val.map((v) => String(v || '').trim()).filter(Boolean).join('/')
      return String(val || '').trim()
    }
    const clueDetails: string[] = []
    const fnClue = formatClue(item.clues?.filename)
    const dirClue = formatClue(item.clues?.dir)
    const nfoClue = formatClue(item.clues?.nfo)
    const capClue = formatClue(item.clues?.caption)
    const histClue = formatClue(item.clues?.history)
    if (fnClue) clueDetails.push(`文件名(${fnClue})`)
    if (dirClue) clueDetails.push(`目录(${dirClue})`)
    if (nfoClue) clueDetails.push(`NFO(${nfoClue})`)
    if (capClue) clueDetails.push(`正文(${capClue})`)
    if (histClue) clueDetails.push(`历史(${histClue})`)

    return (
      <div className="lib-clues-grid">
        <div className="lib-clue-cell">
          <span className="lib-clue-cell__label">来源信息</span>
          <span>
            {privacyMode
              ? MASK_TEXT
              : (srcParts.length > 0 ? srcParts.join(' · ') : '暂无明确来源信息')}
          </span>
        </div>

        <div className="lib-clue-cell">
          <span className="lib-clue-cell__label">番号依据</span>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <span className={codeMeta.className} style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
              {codeMeta.label}
            </span>
            {item.detected_code && (
              <span className="mono">{privacyMode ? MASK_TEXT : item.detected_code}</span>
            )}
            {item.manual_override && (
              <span className="badge badge--retrying" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                人工指定
              </span>
            )}
          </div>
        </div>

        <div className="lib-clue-cell">
          <span className="lib-clue-cell__label">平台线索（不自动决定分类）</span>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            {platCand ? (
              <span className="badge badge--planned" style={{ height: 22, padding: '0 8px', fontSize: 11 }} title="仅作线索提示，不会自动改判大类">
                线索: {privacyMode ? MASK_TEXT : platCand}
              </span>
            ) : (
              <span className="muted">无特定平台线索</span>
            )}
            {!privacyMode && clueDetails.length > 0 && (
              <span className="muted" style={{ fontSize: 11.5 }}>{clueDetails.join(' · ')}</span>
            )}
          </div>
        </div>

        <div className="lib-clue-cell">
          <span className="lib-clue-cell__label">原批次</span>
          <div style={{ display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap' }}>
            {item.source_batches.length === 0 ? (
              <span className="muted">无历史批次记录（可从当前目录核对）</span>
            ) : (
              item.source_batches.map((sb, idx) => (
                <span
                  key={`${sb.batch_name}-${idx}`}
                  className={batchOriginBadgeClass(sb.origin)}
                  style={{ height: 22, padding: '0 8px', fontSize: 11 }}
                  title={privacyMode ? undefined : (sb.original_rel || sb.orig_path || sb.batch_name)}
                >
                  {sb.origin_label} · {safeBatchName(sb.batch_name, privacyMode)}
                  {sb.in_04 ? ' (原04)' : ''}
                </span>
              ))
            )}
          </div>
        </div>
      </div>
    )
  }

  const renderTargetControls = () => (
    <>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
        <span style={{ fontWeight: 700, fontSize: 16 }}>整理到（准备草稿）</span>
        <span className="badge badge--success">已选 {counts.selected} 部</span>
      </div>

      <div className="lib-readonly-note">
        <b>先预览，再执行：</b>
        确认移动前不会修改或删除任何文件；同名文件默认跳过，执行后可在「操作记录」整批回滚。
      </div>

      {needsTargetConfirm && !allSelectedOverridden && (
        <div className="lib-warn-callout" role="status" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={{ fontWeight: 600 }}>请选择去向</div>
          {targetCategory ? (
            <>
              <div style={{ fontSize: 12.5 }}>
                上次选择：<b>{categoryShortLabel(targetCategory)}</b>（执行前请重新确认）
              </div>
              <button
                type="button"
                className="btn btn--sm"
                style={{ alignSelf: 'flex-start', borderColor: 'var(--warning-border)', color: 'var(--warning)', background: 'var(--surface)' }}
                disabled={savingDraft}
                onClick={() => updateChoice({ confirmed: true })}
              >
                <Icon name="check-circle" size={14} />
                确认沿用此去向
              </button>
            </>
          ) : (
            <div style={{ fontSize: 12.5 }}>默认不预选社媒，请按抽样证据明确选择目标大类，或为已选影片逐片覆盖。</div>
          )}
        </div>
      )}

      {allSelectedOverridden && !targetCategory && (
        <div className="card" style={{ padding: '8px 10px', fontSize: 12.5, background: 'var(--primary-soft)', borderColor: 'var(--primary)' }}>
          当前已选 {counts.selected} 部均已设置单片覆盖，可直接点击下方预览调整。
        </div>
      )}

      <div className="inbox-cat-list" role="radiogroup" aria-label="目标分类">
        {CATEGORY_OPTIONS.map((c) => {
          const isActive = targetCategory === c.key
          return (
            <button
              key={c.key}
              type="button"
              role="radio"
              aria-checked={isActive}
              className={isActive ? 'inbox-cat-card is-active' : 'inbox-cat-card'}
              onClick={() => updateChoice({ category: c.key, confirmed: true })}
            >
              <Icon name={c.icon} size={16} />
              <span>{c.label}</span>
              <span className="inbox-cat-card__radio" aria-hidden="true" />
            </button>
          )
        })}
      </div>

      {showNoCode01Reminder && (
        <div className="lib-warn-callout" role="alert">
          含无可靠番号项，预览默认留在原处（不会批量套用示例番号，可在展开明细中逐片填写编号或勾选「确认无番号仍归入 01」）。
        </div>
      )}

      <label style={{ display: 'flex', flexDirection: 'column', gap: 5, fontSize: 13 }}>
        <span className="muted">子目录规则</span>
        <select
          className="field"
          disabled={!targetCategory}
          value={targetCategory && supportedModes.some((m) => m.key === draft.target_choice.mode) ? draft.target_choice.mode : (targetCategory ? supportedModes[0].key : '')}
          onChange={(e) => updateChoice({ mode: e.target.value as PeachInboxTargetMode })}
        >
          {!targetCategory && <option value="">请先选择目标分类</option>}
          {supportedModes.map((m) => (
            <option key={m.key} value={m.key}>{m.label}</option>
          ))}
        </select>
      </label>

      {targetCategory === '03_动漫_3D' && (
        <label style={{ display: 'flex', flexDirection: 'column', gap: 5, fontSize: 13 }}>
          <span className="muted">动漫子类（可选）</span>
          <select
            className="field"
            value={draft.target_choice.subcategory}
            onChange={(e) => updateChoice({ subcategory: e.target.value })}
          >
            {ANIME_SUBCATEGORIES.map((sc) => (
              <option key={sc || '__none'} value={sc}>{sc || '不指定子类'}</option>
            ))}
          </select>
        </label>
      )}

      <div style={{ padding: 10, borderRadius: 10, background: 'var(--surface-2)', fontSize: 12.5, display: 'flex', flexDirection: 'column', gap: 4 }}>
        <span className="muted">目标路径示例（实际路径以预览为准）</span>
        <PathText
          value={exampleTargetPath({ ...draft.target_choice, source: sourceInput, folder_name: folderInput })}
          privacyMode={privacyMode}
        />
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <button
          type="button"
          className="btn btn--ghost btn--sm"
          style={{ justifyContent: 'space-between', padding: '0 4px' }}
          aria-expanded={showMoreOptions}
          onClick={() => setShowMoreOptions((v) => !v)}
        >
          <span>更多选项（来源/合集名/重名策略）</span>
          <Icon name="chevron-down" size={14} style={{ transform: showMoreOptions ? 'rotate(180deg)' : undefined }} />
        </button>

        {showMoreOptions && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10, padding: 10, borderRadius: 10, border: '1px solid var(--line-soft)', background: 'var(--bg)' }}>
            {privacyMode && (
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                style={{ alignSelf: 'flex-end' }}
                onClick={() => setRevealDraftInputs((v) => !v)}
              >
                {revealDraftInputs ? '隐藏输入' : '显示输入'}
              </button>
            )}

            {targetCategory === '02_素人_社媒' && (
              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12.5 }}>
                <span className="muted">来源/平台目录（例如 糖心 / x / tg）</span>
                <input
                  className="field"
                  type={privacyMode && !revealDraftInputs ? 'password' : 'text'}
                  placeholder="留空则按每片真实线索建议"
                  value={sourceInput}
                  onChange={(e) => {
                    const val = e.target.value
                    sourceDirtyRef.current = true
                    targetDirtyRef.current = true
                    sourceInputRef.current = val
                    setSourceInput(val)
                    clearPreviewState()
                  }}
                  onBlur={() => {
                    if (sourceInputRef.current !== (latestChoiceRef.current.source || '')) {
                      updateChoice({ source: sourceInputRef.current })
                    } else {
                      sourceDirtyRef.current = false
                    }
                  }}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.nativeEvent.isComposing && sourceInputRef.current !== (latestChoiceRef.current.source || '')) {
                      updateChoice({ source: sourceInputRef.current })
                    }
                  }}
                />
              </label>
            )}

            <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12.5 }}>
              <span className="muted">合集名 / 目标目录名（留空保留原层级）</span>
              <input
                className="field"
                type={privacyMode && !revealDraftInputs ? 'password' : 'text'}
                placeholder="填写则准备合并到该目录名"
                value={folderInput}
                onChange={(e) => {
                  const val = e.target.value
                  folderDirtyRef.current = true
                  targetDirtyRef.current = true
                  folderInputRef.current = val
                  setFolderInput(val)
                  clearPreviewState()
                }}
                onBlur={() => {
                  if (folderInputRef.current !== (latestChoiceRef.current.folder_name || '')) {
                    updateChoice({ folder_name: folderInputRef.current })
                  } else {
                    folderDirtyRef.current = false
                  }
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.nativeEvent.isComposing && folderInputRef.current !== (latestChoiceRef.current.folder_name || '')) {
                    updateChoice({ folder_name: folderInputRef.current })
                  }
                }}
              />
            </label>

            <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12.5 }}>
              <span className="muted">目标同名文件处理</span>
              <select
                className="field"
                value={conflictPolicy}
                onChange={(e) => {
                  setConflictPolicy(e.target.value as PeachInboxConflictPolicy)
                  clearPreviewState()
                }}
              >
                <option value="skip">整组跳过（默认，不覆盖）</option>
                <option value="rename">整组改名保留</option>
              </select>
            </label>

            <label className="check-line" style={{ fontSize: 12.5 }}>
              <input
                type="checkbox"
                className="rowcheck"
                checked={allowConflicts}
                onChange={(e) => {
                  setAllowConflicts(e.target.checked)
                  clearPreviewState()
                }}
              />
              一并处理冲突项（不移动共用配套文件）
            </label>

            <label className="check-line" style={{ fontSize: 12.5 }}>
              <input
                type="checkbox"
                className="rowcheck"
                checked={excludeCopy}
                onChange={(e) => {
                  setExcludeCopy(e.target.checked)
                  clearPreviewState()
                }}
              />
              排除跨卷复制项（仅同卷快速移动）
            </label>
          </div>
        )}
      </div>

      <div style={{ fontSize: 12.5, color: 'var(--text-muted)' }}>
        同名文件默认跳过，保留原文件。
      </div>

      <button
        type="button"
        className="btn btn--primary"
        style={{ width: '100%', justifyContent: 'center' }}
        disabled={Boolean(previewDisabledReason)}
        aria-busy={savingDraft || loadingPreview}
        title={previewDisabledReason || undefined}
        onClick={() => void handlePreview()}
      >
        {loadingPreview ? '生成预览中…' : `预览调整 ${counts.selected} 部`}
        {!loadingPreview && <Icon name="arrow-right" size={15} />}
      </button>

      {previewDisabledReason && !loadingPreview && (
        <div className="muted" style={{ fontSize: 12 }}>
          {previewDisabledReason}
        </div>
      )}

      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
        <button
          type="button"
          className="btn btn--ghost btn--sm"
          disabled={savingDraft || !targetCategory}
          onClick={() => void persistDraft({ action: 'clear_target' })}
        >
          清空去向
        </button>
        <button
          type="button"
          className="btn btn--ghost btn--sm"
          disabled={savingDraft || !draft.can_undo}
          onClick={() => void persistDraft({ action: 'undo' })}
        >
          <Icon name="rotate-ccw" size={13} />
          撤销上次选择
        </button>
      </div>
    </>
  )

  return (
    <div className="inbox-shell">
      {/* 精简头部 */}
      <div className="inbox-head">
        <div>
          <h1 className="inbox-head__title">库内整理</h1>
          <div className="inbox-head__meta">
            <span className="num">{counts.total}</span> 部（01: <span className="num">{counts.in_01}</span> / 02: <span className="num">{counts.in_02}</span> / 03: <span className="num">{counts.in_03}</span>）
            · {formatTime(data?.updated_at)}
            {' · '}
            <span className="badge badge--planned" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>预览后执行 · P0-B</span>
          </div>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', position: 'relative' }}>
          <button
            type="button"
            className="btn btn--sm"
            disabled={busy}
            onClick={() => void handleScan(false)}
          >
            <Icon name={hasSnapshot ? 'refresh' : 'scan'} size={14} />
            {hasSnapshot ? '检查变化' : '建立库内清单'}
          </button>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            aria-expanded={showMoreMenu}
            onClick={() => setShowMoreMenu((v) => !v)}
          >
            更多
            <Icon name="chevron-down" size={13} />
          </button>
          {showMoreMenu && (
            <div
              className="card"
              style={{
                position: 'absolute',
                top: '100%',
                right: 0,
                marginTop: 6,
                zIndex: 50,
                padding: 8,
                minWidth: 184,
                display: 'flex',
                flexDirection: 'column',
                gap: 4,
                boxShadow: 'var(--shadow-md)',
              }}
            >
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                style={{ justifyContent: 'flex-start' }}
                disabled={busy}
                onClick={() => {
                  setSampleSeed((s) => s + 1)
                  setShowMoreMenu(false)
                }}
              >
                <Icon name="refresh" size={14} /> 换一组样本图
              </button>
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                style={{ justifyContent: 'flex-start' }}
                disabled={!hasSnapshot}
                onClick={() => {
                  setShowScanDetail((v) => !v)
                  setShowMoreMenu(false)
                }}
              >
                <Icon name="activity" size={14} /> {showScanDetail ? '隐藏扫描详情' : '查看扫描详情'}
              </button>
              {hasSnapshot && (
                <button
                  type="button"
                  className="btn btn--ghost btn--sm"
                  style={{ justifyContent: 'flex-start', color: 'var(--warning)' }}
                  disabled={busy}
                  onClick={() => {
                    setShowMoreMenu(false)
                    setConfirmFullScanOpen(true)
                  }}
                >
                  <Icon name="scan" size={14} /> 全量重扫（较慢）
                </button>
              )}
            </div>
          )}
        </div>
      </div>

      {/* 最近一次库内整理执行结果提示卡 */}
      {lastExecuteResult && (() => {
        const res = lastExecuteResult.result || {}
        const undoLogName = String(res.undo_log_name || res.batch_name || res.log_name || '')
        const okCount = Number(res.succeeded_groups ?? res.succeeded_videos ?? res.moved_videos ?? 0)
        const movedFiles = Number(res.moved ?? 0)
        const skipCount = Number(res.skipped_groups ?? res.skipped_videos ?? res.skipped ?? 0)
        const failCount = Number(res.failed_groups ?? res.failed_videos ?? res.failed ?? 0)
        const errList = Array.isArray(res.errors) ? res.errors : []
        const hasWarn = Boolean(res.stopped_early) || failCount > 0
        return (
          <section
            className="card"
            role="status"
            style={{
              padding: '12px 14px',
              borderColor: hasWarn ? 'var(--warning-border)' : 'var(--success)',
              background: hasWarn ? 'var(--warning-soft)' : 'var(--success-soft)',
              display: 'flex',
              flexDirection: 'column',
              gap: 8,
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
              <div style={{ fontWeight: 600, fontSize: 14, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <Icon name="check-circle" size={16} />
                <span>库内整理执行完成</span>
                {res.stopped_early && <span className="badge badge--retrying">已安全停止</span>}
                {undoLogName && (
                  <span className="mono muted" style={{ fontSize: 12, fontWeight: 400 }}>
                    回滚日志：{safeBatchName(undoLogName, privacyMode)}
                  </span>
                )}
              </div>
              {onDismissExecuteResult && (
                <button type="button" className="btn btn--ghost btn--sm" onClick={onDismissExecuteResult} aria-label="关闭执行结果">
                  <Icon name="x" size={14} />
                </button>
              )}
            </div>
            <div style={{ fontSize: 13 }}>
              成功 <b className="num">{okCount}</b> 组{movedFiles > 0 ? `（${movedFiles} 个文件）` : ''} · 跳过 <b className="num">{skipCount}</b> 组 · 失败 <b className="num">{failCount}</b> 组
              {errList.length > 0 && (
                <span style={{ color: 'var(--danger)', marginLeft: 8 }}>
                  {privacyMode ? `（含 ${errList.length} 条错误，隐私模式已隐藏详情）` : `（${String(errList[0])}）`}
                </span>
              )}
            </div>
            {onNavigateTab && (
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <button type="button" className="btn btn--primary btn--sm" onClick={() => onNavigateTab('maintenance')}>
                  <Icon name="external" size={14} />
                  到 Peach 更新媒体库 / 馆藏核对
                </button>
                <button type="button" className="btn btn--sm" onClick={() => onNavigateTab('undo')}>
                  <Icon name="history" size={14} />
                  查看操作记录
                </button>
              </div>
            )}
          </section>
        )
      })()}

      {/* 一键入口横幅 */}
      {hasSnapshot && (
        <section className="card lib-entry-banner" aria-label="复查快捷入口">
          <div className="lib-entry-banner__copy">
            <div className="lib-entry-banner__title">
              优先复查手动归入 01 的无可靠番号影片
            </div>
            <div className="lib-entry-banner__meta">
              命中 <b className="num">{counts.suspicious_01}</b> 部
              {' · '}其他人工 01 <b className="num">{counts.manual_other_01}</b> 部
              {' · '}无法核实 01 <b className="num">{counts.unverified_01}</b> 部
              {' · '}筛选仅用于抽样复查，不会自动把任何影片判为社媒
            </div>
          </div>
          <div className="lib-entry-banner__actions">
            <button
              type="button"
              className={preset === 'review_01' ? 'btn btn--primary btn--sm' : 'btn btn--primary btn--sm'}
              onClick={handleOpenReview01}
            >
              <Icon name="scan" size={14} />
              复查手动归入 01 的影片
            </button>
            <button
              type="button"
              className={preset === '' && !batchFilter && view === 'dir' ? 'btn btn--sm' : 'btn btn--sm'}
              onClick={handleBrowseByDir}
            >
              <Icon name="folder" size={14} />
              按目录浏览
            </button>
          </div>
        </section>
      )}

      {failedOtherOpsCount > 0 && (
        <div
          className="card"
          style={{
            padding: '10px 14px',
            fontSize: 13,
            borderColor: 'var(--danger)',
            background: 'var(--danger-soft)',
            color: 'var(--danger)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 10,
            flexWrap: 'wrap',
          }}
        >
          <span>
            有 {failedOtherOpsCount} 项勾选或复查决定保存失败
            {!privacyMode && failedOtherOpsRef.current.size > 0
              ? `：${Array.from(failedOtherOpsRef.current.values()).map((it) => it.label).join('、')}`
              : ''}
            。请刷新核对服务端实际选区后再继续。
          </span>
          <button
            type="button"
            className="btn btn--sm"
            disabled={reloadingSelection}
            onClick={() => {
              void (async () => {
                setReloadingSelection(true)
                try {
                  await saveChainRef.current
                  const ok = await loadGroupsRef.current()
                  if (!ok) {
                    onNoticeRef.current('warning', '刷新实际选区失败，请稍后重试')
                    return
                  }
                  failedOtherOpsRef.current.clear()
                  setFailedOtherOpsCount(0)
                  if (lastSaveErrorRef.current?.kind === 'other' && !lastSaveErrorRef.current.isConflict) {
                    lastSaveErrorRef.current = null
                  }
                  onNoticeRef.current('info', '已按服务端实际草稿刷新')
                } finally {
                  setReloadingSelection(false)
                }
              })()
            }}
          >
            {reloadingSelection ? '刷新中…' : '刷新并确认实际选区'}
          </button>
        </div>
      )}

      {showScanDetail && hasSnapshot && (
        <div className="card muted" style={{ padding: '10px 14px', fontSize: 12.5, display: 'flex', flexWrap: 'wrap', gap: '6px 16px' }}>
          <span>扫描范围：<code className="mono">01 / 02 / 03</code></span>
          <span>目录 <b className="num">{stats.scanned_dirs ?? 0}</b></span>
          <span>复用缓存 <b className="num">{stats.reused_items ?? 0}</b></span>
          <span>重读 NFO <b className="num">{stats.nfo_parsed ?? 0}</b></span>
          <span>NFO 缓存命中 <b className="num">{stats.nfo_cache_hits ?? 0}</b></span>
          <span>读取视频内容哈希 <b className="num">0 B</b></span>
        </div>
      )}

      {/* 历史批次核对汇总抽屉 */}
      {hasSnapshot && (
        <section className="card lib-batch-card" aria-label="历史批次核对汇总">
          <button
            type="button"
            className="lib-batch-card__head"
            aria-expanded={showBatches}
            onClick={() => setShowBatches((v) => !v)}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <Icon name="history" size={15} />
              <span style={{ fontWeight: 600, fontSize: 14 }}>历史批次核对</span>
              <span className="num muted" style={{ fontSize: 12.5 }}>共 {batches.length} 批</span>
              {hasLegacyBatch && <span className="badge badge--conflict" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>含历史待核实批次</span>}
              {hasLaterChangedBatch && <span className="badge badge--retrying" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>含后续变更</span>}
              {batchFilter && (
                <span className="badge badge--downloading" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                  当前筛选：{safeBatchName(batchFilter, privacyMode)}
                </span>
              )}
            </div>
            <span className="muted" style={{ fontSize: 12.5, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              {showBatches ? '收起' : '展开核对表'}
              <Icon name="chevron-down" size={14} style={{ transform: showBatches ? 'rotate(180deg)' : undefined }} />
            </span>
          </button>

          {showBatches && (
            <div className="lib-batch-table-wrap">
              {batches.length === 0 ? (
                <div className="muted" style={{ padding: 14, fontSize: 13 }}>未检测到历史批次记录，仍可按目录直接核对。</div>
              ) : (
                <table className="tbl">
                  <thead>
                    <tr>
                      <th>批次（点击筛选）</th>
                      <th>来源标签</th>
                      <th>总数</th>
                      <th>已核实</th>
                      <th>仍在01(无可靠番号人工)</th>
                      <th>后续再移</th>
                      <th>已回滚</th>
                      <th>同名替换</th>
                      <th>丢失</th>
                      <th>未完成</th>
                    </tr>
                  </thead>
                  <tbody>
                    {batches.map((b) => {
                      const active = batchFilter === b.batch_name
                      return (
                        <tr
                          key={b.batch_name}
                          className={active ? 'lib-batch-row is-active' : 'lib-batch-row'}
                          onClick={() => handleSelectBatch(active ? '' : b.batch_name)}
                          title={b.origin === 'inbox_legacy' ? '历史待核实：缺少完整来源标记，不能直接认定为待整理误操作' : undefined}
                        >
                          <td className="mono" style={{ fontSize: 12.5 }}>
                            <div>{safeBatchName(b.batch_name, privacyMode)}</div>
                            {!b.csv_has_identity && (
                              <span className="faint" style={{ fontSize: 11 }}>仅路径记录（无文件身份）</span>
                            )}
                          </td>
                          <td>
                            <span className={batchOriginBadgeClass(b.origin)}>
                              {b.origin_label}
                            </span>
                            {b.origin === 'inbox_legacy' && (
                              <div className="muted" style={{ fontSize: 11, marginTop: 2 }}>需人工核对来源</div>
                            )}
                          </td>
                          <td className="num">{b.total_videos}</td>
                          <td className="num">{b.verified_count}</td>
                          <td className="num" style={b.in_01_no_code_manual_count > 0 ? { color: 'var(--warning)', fontWeight: 700 } : undefined}>
                            {b.in_01_no_code_manual_count}
                          </td>
                          <td className="num">
                            {b.moved_later_count}
                            {b.has_later_changes && (
                              <div className="badge badge--conflict" style={{ height: 20, padding: '0 6px', fontSize: 10, marginTop: 2 }}>
                                有后续变更
                              </div>
                            )}
                          </td>
                          <td className="num">{b.reverted_count}</td>
                          <td className="num">{b.replaced_count}</td>
                          <td className="num">{b.missing_count}</td>
                          <td className="num">{b.incomplete_count}</td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              )}
            </div>
          )}
        </section>
      )}

      {/* 筛选栏 */}
      <div className="inbox-filterbar">
        <button type="button" className={reviewStatus === '' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => { setReviewStatus(''); resetPagingAndExpand() }}>
          全部 <span className="num">{counts.total}</span>
        </button>
        <button type="button" className={reviewStatus === 'pending' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => { setReviewStatus('pending'); resetPagingAndExpand() }}>
          待复查 <span className="num">{counts.pending}</span>
        </button>
        <button type="button" className={reviewStatus === 'suspicious_01' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => { setReviewStatus('suspicious_01'); resetPagingAndExpand() }}>
          疑点01 <span className="num">{counts.suspicious_01}</span>
        </button>
        {counts.conflict > 0 && (
          <button type="button" className={reviewStatus === 'conflict' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => { setReviewStatus('conflict'); resetPagingAndExpand() }}>
            冲突 <span className="num">{counts.conflict}</span>
          </button>
        )}
        <button type="button" className={reviewStatus === 'selected' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => { setReviewStatus('selected'); resetPagingAndExpand() }}>
          已选 <span className="num">{counts.selected}</span>
        </button>
        {counts.kept > 0 && (
          <button type="button" className={reviewStatus === 'keep' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => { setReviewStatus('keep'); resetPagingAndExpand() }}>
            留原处 <span className="num">{counts.kept}</span>
          </button>
        )}
        {counts.deferred > 0 && (
          <button type="button" className={reviewStatus === 'defer' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => { setReviewStatus('defer'); resetPagingAndExpand() }}>
            暂缓 <span className="num">{counts.deferred}</span>
          </button>
        )}
        {counts.excluded > 0 && (
          <button type="button" className={reviewStatus === 'excluded' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => { setReviewStatus('excluded'); resetPagingAndExpand() }}>
            已排除 <span className="num">{counts.excluded}</span>
          </button>
        )}

        <div style={{ flex: 1, minWidth: 8 }} />

        <select
          className="field"
          aria-label="按大类筛选"
          style={{ width: 'auto', minWidth: 112, height: 34 }}
          value={categoryFilter}
          onChange={(e) => {
            setCategoryFilter(e.target.value)
            resetPagingAndExpand()
          }}
        >
          <option value="">全部大类</option>
          {CATEGORY_OPTIONS.map((c) => (
            <option key={c.key} value={c.key}>{c.label}</option>
          ))}
        </select>

        <select
          className="field"
          aria-label="按番号状态筛选"
          style={{ width: 'auto', minWidth: 120, height: 34 }}
          value={codeStatus}
          onChange={(e) => {
            setCodeStatus(e.target.value as PeachLibraryCodeStatus | '')
            resetPagingAndExpand()
          }}
        >
          {CODE_STATUS_OPTIONS.map((opt) => (
            <option key={opt.key || '__all'} value={opt.key}>{opt.label}</option>
          ))}
        </select>

        <select
          className="field"
          aria-label="分组方式"
          style={{ width: 'auto', minWidth: 112, height: 34 }}
          value={view}
          onChange={(e) => {
            setView(e.target.value as PeachLibraryView)
            resetPagingAndExpand()
          }}
        >
          {VIEW_TABS.map((vt) => (
            <option key={vt.key} value={vt.key}>{vt.label}</option>
          ))}
        </select>

        <button
          type="button"
          className={dirFilter !== 'all' ? 'btn btn--sm btn--primary' : 'btn btn--sm'}
          onClick={() => setShowDirDrawer(true)}
        >
          <Icon name="folder" size={14} />
          {activeDirNode
            ? (privacyMode && !activeDirNode.is_loose ? '已筛目录' : activeDirNode.label)
            : '目录筛选'}
        </button>
      </div>

      {/* 激活筛选标签与明确范围选择栏 */}
      {hasSnapshot && (
        <div className="lib-scope-bar">
          <div className="lib-chip-row">
            {preset === 'review_01' && (
              <span className="lib-filter-chip">
                复查手动归入 01（无可靠番号）
                <button
                  type="button"
                  aria-label="取消复查筛选"
                  onClick={() => {
                    setPreset('')
                    resetPagingAndExpand()
                    syncUrlParams(batchFilter, '')
                  }}
                >
                  <Icon name="x" size={12} />
                </button>
              </span>
            )}
            {batchFilter && (
              <span className="lib-filter-chip">
                批次：{safeBatchName(batchFilter, privacyMode)}
                <button
                  type="button"
                  aria-label="清除批次筛选"
                  onClick={() => {
                    setBatchFilter('')
                    resetPagingAndExpand()
                    syncUrlParams('', preset)
                  }}
                >
                  <Icon name="x" size={12} />
                </button>
              </span>
            )}
            {dirFilter !== 'all' && (
              <span className="lib-filter-chip">
                目录：{privacyMode && !activeDirNode?.is_loose ? MASK_TEXT : (activeDirNode?.label || dirFilter)}
                <button
                  type="button"
                  aria-label="清除目录筛选"
                  onClick={() => {
                    setDirFilter('all')
                    resetPagingAndExpand()
                  }}
                >
                  <Icon name="x" size={12} />
                </button>
              </span>
            )}
            {counts.hidden_selected > 0 && (
              <span className="badge badge--conflict" style={{ gap: 8 }}>
                筛选外已选 {counts.hidden_selected} 部
                <button
                  type="button"
                  style={{ border: 'none', background: 'transparent', color: 'inherit', fontWeight: 700, cursor: 'pointer', padding: 0, textDecoration: 'underline' }}
                  disabled={savingDraft}
                  onClick={() => void persistDraft({
                    action: 'clear_hidden_selection',
                    category: categoryFilter,
                    dir_filter: dirFilter === 'all' ? '' : dirFilter,
                    batch_filter: batchFilter,
                    review_status: reviewStatus,
                    code_status: codeStatus,
                    preset,
                  })}
                >
                  清空筛选外
                </button>
              </span>
            )}
          </div>

          <div style={{ flex: 1, minWidth: 8 }} />

          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn--sm"
              disabled={savingDraft || groups.length === 0}
              onClick={handleClickSelectFiltered}
            >
              筛选结果 {hasExactFilteredCount ? `${estimatedFilteredCount} 部` : `${totalGroups} 组`}
            </button>
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              disabled={savingDraft || (counts.selected === 0 && counts.hidden_selected === 0)}
              onClick={() => void persistDraft({ action: 'clear_selection' })}
            >
              清空选择
            </button>
          </div>
        </div>
      )}

      {/* 主体两栏：分组样图流 + 右侧目标面板（<900px 降为单列 + 底部面板） */}
      <div className="inbox-layout">
        <section className="inbox-list" aria-label="库内整理分组列表">
          {!hasSnapshot && !loading && (
            <div className="card" style={{ padding: 28, textAlign: 'center', display: 'flex', flexDirection: 'column', gap: 10, alignItems: 'center' }}>
              <Icon name="grid" size={28} />
              <div style={{ fontWeight: 600, fontSize: 15 }}>尚未建立库内清单</div>
              <div className="muted" style={{ fontSize: 13 }}>
                点击「建立库内清单」只读扫描 01 / 02 / 03 并关联历史批次（不会修改或移动任何文件）。
              </div>
              <button type="button" className="btn btn--primary btn--sm" disabled={busy} onClick={() => void handleScan(false)}>
                <Icon name="scan" size={14} /> 建立库内清单
              </button>
            </div>
          )}

          {loading && <div className="card muted" style={{ padding: 20 }}>正在读取本地库内快照…</div>}

          {hasSnapshot && groups.length === 0 && !loading && (
            <div className="card muted" style={{ padding: 20, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
              <span>{counts.total === 0 ? '库内 01～03 目录暂无已索引视频。' : '当前筛选条件下没有匹配的分组。'}</span>
              {(dirFilter !== 'all' || reviewStatus !== '' || categoryFilter !== '' || batchFilter !== '' || codeStatus !== '' || preset !== '') && (
                <button
                  type="button"
                  className="btn btn--sm"
                  onClick={handleBrowseByDir}
                >
                  清空筛选
                </button>
              )}
            </div>
          )}

          {groups.map((grp) => {
            const isExp = expandedGroup === grp.group_key
            const catEntries = Object.entries(grp.category_counts || {}).filter(([, n]) => n > 0)
            return (
              <article
                key={grp.group_key}
                className={grp.selected ? 'card inbox-group-card is-selected' : 'card inbox-group-card'}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <input
                    type="checkbox"
                    className="rowcheck"
                    checked={grp.selected}
                    onChange={(e) => toggleGroupSelected(grp, false, e.target.checked)}
                    aria-label={privacyMode ? '勾选分组' : `勾选分组 ${grp.label}`}
                  />
                  <span style={{ fontWeight: 600, fontSize: 15, overflowWrap: 'anywhere' }}>
                    {privacyMode ? MASK_TEXT : grp.label}
                  </span>
                  <span className="num muted" style={{ fontSize: 13 }}>
                    {grp.video_count} 部
                  </span>
                  {catEntries.map(([cat, cnt]) => (
                    <span key={cat} className="badge badge--queued" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                      {categoryTinyLabel(cat)}:{cnt}
                    </span>
                  ))}
                  {grp.suspicious_01_count > 0 && (
                    <span className="badge badge--retrying" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                      疑点01 {grp.suspicious_01_count}
                    </span>
                  )}
                  {grp.conflict_count > 0 && (
                    <span className="badge badge--conflict" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                      冲突 {grp.conflict_count}
                    </span>
                  )}
                  {grp.kept_count > 0 && (
                    <span className="badge badge--success" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                      留原处 {grp.kept_count}
                    </span>
                  )}
                  {grp.deferred_count > 0 && (
                    <span className="badge badge--queued" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                      暂缓 {grp.deferred_count}
                    </span>
                  )}
                  {grp.excluded_count > 0 && (
                    <span className="badge badge--skipped" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                      排除 {grp.excluded_count}
                    </span>
                  )}
                  {(grp.partial_selected || (!grp.selected && (grp.selected_count || 0) > 0)) && (
                    <span className="badge badge--planned" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                      已选 {grp.selected_count}/{grp.selectable_count ?? grp.video_count}
                    </span>
                  )}
                  <div style={{ flex: 1 }} />
                  <button
                    type="button"
                    className="btn btn--ghost btn--sm"
                    disabled={savingDraft}
                    onClick={() => toggleGroupSelected(grp, false, !grp.selected)}
                  >
                    {grp.selected ? `取消本组` : `本组 ${grp.selectable_count ?? grp.video_count} 部`}
                  </button>
                  {(grp.total_video_count ?? grp.video_count) > grp.video_count && (
                    <button
                      type="button"
                      className="btn btn--ghost btn--sm"
                      disabled={savingDraft}
                      onClick={() => toggleGroupSelected(grp, true, true)}
                      title="该组跨越多个目录，点击将选中全部目录中的该组成员"
                    >
                      跨目录 {grp.total_video_count} 部
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn--ghost btn--sm"
                    onClick={() => {
                      if (isExp) {
                        setExpandedGroup('')
                        setGroupItems([])
                      } else {
                        setExpandedGroup(grp.group_key)
                      }
                    }}
                  >
                    {isExp ? '收起' : '展开'}
                    <Icon name="chevron-down" size={14} style={{ transform: isExp ? 'rotate(180deg)' : undefined }} />
                  </button>
                </div>

                {/* 样图条：隐私模式绝不发起图片请求，点击揭示后按需加载 */}
                <div className="inbox-group-card__thumbs">
                  {grp.sample_ids.map((sid) => {
                    const show = canShowMedia(sid)
                    const retryToken = thumbFailed[sid] || 0
                    const isFailed = retryToken < 0
                    const imgSlot = (sampleSeed + Math.abs(retryToken)) % 3
                    return (
                      <div
                        key={sid}
                        className="inbox-thumb"
                        onClick={() => {
                          if (!show) {
                            revealItem(sid)
                            return
                          }
                          if (isFailed) {
                            setThumbFailed((prev) => ({ ...prev, [sid]: Math.abs(retryToken) + 1 }))
                            return
                          }
                          setVideoPreviewId(sid)
                        }}
                        title={!show ? '隐私模式：点击加载样图' : isFailed ? '点击重试加载缩略图' : '点击预览视频'}
                      >
                        {!show ? (
                          <span className="muted" style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 4 }}>
                            <Icon name="eye-off" size={14} /> 点击揭示
                          </span>
                        ) : isFailed ? (
                          <span className="muted" style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 4 }}>
                            <Icon name="retry" size={13} /> 重试
                          </span>
                        ) : (
                          <img
                            src={`${api.peachLibraryThumbnailUrl(sid, imgSlot)}&r=${retryToken}`}
                            alt="视频样图"
                            loading="lazy"
                            onError={() => setThumbFailed((prev) => ({ ...prev, [sid]: -(Math.abs(prev[sid] || 0) + 1) }))}
                          />
                        )}
                      </div>
                    )
                  })}
                </div>

                {/* 线索与分组摘要 */}
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', fontSize: 12.5 }}>
                  <span className="muted">
                    {privacyMode ? '来源线索已隐藏' : (grp.clues_summary?.length ? grp.clues_summary.join(' · ') : (grp.reason || '按规则聚合'))}
                  </span>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                    {grp.platform_candidates?.map((pc) => (
                      <span key={pc} className="badge badge--planned" style={{ height: 22, padding: '0 8px', fontSize: 11 }} title="平台线索，不自动决定分类">
                        线索: {privacyMode ? MASK_TEXT : pc}
                      </span>
                    ))}
                    <span className="faint" style={{ fontSize: 12 }}>
                      {grp.dirs?.length || 0} 目录 · 配套 {grp.companion_count}
                    </span>
                  </div>
                </div>

                {/* 展开组内明细 */}
                {isExp && (
                  <div style={{ borderTop: '1px solid var(--line-soft)', paddingTop: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <div className="muted" style={{ fontSize: 12, display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
                      <span>「确认留在原处」「暂缓」「排除」均<b>不移动文件</b></span>
                      {!privacyMode && grp.top_tags?.length > 0 && <span>· 标签：{grp.top_tags.join(' / ')}</span>}
                      <div style={{ flex: 1 }} />
                      <button
                        type="button"
                        className="btn btn--sm"
                        disabled={savingDraft || pageSelectableIds.length === 0}
                        onClick={handleTogglePageSelection}
                      >
                        {pageAllSelected ? `取消本页 ${pageSelectableIds.length} 部` : `本页 ${pageSelectableIds.length} 部`}
                      </button>
                      {pageSelectedIds.length > 0 && (
                        <>
                          <button
                            type="button"
                            className="btn btn--sm"
                            disabled={savingDraft}
                            onClick={() => handleSetDecision(pageSelectedIds, 'keep')}
                          >
                            留原处（{pageSelectedIds.length}）
                          </button>
                          <button
                            type="button"
                            className="btn btn--sm"
                            disabled={savingDraft}
                            onClick={() => handleSetDecision(pageSelectedIds, 'defer')}
                          >
                            暂缓（{pageSelectedIds.length}）
                          </button>
                        </>
                      )}
                    </div>

                    {grp.notes?.length > 0 && (
                      <div style={{ fontSize: 12.5, color: 'var(--warning)' }}>
                        {privacyMode ? '存在需人工确认的线索差异' : grp.notes.join('；')}
                      </div>
                    )}

                    {loadingItems && <div className="muted" style={{ fontSize: 13 }}>加载组内明细…</div>}
                    {!loadingItems && groupItems.map((it) => {
                      const isEditingNote = noteEditingId === it.item_id
                      return (
                        <div
                          key={it.item_id}
                          className={it.excluded || it.review_decision ? 'lib-item-row is-muted' : 'lib-item-row'}
                        >
                          <div className="lib-item-row__top">
                            <input
                              type="checkbox"
                              className="rowcheck"
                              style={{ marginTop: 3 }}
                              checked={it.selected}
                              disabled={savingDraft}
                              aria-label={privacyMode ? '勾选影片' : `勾选 ${it.filename}`}
                              onChange={(e) => toggleSingleItemSelected(it, e.target.checked)}
                            />
                            <div style={{ flex: '1 1 200px', minWidth: 0 }}>
                              <PathText value={it.filename} privacyMode={privacyMode} />
                              <div className="muted" style={{ fontSize: 12, marginTop: 2, overflowWrap: 'anywhere' }}>
                                <span className="badge badge--queued" style={{ height: 20, padding: '0 6px', fontSize: 10.5, marginRight: 6 }}>
                                  {categoryTinyLabel(it.category)}
                                </span>
                                <span className="num">{formatSize(it.size)}</span>
                                {it.companions.length > 0 && <> · 配套 {it.companions.length}</>}
                                {it.shared_companions.length > 0 && <> · 共用配套 {it.shared_companions.length}</>}
                                {' · '}
                                <PathText value={it.parent_rel} privacyMode={privacyMode} />
                              </div>
                            </div>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap' }}>
                              {it.is_suspicious_01 && (
                                <span className="badge badge--retrying" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>疑点01</span>
                              )}
                              {it.is_conflict && (
                                <span className="badge badge--conflict" style={{ height: 22, padding: '0 8px', fontSize: 11 }} title={privacyMode ? undefined : it.conflict_reason}>冲突</span>
                              )}
                              {it.review_decision && (
                                <span className={it.review_decision === 'keep' ? 'badge badge--success' : 'badge badge--queued'} style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                                  {reviewDecisionLabel(it.review_decision)}
                                </span>
                              )}
                              {it.excluded && (
                                <span className="badge badge--skipped" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>已排除</span>
                              )}
                              {it.override && (
                                <span className="badge badge--planned" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                                  覆盖→{categoryTinyLabel(it.override.category)}
                                </span>
                              )}
                            </div>
                          </div>

                          {/* 分开展示：来源、番号依据、平台线索、原批次 */}
                          {renderCluesSummary(it)}

                          {it.review_note && !isEditingNote && (
                            <div className="muted" style={{ fontSize: 12 }}>
                              备注：{privacyMode ? MASK_TEXT : it.review_note}
                            </div>
                          )}

                          {isEditingNote && (
                            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                              <input
                                className="field"
                                style={{ flex: '1 1 200px', height: 34 }}
                                type={privacyMode ? 'password' : 'text'}
                                placeholder="填写复查备注（不移动文件）"
                                value={noteInput}
                                onChange={(e) => setNoteInput(e.target.value)}
                              />
                              <button
                                type="button"
                                className="btn btn--primary btn--sm"
                                disabled={savingDraft}
                                onClick={() => {
                                  handleSetDecision([it.item_id], it.review_decision, noteInput)
                                  setNoteEditingId('')
                                  setNoteInput('')
                                }}
                              >
                                保存备注
                              </button>
                              <button
                                type="button"
                                className="btn btn--ghost btn--sm"
                                onClick={() => {
                                  setNoteEditingId('')
                                  setNoteInput('')
                                }}
                              >
                                取消
                              </button>
                            </div>
                          )}

                          <div className="lib-item-row__actions">
                            <select
                              className="field"
                              value={it.override?.category || ''}
                              disabled={savingDraft}
                              onChange={(e) => setItemCategoryOverride(it, e.target.value)}
                              aria-label="单片去向草稿覆盖"
                              style={{ width: 'auto', minWidth: 112, height: 32, fontSize: 12, padding: '0 26px 0 8px' }}
                            >
                              <option value="">默认去向</option>
                              {CATEGORY_OPTIONS.map((c) => (
                                <option key={c.key} value={c.key}>{c.label}</option>
                              ))}
                            </select>

                            <button
                              type="button"
                              className="btn btn--ghost btn--sm"
                              onClick={() => {
                                if (privacyMode) revealItem(it.item_id)
                                setVideoPreviewId(it.item_id)
                              }}
                            >
                              <Icon name="play" size={13} /> 播放
                            </button>

                            {it.review_decision !== 'keep' ? (
                              <button
                                type="button"
                                className="btn btn--sm"
                                disabled={savingDraft}
                                onClick={() => handleSetDecision([it.item_id], 'keep')}
                              >
                                确认留在原处
                              </button>
                            ) : (
                              <button
                                type="button"
                                className="btn btn--ghost btn--sm"
                                disabled={savingDraft}
                                onClick={() => handleSetDecision([it.item_id], '')}
                              >
                                重新打开复查
                              </button>
                            )}

                            {it.review_decision !== 'defer' ? (
                              <button
                                type="button"
                                className="btn btn--sm"
                                disabled={savingDraft}
                                onClick={() => handleSetDecision([it.item_id], 'defer')}
                              >
                                暂缓
                              </button>
                            ) : (
                              <button
                                type="button"
                                className="btn btn--ghost btn--sm"
                                disabled={savingDraft}
                                onClick={() => handleSetDecision([it.item_id], '')}
                              >
                                重新打开复查
                              </button>
                            )}

                            <button
                              type="button"
                              className={it.excluded ? 'btn btn--primary btn--sm' : 'btn btn--ghost btn--sm'}
                              disabled={savingDraft}
                              onClick={() => toggleItemExcluded(it)}
                            >
                              {it.excluded ? '取消排除' : '排除'}
                            </button>

                            <button
                              type="button"
                              className="btn btn--ghost btn--sm"
                              onClick={() => {
                                setNoteEditingId(it.item_id)
                                setNoteInput(privacyMode ? '' : (it.review_note || ''))
                              }}
                            >
                              <Icon name="edit" size={13} /> 备注
                            </button>
                          </div>

                          {it.code_status !== 'reliable' && (it.override?.category === '01_可刮削影视' || (!it.override && draft.target_choice.category === '01_可刮削影视')) && (
                            <div
                              style={{
                                display: 'flex',
                                alignItems: 'center',
                                gap: 8,
                                flexWrap: 'wrap',
                                paddingTop: 6,
                                marginTop: 2,
                                borderTop: '1px dashed var(--line-soft)',
                                fontSize: 12,
                              }}
                            >
                              <span style={{ color: 'var(--warning)', fontWeight: 500 }}>
                                {it.override?.manual_code
                                  ? (privacyMode ? '已人工确认番号' : `已人工确认番号：${it.override.manual_code}`)
                                  : it.override?.confirm_no_code
                                    ? '已确认无番号仍归入 01'
                                    : '无可靠番号，归入 01 需逐片确认：'}
                              </span>
                              <input
                                className="field mono"
                                type={privacyMode && !revealDraftInputs ? 'password' : 'text'}
                                autoComplete="off"
                                placeholder="填写番号，如 MIDA-849"
                                aria-label="填写番号"
                                value={manualCodeDrafts[it.item_id] ?? (it.override?.manual_code || '')}
                                onChange={(e) => {
                                  const val = e.target.value
                                  setManualCodeDrafts((prev) => ({ ...prev, [it.item_id]: val }))
                                }}
                                style={{ width: 170, height: 30, fontSize: 12, padding: '0 8px' }}
                              />
                              {privacyMode && (
                                <button
                                  type="button"
                                  className="btn btn--ghost btn--sm"
                                  style={{ height: 30, padding: '0 8px', fontSize: 11.5 }}
                                  onClick={() => setRevealDraftInputs((v) => !v)}
                                >
                                  {revealDraftInputs ? '隐藏' : '显示'}
                                </button>
                              )}
                              <button
                                type="button"
                                className="btn btn--sm"
                                disabled={savingDraft || !(manualCodeDrafts[it.item_id] ?? (it.override?.manual_code || '')).trim()}
                                onClick={() => {
                                  const codeVal = (manualCodeDrafts[it.item_id] ?? (it.override?.manual_code || '')).trim()
                                  void updateItemScrapableConfirm(it, { manual_code: codeVal })
                                }}
                              >
                                确认番号
                              </button>
                              <label className="check-line" style={{ fontSize: 12 }}>
                                <input
                                  type="checkbox"
                                  className="rowcheck"
                                  disabled={savingDraft}
                                  checked={Boolean(it.override?.confirm_no_code)}
                                  onChange={(e) => void updateItemScrapableConfirm(it, { confirm_no_code: e.target.checked })}
                                />
                                确认无番号仍归入 01
                              </label>
                            </div>
                          )}
                        </div>
                      )
                    })}

                    {groupItemsTotal > ITEM_PAGE_SIZE && (
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', paddingTop: 4, flexWrap: 'wrap', gap: 8 }}>
                        <span className="muted num" style={{ fontSize: 12.5 }}>
                          共 {groupItemsTotal} 项 · 当前 {groupItemsOffset + 1}–{Math.min(groupItemsOffset + ITEM_PAGE_SIZE, groupItemsTotal)}
                        </span>
                        <div style={{ display: 'flex', gap: 6 }}>
                          <button type="button" className="btn btn--sm" disabled={groupItemsOffset <= 0} onClick={() => void loadGroupItems(grp.group_key, Math.max(0, groupItemsOffset - ITEM_PAGE_SIZE))}>上一页</button>
                          <button type="button" className="btn btn--sm" disabled={groupItemsOffset + ITEM_PAGE_SIZE >= groupItemsTotal} onClick={() => void loadGroupItems(grp.group_key, groupItemsOffset + ITEM_PAGE_SIZE)}>下一页</button>
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </article>
            )
          })}

          {hasSnapshot && totalGroups > GROUP_PAGE_SIZE && (
            <div className="card" style={{ padding: '10px 14px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
              <span className="muted num" style={{ fontSize: 12.5 }}>
                共 {totalGroups} 组 · 当前 {groupOffset + 1}–{Math.min(groupOffset + GROUP_PAGE_SIZE, totalGroups)}
              </span>
              <div style={{ display: 'flex', gap: 6 }}>
                <button
                  type="button"
                  className="btn btn--sm"
                  disabled={loading || groupOffset <= 0}
                  onClick={() => {
                    setGroupOffset((o) => Math.max(0, o - GROUP_PAGE_SIZE))
                    setExpandedGroup('')
                    setGroupItems([])
                  }}
                >
                  上一页
                </button>
                <button
                  type="button"
                  className="btn btn--sm"
                  disabled={loading || groupOffset + GROUP_PAGE_SIZE >= totalGroups}
                  onClick={() => {
                    setGroupOffset((o) => o + GROUP_PAGE_SIZE)
                    setExpandedGroup('')
                    setGroupItems([])
                  }}
                >
                  下一页
                </button>
              </div>
            </div>
          )}
        </section>

        {/* 桌面右侧固定目标面板 */}
        <aside className="card inbox-target-panel" aria-label="目标去向草稿设置">
          {renderTargetControls()}
        </aside>
      </div>

      {/* 手机端精简底栏 */}
      <div className="inbox-mobile-bar">
        <div style={{ minWidth: 0 }}>
          <div style={{ fontWeight: 700, fontSize: 14 }}>
            已选 <span className="num">{counts.selected}</span> 部
            {counts.hidden_selected > 0 && (
              <span className="badge badge--conflict" style={{ marginLeft: 6, height: 20, padding: '0 6px', fontSize: 10.5 }}>
                筛选外 {counts.hidden_selected}
              </span>
            )}
          </div>
          <div className="muted" style={{ fontSize: 12 }}>
            {targetCategory
              ? `${categoryShortLabel(targetCategory)} · 可预览调整`
              : (allSelectedOverridden ? '已逐片覆盖 · 可预览' : '请选择去向')}
          </div>
        </div>
        <button
          ref={mobileTargetBtnRef}
          type="button"
          className="btn btn--primary"
          onClick={() => setShowTargetSheet(true)}
        >
          调整去向 <Icon name="arrow-right" size={15} />
        </button>
      </div>

      {/* 手机端目标选择底部抽屉 */}
      <ConfirmDialog
        open={showTargetSheet}
        variant="sheet"
        title="调整去向与预览"
        onClose={() => setShowTargetSheet(false)}
        returnFocusRef={mobileTargetBtnRef}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {renderTargetControls()}
        </div>
      </ConfirmDialog>

      {/* 原目录树筛选抽屉 */}
      <ConfirmDialog
        open={showDirDrawer}
        title="按当前目录筛选"
        subtitle="筛选只影响当前查看范围，不会清空已选草稿。"
        maxWidth={480}
        onClose={() => setShowDirDrawer(false)}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <button
            type="button"
            className={dirFilter === 'all' ? 'btn btn--primary' : 'btn'}
            style={{ justifyContent: 'space-between' }}
            onClick={() => {
              setDirFilter('all')
              resetPagingAndExpand()
              setShowDirDrawer(false)
            }}
          >
            <span>全部目录</span>
            <span className="num">{counts.total}</span>
          </button>
          {(data?.dir_tree || []).map((d) => (
            <button
              key={d.key}
              type="button"
              className={dirFilter === d.key ? 'btn btn--primary' : 'btn'}
              style={{ justifyContent: 'space-between', gap: 10 }}
              onClick={() => {
                setDirFilter(d.key)
                resetPagingAndExpand()
                setShowDirDrawer(false)
              }}
            >
              <span className="path-wrap" style={{ textAlign: 'left', fontSize: 13 }}>
                <span className="badge badge--queued" style={{ height: 20, padding: '0 6px', fontSize: 10.5, marginRight: 6 }}>
                  {categoryTinyLabel(d.category)}
                </span>
                {privacyMode && !d.is_loose ? MASK_TEXT : d.label}
              </span>
              <span className="num">{d.count}</span>
            </button>
          ))}
        </div>
      </ConfirmDialog>

      {/* 筛选结果跨页/跨批次确认弹层 */}
      <ConfirmDialog
        open={confirmFilteredOpen}
        title="确认选中全部筛选结果"
        subtitle="仅写入只读草稿选区，不会移动或删除任何文件。"
        maxWidth={480}
        onClose={() => setConfirmFilteredOpen(false)}
        footer={
          <>
            <span className="muted" style={{ fontSize: 12 }}>可在选区栏随时点击「清空选择」</span>
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="btn btn--sm" onClick={() => setConfirmFilteredOpen(false)}>取消</button>
              <button type="button" className="btn btn--primary btn--sm" disabled={savingDraft} onClick={executeSelectFiltered}>
                确认选中筛选结果
              </button>
            </div>
          </>
        }
      >
        <div style={{ fontSize: 13, display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div>
            预计范围：
            <b>
              {hasExactFilteredCount ? `共 ${estimatedFilteredCount} 部` : `共 ${totalGroups} 个分组`}
            </b>
            {estimatedFilteredCount > LARGE_SELECTION_THRESHOLD && (
              <span className="badge badge--conflict" style={{ marginLeft: 8, height: 22, padding: '0 8px', fontSize: 11 }}>
                超过 {LARGE_SELECTION_THRESHOLD} 部
              </span>
            )}
            {spansMultipleBatches && (
              <span className="badge badge--retrying" style={{ marginLeft: 8, height: 22, padding: '0 8px', fontSize: 11 }}>
                可能跨越多个历史批次
              </span>
            )}
          </div>
          <div className="muted" style={{ fontSize: 12.5 }}>
            当前筛选：
            {preset === 'review_01' ? '复查手动归入 01（无可靠番号） · ' : ''}
            {categoryFilter ? `${categoryShortLabel(categoryFilter)} · ` : '全部大类 · '}
            {batchFilter ? `批次 ${safeBatchName(batchFilter, privacyMode)} · ` : '未限定批次 · '}
            {reviewStatus || '全部状态'}
            {codeStatus ? ` · 番号：${CODE_STATUS_OPTIONS.find((o) => o.key === codeStatus)?.label || codeStatus}` : ''}
          </div>
        </div>
      </ConfirmDialog>

      {/* 全量重扫确认弹层 */}
      <ConfirmDialog
        open={confirmFullScanOpen}
        title="确认全量重扫 01 / 02 / 03"
        subtitle="将重新核对目录下所有文件与配套信息（仍不计算视频内容哈希），在数千至一万部文件上耗时可能较长。"
        maxWidth={440}
        onClose={() => setConfirmFullScanOpen(false)}
        footer={
          <>
            <span />
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="btn btn--sm" onClick={() => setConfirmFullScanOpen(false)}>取消</button>
              <button type="button" className="btn btn--primary btn--sm" onClick={() => void handleScan(true)}>开始全量重扫</button>
            </div>
          </>
        }
      >
        <div className="muted" style={{ fontSize: 13 }}>
          日常建议优先使用「检查变化」（增量扫描，复用未变更文件的缓存结果）。
        </div>
      </ConfirmDialog>

      {/* 移动预览确认弹窗（分页全量 + 目标分组 + 范围二次确认） */}
      <ConfirmDialog
        open={Boolean(previewResult)}
        title={`确认移动 ${previewResult?.planned_video_count ?? 0} 部视频`}
        subtitle={
          previewResult
            ? (() => {
                const breakdown = formatCategoryBreakdown(previewResult.category_counts)
                return `移动 ${previewResult.planned_video_count} 部${breakdown ? `（${breakdown}）` : ''} · 留在原处 ${previewResult.kept_count} · 暂缓 ${previewResult.deferred_count}`
              })()
            : undefined
        }
        maxWidth={900}
        onClose={() => clearPreviewState()}
        returnFocusRef={previewTriggerRef}
        footer={
          previewResult ? (
            <>
              <span className="muted" style={{ fontSize: 12.5 }}>
                {previewResult.conflict_policy === 'rename' ? '同名整组改名保留' : '同名默认跳过'}
                {previewResult.exclude_copy ? ' · 已排除跨卷复制' : ''}
                {' · '}执行后可在「操作记录」整批回滚
              </span>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <button type="button" className="btn btn--sm" onClick={() => clearPreviewState()}>
                  返回调整
                </button>
                <button
                  ref={confirmExecuteBtnRef}
                  type="button"
                  className="btn btn--primary btn--sm"
                  disabled={
                    loadingPreview
                    || executing
                    || savingDraft
                    || busy
                    || !previewResult.execution_enabled
                    || previewResult.planned_video_count <= 0
                    || activePreviewIdRef.current !== previewResult.preview_id
                    || (previewResult.requires_scope_confirm && !scopeConfirmed)
                  }
                  onClick={() => void handleExecute()}
                >
                  {loadingPreview
                    ? '正在更新预览…'
                    : executing
                      ? '提交中…'
                      : `确认移动 ${previewResult.planned_video_count} 部`}
                </button>
              </div>
            </>
          ) : null
        }
      >
        {previewResult && (() => {
          const breakdown = formatCategoryBreakdown(previewResult.category_counts)
          const conflictsIncluded = Boolean(previewResult.allow_conflicts) && previewResult.conflict_count > 0
          const derivedReviewCount = Math.max(
            0,
            previewResult.video_count
              - previewResult.planned_video_count
              - previewResult.skipped_video_count
              - previewResult.noop_video_count,
          )
          const pendingReviewCount = typeof previewResult.review_video_count === 'number'
            ? previewResult.review_video_count
            : (previewResult.allow_conflicts ? previewResult.missing_code_01_count : derivedReviewCount)
          const hasConflictBar = conflictsIncluded || pendingReviewCount > 0 || previewResult.missing_code_01_count > 0
          return (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              {loadingPreview && (
                <div className="lib-warn-callout" role="status" style={{ fontSize: 12.5 }}>
                  正在按最新选项重新生成预览，旧预览已失效，请稍候…
                </div>
              )}
              {/* §1.4 顶部汇总与细项计数 */}
              <div className="card" style={{ padding: '12px 14px', background: 'var(--surface-2)', display: 'flex', flexDirection: 'column', gap: 8 }}>
                <div style={{ fontSize: 14, fontWeight: 700 }}>
                  移动 <span className="num">{previewResult.planned_video_count}</span> 部
                  {breakdown ? `（${breakdown}）` : ''}
                  {' · '}留在原处 <span className="num">{previewResult.kept_count}</span>
                  {' · '}暂缓 <span className="num">{previewResult.deferred_count}</span>
                </div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px 14px', fontSize: 12.5, color: 'var(--text-muted)' }}>
                  <span>配套文件 <b className="num">{previewResult.companion_count}</b></span>
                  <span>重名/跳过 <b className="num">{previewResult.skipped_video_count}</b></span>
                  <span>无番号拦截 <b className="num">{previewResult.missing_code_01_count}</b></span>
                  <span>无需移动 <b className="num">{previewResult.noop_video_count}</b></span>
                  <span>已排除 <b className="num">{previewResult.excluded_count}</b></span>
                  <span>同卷快移 <b className="num">{previewResult.fast_videos}</b></span>
                  <span>
                    跨卷复制 <b className="num">{previewResult.copy_videos}</b>
                    {previewResult.copy_bytes > 0 ? `（${previewResult.copy_files} 文件 / ${formatSize(previewResult.copy_bytes)}）` : ''}
                  </span>
                </div>
              </div>

              {/* 跨卷复制提醒与一键排除 */}
              {(previewResult.copy_videos > 0 || previewResult.copy_files > 0) && (
                <div className="lib-warn-callout" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
                  <span>
                    跨卷移动提醒：预计复制 <b className="num">{previewResult.copy_videos}</b> 部（{previewResult.copy_files} 个文件，共 {formatSize(previewResult.copy_bytes)}），耗时可能较长。
                  </span>
                  {!previewResult.exclude_copy && (
                    <button
                      type="button"
                      className="btn btn--sm"
                      disabled={loadingPreview || executing}
                      onClick={() => {
                        setExcludeCopy(true)
                        void handlePreview({ exclude_copy: true, preserveTrigger: true })
                      }}
                    >
                      一键排除跨卷复制
                    </button>
                  )}
                </div>
              )}

              {/* 冲突 / 无番号拦截提示条 */}
              {hasConflictBar && (
                <div
                  className="card"
                  style={{
                    padding: '10px 12px',
                    borderColor: 'var(--warning-border)',
                    background: 'var(--warning-soft)',
                    color: 'var(--warning)',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: 10,
                    flexWrap: 'wrap',
                    fontSize: 13,
                  }}
                >
                  <div>
                    {conflictsIncluded ? (
                      <>
                        <b>
                          已开启「一并处理冲突项」，当前计划中包含 {previewResult.conflict_count} 部冲突项
                        </b>
                        {previewResult.missing_code_01_count > 0 && (
                          <span style={{ fontSize: 12, marginLeft: 8 }}>
                            （另有 {previewResult.missing_code_01_count} 部无番号归入 01 已拦截）
                          </span>
                        )}
                      </>
                    ) : (
                      <>
                        <b>
                          已选 {previewResult.video_count} · 可移动 {previewResult.planned_video_count} · 待核对 {pendingReviewCount}
                        </b>
                        <span style={{ fontSize: 12, marginLeft: 8 }}>
                          （冲突 {previewResult.conflict_count}，无番号拦截 {previewResult.missing_code_01_count}）
                        </span>
                      </>
                    )}
                  </div>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    <button
                      type="button"
                      className="btn btn--sm"
                      disabled={loadingPreviewRows || loadingPreview || executing}
                      onClick={() => {
                        void loadPreviewPage(previewResult.preview_id, 0, 'conflict')
                        previewListRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
                      }}
                    >
                      查看待核对
                    </button>
                    {conflictsIncluded ? (
                      <button
                        type="button"
                        className="btn btn--primary btn--sm"
                        disabled={loadingPreview || executing || busy}
                        onClick={() => {
                          setOnlyPlannedHint(false)
                          setAllowConflicts(false)
                          void handlePreview({ allow_conflicts: false, preserveTrigger: true })
                        }}
                      >
                        关闭冲突放行并仅处理无冲突项
                      </button>
                    ) : previewResult.planned_video_count > 0 && (
                      <button
                        type="button"
                        className="btn btn--primary btn--sm"
                        disabled={loadingPreview || executing || busy || !previewResult.execution_enabled}
                        onClick={() => {
                          if (previewResult.requires_scope_confirm && !scopeConfirmed) {
                            setOnlyPlannedHint(true)
                            scopeConfirmRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
                            return
                          }
                          setOnlyPlannedHint(true)
                          confirmExecuteBtnRef.current?.focus()
                        }}
                      >
                        只处理其余 {previewResult.planned_video_count} 部
                      </button>
                    )}
                  </div>
                </div>
              )}

              {onlyPlannedHint && (
                <div className="card" style={{ padding: '8px 12px', fontSize: 12.5, background: 'var(--primary-soft)', borderColor: 'var(--primary)' }}>
                  待核对项将原位保留。
                  {previewResult.requires_scope_confirm && !scopeConfirmed
                    ? '请先勾选下方「我已核对涉及批次与移动数量」，再点击右下角「确认移动」。'
                    : `请核对无误后点击右下角「确认移动 ${previewResult.planned_video_count} 部」。`}
                </div>
              )}

              {/* 目标分组概览 */}
              {previewResult.target_groups && previewResult.target_groups.length > 0 && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <div style={{ fontSize: 13, fontWeight: 600 }}>目标分组概览（{previewResult.target_groups.length}）</div>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 8 }}>
                    {previewResult.target_groups.map((tg, idx) => (
                      <div key={`${tg.category}-${tg.target_dir}-${idx}`} className="card" style={{ padding: '10px 12px', display: 'flex', flexDirection: 'column', gap: 6 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                          <span className="badge badge--planned" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>
                            {categoryTinyLabel(tg.category)} {categoryMoveLabel(tg.category)}
                          </span>
                          <span className="num" style={{ fontSize: 12.5, fontWeight: 600 }}>{tg.count} 部</span>
                          <span className="muted num" style={{ fontSize: 12 }}>/ {tg.companion_count} 配套</span>
                          {tg.copy_videos > 0 && (
                            <span className="badge badge--retrying" style={{ height: 20, padding: '0 6px', fontSize: 10.5 }}>
                              跨卷 {tg.copy_videos}（{formatSize(tg.copy_bytes)}）
                            </span>
                          )}
                        </div>
                        <div style={{ fontSize: 12.5 }}>
                          <PathText value={tg.target_dir} privacyMode={privacyMode} />
                        </div>
                        {tg.samples && tg.samples.length > 0 && (
                          <div style={{ display: 'flex', flexDirection: 'column', gap: 4, borderTop: '1px dashed var(--line-soft)', paddingTop: 6, fontSize: 11.5 }}>
                            {tg.samples.slice(0, 3).map((s) => (
                              <div key={s.item_id} style={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
                                <div style={{ display: 'flex', alignItems: 'center', gap: 4, flexWrap: 'wrap' }}>
                                  <PathText label="从" value={parentDirFromRel(s.src_rel)} privacyMode={privacyMode} />
                                  {s.renamed && <span className="badge badge--retrying" style={{ height: 18, padding: '0 5px', fontSize: 10 }}>改名</span>}
                                  {s.move_mode === 'copy' && <span className="badge badge--conflict" style={{ height: 18, padding: '0 5px', fontSize: 10 }}>跨卷</span>}
                                </div>
                                <PathText
                                  label="到"
                                  value={s.renamed || fileNameFromRel(s.src_rel) !== fileNameFromRel(s.dst_rel) ? s.dst_rel : parentDirFromRel(s.dst_rel)}
                                  privacyMode={privacyMode}
                                />
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* 跨批次或 >100 部范围二次确认 */}
              {previewResult.requires_scope_confirm && (
                <div
                  ref={scopeConfirmRef}
                  className="lib-warn-callout"
                  role="alert"
                  style={{ display: 'flex', flexDirection: 'column', gap: 8 }}
                >
                  <div style={{ fontWeight: 700, fontSize: 13.5 }}>需要额外核对操作范围</div>
                  <div style={{ fontSize: 12.5 }}>
                    {previewResult.scope_confirm_reason || '本次调整涉及多个历史批次或超过 100 部影片，请核对后再执行。'}
                  </div>
                  {previewResult.source_batches && previewResult.source_batches.length > 0 && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, fontSize: 11.5 }}>
                      <span className="muted">涉及批次：</span>
                      {previewResult.source_batches.map((b) => (
                        <span key={b} className="badge badge--queued mono" style={{ height: 20, padding: '0 6px', fontSize: 10.5 }}>
                          {safeBatchName(b, privacyMode)}
                        </span>
                      ))}
                    </div>
                  )}
                  <label className="check-line" style={{ fontSize: 13, fontWeight: 600 }}>
                    <input
                      type="checkbox"
                      className="rowcheck"
                      checked={scopeConfirmed}
                      onChange={(e) => setScopeConfirmed(e.target.checked)}
                    />
                    我已核对涉及批次与移动数量
                  </label>
                </div>
              )}

              {/* 全量分页明细 */}
              <div ref={previewListRef} style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                {PREVIEW_STATUS_TABS.map((pt) => (
                  <button
                    key={pt.key || '__all'}
                    type="button"
                    className={previewStatusFilter === pt.key ? 'btn btn--primary btn--sm' : 'btn btn--ghost btn--sm'}
                    disabled={loadingPreviewRows}
                    onClick={() => void loadPreviewPage(previewResult.preview_id, 0, pt.key)}
                  >
                    {pt.label}
                  </button>
                ))}
                <span className="muted num" style={{ fontSize: 12.5, marginLeft: 'auto' }}>
                  {previewRowsTotal > 0
                    ? `共 ${previewRowsTotal} 条 · ${previewRowsOffset + 1}–${Math.min(previewRowsOffset + PREVIEW_PAGE_SIZE, previewRowsTotal)}`
                    : '0 条明细'}
                </span>
              </div>

              {loadingPreviewRows && <div className="muted" style={{ fontSize: 13, padding: 8 }}>正在加载明细…</div>}
              {!loadingPreviewRows && previewRows.length === 0 && (
                <div className="muted" style={{ fontSize: 13, padding: 12, textAlign: 'center' }}>当前筛选下无明细项</div>
              )}
              {!loadingPreviewRows && previewRows.map((row) => {
                const st = row.status || 'PLANNED'
                const showDetail = !privacyMode || Boolean(revealedIds[row.item_id])
                const badgeClass =
                  st === 'PLANNED'
                    ? (row.renamed ? 'badge badge--retrying' : 'badge badge--success')
                    : st === 'REVIEW'
                      ? 'badge badge--conflict'
                      : st === 'NOOP'
                        ? 'badge badge--queued'
                        : 'badge badge--skipped'
                const badgeText =
                  st === 'PLANNED'
                    ? (row.renamed ? '改名保留' : (row.move_mode === 'copy' ? '跨卷复制' : '快速移动'))
                    : st === 'REVIEW'
                      ? '待核对'
                      : st === 'NOOP'
                        ? '无需移动'
                        : '跳过'
                return (
                  <div key={row.item_id} className="preview-row-card">
                    <div className="preview-row-card__head">
                      <span className="path-wrap" style={{ fontWeight: 600, flex: '1 1 180px' }}>
                        {showDetail ? fileNameFromRel(row.src_rel) : MASK_TEXT}
                      </span>
                      <span className={badgeClass}>{badgeText}</span>
                      {(row.src_category || row.category) && (
                        <span className="badge badge--queued" style={{ height: 22, padding: '0 7px', fontSize: 11 }}>
                          {row.src_category ? categoryTinyLabel(row.src_category) : '—'}→{row.category ? categoryTinyLabel(row.category) : '—'}
                        </span>
                      )}
                      {row.override_applied && <span className="badge badge--planned">单片覆盖</span>}
                      {!showDetail && (
                        <button type="button" className="btn btn--ghost btn--sm" onClick={() => revealItem(row.item_id)}>
                          显示详情
                        </button>
                      )}
                      {st !== 'NOOP' && (
                        <button
                          type="button"
                          className="btn btn--ghost btn--sm"
                          disabled={savingDraft || loadingPreview || executing}
                          onClick={() => void handleExcludeAndRepreview(row.item_id)}
                        >
                          排除并重预览
                        </button>
                      )}
                    </div>
                    <div className="preview-row-card__paths">
                      <PathText label="从" value={parentDirFromRel(row.src_rel)} privacyMode={!showDetail} />
                      <PathText
                        label="到"
                        value={row.renamed || fileNameFromRel(row.src_rel) !== fileNameFromRel(row.dst_rel) ? row.dst_rel : parentDirFromRel(row.dst_rel)}
                        privacyMode={!showDetail}
                      />
                    </div>
                    <div className="muted" style={{ fontSize: 12.5 }}>
                      {showDetail ? row.reason : safePreviewReason(row)}
                      {row.companions.length > 0 && <> · 配套文件 {row.companions.length}</>}
                      {row.shared_companions.length > 0 && <> · 共用配套 {row.shared_companions.length}（不移动）</>}
                      {row.is_conflict && showDetail && row.conflict_reason && <> · 冲突：{row.conflict_reason}</>}
                    </div>
                  </div>
                )
              })}

              {previewRowsTotal > PREVIEW_PAGE_SIZE && (
                <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, paddingTop: 4 }}>
                  <button
                    type="button"
                    className="btn btn--sm"
                    disabled={loadingPreviewRows || previewRowsOffset <= 0}
                    onClick={() => void loadPreviewPage(previewResult.preview_id, Math.max(0, previewRowsOffset - PREVIEW_PAGE_SIZE), previewStatusFilter)}
                  >
                    上一页
                  </button>
                  <button
                    type="button"
                    className="btn btn--sm"
                    disabled={loadingPreviewRows || previewRowsOffset + PREVIEW_PAGE_SIZE >= previewRowsTotal}
                    onClick={() => void loadPreviewPage(previewResult.preview_id, previewRowsOffset + PREVIEW_PAGE_SIZE, previewStatusFilter)}
                  >
                    下一页
                  </button>
                </div>
              )}
            </div>
          )
        })()}
      </ConfirmDialog>

      {/* 视频只读预览弹窗 */}
      <ConfirmDialog
        open={Boolean(videoPreviewId)}
        title="库内视频预览（只读）"
        maxWidth={840}
        onClose={() => setVideoPreviewId('')}
      >
        {videoPreviewId && (
          <video
            controls
            preload="metadata"
            src={api.peachLibraryPreviewUrl(videoPreviewId)}
            style={{ width: '100%', maxHeight: '68vh', borderRadius: 8, background: '#000' }}
          />
        )}
      </ConfirmDialog>
    </div>
  )
}
