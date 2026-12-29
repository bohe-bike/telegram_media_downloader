import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api, AuthRequiredError } from '../api/client'
import type {
  PeachInboxTargetChoice,
  PeachInboxTargetMode,
  PeachLibraryBatch,
  PeachLibraryCodeStatus,
  PeachLibraryDecision,
  PeachLibraryDraft,
  PeachLibraryDraftPayload,
  PeachLibraryGroup,
  PeachLibraryGroupsResponse,
  PeachLibraryItem,
  PeachLibraryPreset,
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
  onScanStarted: (taskId: string, reused?: boolean) => void
  onNotice: (kind: 'info' | 'success' | 'warning' | 'danger', message: string) => void
  onAuthRequired: () => void
}

const GROUP_PAGE_SIZE = 30
const ITEM_PAGE_SIZE = 50
const LARGE_SELECTION_THRESHOLD = 100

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

  useEffect(() => {
    if (privacyMode) {
      setRevealDraftInputs(false)
      setRevealedIds({})
      setVideoPreviewId('')
      setNoteEditingId('')
      setNoteInput('')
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
  }, [batchFilter, categoryFilter, codeStatus, dirFilter, groupOffset, handleErr, preset, reviewStatus, sampleSeed, view])

  const loadGroupsRef = useRef<() => Promise<boolean>>(loadGroups)
  loadGroupsRef.current = loadGroups

  useEffect(() => {
    void loadGroups()
  }, [loadGroups, refreshTick])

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
    options?: { opLabel?: string },
  ): Promise<boolean> => {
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
  }, [data?.version, draft.version, handleErr])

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
        <b>P0-A 只读复查阶段：</b>
        目标去向与选区仅保存至草稿，不会移动或删除任何文件。移动预览与执行将在 P0-B 开放。
      </div>

      {needsTargetConfirm && (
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
            <div style={{ fontSize: 12.5 }}>默认不预选社媒，请按抽样证据明确选择目标大类。</div>
          )}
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
          含无可靠番号项，P0-B 默认留在原处（不会批量套用示例番号，可在 P0-B 逐片填写编号或改为留原处）。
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
        <span className="muted">目标路径示例（P0-B 以预览为准）</span>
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
          <span>更多草稿选项（来源/合集名）</span>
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
          </div>
        )}
      </div>

      <button
        type="button"
        className="btn btn--primary"
        style={{ width: '100%', justifyContent: 'center', whiteSpace: 'normal', height: 'auto', minHeight: 40, padding: '8px 12px', textAlign: 'center' }}
        disabled
      >
        移动执行将在 P0-B 开放（当前只读复查）
      </button>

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
            <span className="badge badge--planned" style={{ height: 22, padding: '0 8px', fontSize: 11 }}>只读复查 · P0-A</span>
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
                    manual: manualFilter,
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
            {targetCategory ? `${categoryShortLabel(targetCategory)} · 只读草稿` : '请选择去向（只读）'}
          </div>
        </div>
        <button
          ref={mobileTargetBtnRef}
          type="button"
          className="btn btn--primary"
          onClick={() => setShowTargetSheet(true)}
        >
          目标草稿 <Icon name="arrow-right" size={15} />
        </button>
      </div>

      {/* 手机端目标选择底部抽屉 */}
      <ConfirmDialog
        open={showTargetSheet}
        variant="sheet"
        title="整理去向（只读草稿）"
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
