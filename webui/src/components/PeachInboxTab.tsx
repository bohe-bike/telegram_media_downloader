import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, AuthRequiredError } from '../api/client'
import type {
  PeachInboxConflictPolicy,
  PeachInboxDraft,
  PeachInboxDraftPayload,
  PeachInboxGroup,
  PeachInboxGroupsResponse,
  PeachInboxItem,
  PeachInboxPreviewItem,
  PeachInboxPreviewResponse,
  PeachInboxTargetChoice,
  PeachInboxTargetMode,
  PeachInboxView,
} from '../api/types'
import { Icon } from './Icon'
import { ConfirmDialog } from './ConfirmDialog'
import { PathText } from './PathText'
import { MASK_TEXT } from '../lib/usePrivacy'

interface Props {
  privacyMode: boolean
  busy: boolean
  refreshTick: number
  onScanStarted: (taskId: string, reused?: boolean, kind?: 'inbox' | 'inbox-execute') => void
  onNotice: (kind: 'info' | 'success' | 'warning' | 'danger', message: string) => void
  onAuthRequired: () => void
}

const ITEM_PAGE_SIZE = 50
const PREVIEW_PAGE_SIZE = 100

const VIEW_TABS: Array<{ key: PeachInboxView; label: string }> = [
  { key: 'account', label: '按账号' },
  { key: 'dir', label: '按原目录' },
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

const EMPTY_TARGET_CHOICE: PeachInboxTargetChoice = {
  category: '',
  mode: '',
  source: '',
  subcategory: '',
  folder_name: '',
  confirmed: false,
}

const PREVIEW_STATUS_TABS: Array<{ key: string; label: string }> = [
  { key: '', label: '全部' },
  { key: 'review', label: '冲突/保留' },
  { key: 'renamed', label: '改名' },
  { key: 'copy', label: '跨卷复制' },
  { key: 'skipped', label: '跳过' },
  { key: 'planned', label: '待移动' },
]

function formatSize(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 MB'
  if (bytes >= 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GiB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`
}

function formatTime(ts?: number): string {
  if (!ts || ts <= 0) return '尚未检查'
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}

function categoryShortLabel(category: string): string {
  if (category === '01_可刮削影视') return '可刮削影视'
  if (category === '02_素人_社媒') return '素人 / 社媒'
  if (category === '03_动漫_3D') return '动漫 / 3D'
  return '未选择去向'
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

function modeOptionsForCategory(category: string): Array<{ key: PeachInboxTargetMode; label: string }> {
  if (category === '02_素人_社媒') return ALL_MODE_OPTIONS
  return ALL_MODE_OPTIONS.filter((m) => m.key !== 'split_by_account')
}

function exampleTargetPath(choice: PeachInboxTargetChoice, unknownDir: string): string {
  const cat = choice.category
  if (!cat) return '请选择目标分类后查看路径示例'
  const source = choice.source.trim() || unknownDir || '其他来源'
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

function safePreviewReason(row: PeachInboxPreviewItem): string {
  const st = row.status || 'PLANNED'
  if (st === 'REVIEW') return '存在冲突或配套文件变化，已原位保留（隐私模式已隐藏详情）'
  if (st === 'SKIPPED') return '已按规则跳过（隐私模式已隐藏详情）'
  if (row.renamed) return '目标同名，已按规则整组改名保留'
  if (row.move_mode === 'copy') return '预计跨卷复制（隐私模式已隐藏详情）'
  return '预计同卷快速移动（隐私模式已隐藏详情）'
}

export function PeachInboxTab({
  privacyMode,
  busy,
  refreshTick,
  onScanStarted,
  onNotice,
  onAuthRequired,
}: Props) {
  const [view, setView] = useState<PeachInboxView>('account')
  const [dirFilter, setDirFilter] = useState<string>('all')
  const [statusFilter, setStatusFilter] = useState<string>('')
  const [sampleSeed, setSampleSeed] = useState<number>(0)
  const [data, setData] = useState<PeachInboxGroupsResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [savingDraft, setSavingDraft] = useState(false)
  const [expandedGroup, setExpandedGroup] = useState<string>('')
  const [groupItems, setGroupItems] = useState<PeachInboxItem[]>([])
  const [groupItemsTotal, setGroupItemsTotal] = useState(0)
  const [groupItemsOffset, setGroupItemsOffset] = useState(0)
  const [loadingItems, setLoadingItems] = useState(false)
  const [revealedIds, setRevealedIds] = useState<Record<string, boolean>>({})
  const [revealDraftInputs, setRevealDraftInputs] = useState(false)
  const [thumbFailed, setThumbFailed] = useState<Record<string, number>>({})
  const [videoPreviewId, setVideoPreviewId] = useState<string>('')
  const [previewResult, setPreviewResult] = useState<PeachInboxPreviewResponse | null>(null)
  const [previewRows, setPreviewRows] = useState<PeachInboxPreviewItem[]>([])
  const [previewRowsTotal, setPreviewRowsTotal] = useState(0)
  const [previewRowsOffset, setPreviewRowsOffset] = useState(0)
  const [previewStatusFilter, setPreviewStatusFilter] = useState('')
  const [loadingPreviewRows, setLoadingPreviewRows] = useState(false)
  const [loadingPreview, setLoadingPreview] = useState(false)
  const [executing, setExecuting] = useState(false)
  const [conflictPolicy, setConflictPolicy] = useState<PeachInboxConflictPolicy>('skip')
  const [allowConflicts, setAllowConflicts] = useState(false)
  const [sourceInput, setSourceInput] = useState('')
  const [folderInput, setFolderInput] = useState('')
  const [showMoreOptions, setShowMoreOptions] = useState(false)
  const [showDirDrawer, setShowDirDrawer] = useState(false)
  const [showTargetSheet, setShowTargetSheet] = useState(false)
  const [showMoreMenu, setShowMoreMenu] = useState(false)
  const [showScanDetail, setShowScanDetail] = useState(false)
  const [confirmFullScanOpen, setConfirmFullScanOpen] = useState(false)
  const [manualCodeDrafts, setManualCodeDrafts] = useState<Record<string, string>>({})
  const [failedOtherOpsCount, setFailedOtherOpsCount] = useState(0)
  const [reloadingSelection, setReloadingSelection] = useState(false)

  const onNoticeRef = useRef(onNotice)
  const onAuthRequiredRef = useRef(onAuthRequired)
  const previewTriggerRef = useRef<HTMLElement | null>(null)
  const mobileTargetBtnRef = useRef<HTMLButtonElement | null>(null)
  const sourceDirtyRef = useRef(false)
  const folderDirtyRef = useRef(false)
  const targetDirtyRef = useRef(false)
  const sourceInputRef = useRef('')
  const folderInputRef = useRef('')
  const latestChoiceRef = useRef<PeachInboxTargetChoice>(EMPTY_TARGET_CHOICE)
  const snapshotVersionRef = useRef(0)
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
  const activeQueryRef = useRef({
    view,
    dir: dirFilter === 'all' ? '' : dirFilter,
    status: statusFilter,
    sampleSeed,
  })
  activeQueryRef.current = {
    view,
    dir: dirFilter === 'all' ? '' : dirFilter,
    status: statusFilter,
    sampleSeed,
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
  }, [])

  useEffect(() => {
    if (privacyMode) {
      setRevealDraftInputs(false)
      setRevealedIds({})
      setManualCodeDrafts({})
    }
  }, [privacyMode])

  const handleErr = useCallback((err: unknown, fallback: string) => {
    if (err instanceof AuthRequiredError) {
      onAuthRequiredRef.current()
      return
    }
    onNoticeRef.current('danger', err instanceof Error ? err.message : fallback)
  }, [])

  // 仅读取本地 SQLite 分组快照，绝不在挂载或切视图时自动触发磁盘扫描
  const loadGroups = useCallback(async (): Promise<boolean> => {
    const seq = ++loadGroupsSeqRef.current
    const reqQuery = {
      view,
      dir: dirFilter === 'all' ? '' : dirFilter,
      status: statusFilter,
      sampleSeed,
    }
    setLoading(true)
    try {
      const res = await api.getPeachInboxGroups({
        view: reqQuery.view,
        dir: reqQuery.dir,
        status: reqQuery.status,
        sample_seed: reqQuery.sampleSeed,
      })
      const cur = activeQueryRef.current
      if (
        seq !== loadGroupsSeqRef.current
        || cur.view !== reqQuery.view
        || cur.dir !== reqQuery.dir
        || cur.status !== reqQuery.status
        || cur.sampleSeed !== reqQuery.sampleSeed
      ) return false
      const prevVersion = snapshotVersionRef.current
      snapshotVersionRef.current = res.version || 0
      if (prevVersion > 0 && res.version > 0 && res.version !== prevVersion) {
        // 检测到新快照版本（例如「检查变化」后），解除旧版本冲突锁与脏标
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
        || cur.view !== reqQuery.view
        || cur.dir !== reqQuery.dir
        || cur.status !== reqQuery.status
        || cur.sampleSeed !== reqQuery.sampleSeed
      ) return false
      handleErr(err, '读取待整理分组失败')
      return false
    } finally {
      if (seq === loadGroupsSeqRef.current) {
        setLoading(false)
      }
    }
  }, [dirFilter, handleErr, sampleSeed, statusFilter, view])

  const loadGroupsRef = useRef<() => Promise<boolean>>(loadGroups)
  loadGroupsRef.current = loadGroups

  useEffect(() => {
    void loadGroups()
  }, [loadGroups, refreshTick])

  useEffect(() => {
    clearPreviewState()
  }, [clearPreviewState, dirFilter, refreshTick, statusFilter, view])

  const loadGroupItems = useCallback(async (groupKey: string, offset = 0) => {
    if (!groupKey) return
    const seq = ++loadItemsSeqRef.current
    const reqQuery = {
      view,
      dir: dirFilter === 'all' ? '' : dirFilter,
      status: statusFilter,
    }
    setLoadingItems(true)
    try {
      const res = await api.getPeachInboxItems({
        view: reqQuery.view,
        dir: reqQuery.dir,
        group_key: groupKey,
        status: reqQuery.status,
        offset,
        limit: ITEM_PAGE_SIZE,
      })
      const cur = activeQueryRef.current
      if (
        seq !== loadItemsSeqRef.current
        || expandedGroupRef.current !== groupKey
        || cur.view !== reqQuery.view
        || cur.dir !== reqQuery.dir
        || cur.status !== reqQuery.status
      ) return
      setGroupItems(res.items)
      setGroupItemsTotal(res.total)
      setGroupItemsOffset(res.offset)
    } catch (err) {
      if (seq !== loadItemsSeqRef.current) return
      handleErr(err, '读取组内文件失败')
    } finally {
      if (seq === loadItemsSeqRef.current) {
        setLoadingItems(false)
      }
    }
  }, [dirFilter, handleErr, statusFilter, view])

  const loadGroupItemsRef = useRef(loadGroupItems)
  loadGroupItemsRef.current = loadGroupItems

  useEffect(() => {
    if (expandedGroup) {
      void loadGroupItems(expandedGroup, 0)
    }
  }, [expandedGroup, loadGroupItems, refreshTick])

  const draft: PeachInboxDraft = useMemo(() => {
    return data?.draft || {
      version: 0,
      selected_groups: [],
      selected_items: [],
      excluded_items: [],
      deferred_items: [],
      item_overrides: {},
      target_choice: EMPTY_TARGET_CHOICE,
      can_undo: false,
    }
  }, [data?.draft])

  useEffect(() => {
    if (inFlightSavesRef.current > 0 || targetDirtyRef.current) return
    const tc = draft.target_choice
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
    patch: PeachInboxDraftPayload,
    options?: { preservePreviewRequest?: boolean; opLabel?: string },
  ): Promise<boolean> => {
    clearPreviewState(!options?.preservePreviewRequest)
    const saveSeq = ++saveSeqRef.current
    const kind: 'target' | 'other' | 'undo' =
      patch.action === 'undo'
        ? 'undo'
        : (patch.target_choice ? 'target' : 'other')
    const opKey = patch.action === 'select_group'
      ? `select_group:${patch.group_key || ''}`
      : patch.excluded_items !== undefined
        ? 'excluded_items'
        : patch.deferred_items !== undefined
          ? 'deferred_items'
          : patch.item_overrides !== undefined
            ? 'item_overrides'
            : 'other'
    const opLabel = options?.opLabel || (
      patch.action === 'select_group'
        ? '分组勾选'
        : patch.excluded_items !== undefined
          ? '排除设置'
          : patch.deferred_items !== undefined
            ? '暂缓设置'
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
        const res = await api.savePeachInboxDraft({
          version: snapshotVersionRef.current || data?.version || draft.version || 0,
          ...patch,
        })
        if (res.draft) {
          const serverChoice = res.draft.target_choice || EMPTY_TARGET_CHOICE
          if (kind === 'undo') {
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
              failedOtherOpsRef.current.clear()
              setFailedOtherOpsCount(0)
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
            // 仅清除当前成功这一项的失败记录，避免后续无关分组成功掩盖前一次勾选失败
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
        const msg = err instanceof Error ? err.message : '保存分拣草稿失败'
        const isConflict = status === 409 || /清单已更新|版本|已过期|conflict/i.test(msg)
        if (kind === 'other' && !isConflict) {
          failedOtherOpsRef.current.set(opKey, { label: opLabel })
          setFailedOtherOpsCount(failedOtherOpsRef.current.size)
        }
        if (kind !== 'undo' || isConflict) {
          if (isConflict || !lastSaveErrorRef.current || lastSaveErrorRef.current.kind === kind || kind === 'other') {
            lastSaveErrorRef.current = { kind, isConflict, message: msg }
          }
        }
        if (isConflict) {
          onNoticeRef.current('warning', `${msg}（请点击右上角「检查变化」刷新后再预览）`)
        } else {
          handleErr(err, '保存分拣草稿失败')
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
    // 串行队列仅负责排队等待，不再缓存历史失败结果，允许后续预览直接重试最新目标
    saveChainRef.current = saveChainRef.current.then(run, run)
    return resultPromise
  }, [clearPreviewState, data?.version, draft.version, handleErr])

  const toggleGroupSelected = (grp: PeachInboxGroup, selectAllAcrossDirs = false, forceSelected?: boolean) => {
    const nextSelected = forceSelected !== undefined
      ? forceSelected
      : (selectAllAcrossDirs ? true : !grp.selected)
    if (selectAllAcrossDirs) {
      onNoticeRef.current('info', `已请求跨目录全选该组共 ${grp.total_video_count ?? grp.video_count} 部视频`)
    }
    // 立即按明确意图更新勾选态，避免失焦保存期间连续点击基于旧状态取反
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
      dir_filter: selectAllAcrossDirs ? '' : (dirFilter === 'all' ? '' : dirFilter),
      status_filter: selectAllAcrossDirs ? '' : statusFilter,
      view,
    }, { opLabel: grp.label || grp.group_key })
  }

  const setItemCategoryOverride = (item: PeachInboxItem, nextCategory: string) => {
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
    void persistDraft({ item_overrides: nextOverrides })
  }

  const updateItemScrapableConfirm = (
    item: PeachInboxItem,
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
      : Boolean(prevOv?.confirm_no_code)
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
    void persistDraft({ item_overrides: nextOverrides })
  }

  const toggleItemExcluded = (itemId: string) => {
    const cur = new Set(draft.excluded_items || [])
    if (cur.has(itemId)) cur.delete(itemId)
    else cur.add(itemId)
    void persistDraft({ excluded_items: Array.from(cur) })
  }

  const toggleItemDeferred = (itemId: string) => {
    const cur = new Set(draft.deferred_items || [])
    if (cur.has(itemId)) cur.delete(itemId)
    else cur.add(itemId)
    void persistDraft({ deferred_items: Array.from(cur) })
  }

  const pageSelectedCount = useMemo(
    () => groupItems.filter((item) => item.selected && !item.excluded && !item.deferred).length,
    [groupItems],
  )

  const handleDeferPageSelected = () => {
    const nextDeferred = new Set(draft.deferred_items || [])
    const beforeCount = nextDeferred.size
    for (const item of groupItems) {
      if (item.selected && !item.excluded && !item.deferred) {
        nextDeferred.add(item.item_id)
      }
    }
    if (nextDeferred.size === beforeCount) {
      onNoticeRef.current('info', '当前展开页没有可暂缓的已选视频')
      return
    }
    void persistDraft({ deferred_items: Array.from(nextDeferred) })
    onNoticeRef.current('info', `已将本页 ${nextDeferred.size - beforeCount} 部已选视频加入暂缓（不移动文件）`)
  }

  const handleScan = async (forceFull: boolean) => {
    setShowMoreMenu(false)
    setConfirmFullScanOpen(false)
    try {
      const started = await api.scanPeachInbox(forceFull)
      onScanStarted(started.task_id, started.reused, 'inbox')
    } catch (err) {
      handleErr(err, '启动待整理扫描失败')
    }
  }

  const loadPreviewPage = useCallback(async (
    previewId: string,
    offset = 0,
    status = '',
  ) => {
    if (!previewId) return
    const pageSeq = ++previewPageSeqRef.current
    setLoadingPreviewRows(true)
    try {
      const page = await api.getPeachInboxPreviewItems({
        preview_id: previewId,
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
      handleErr(err, '读取预览分页明细失败')
    } finally {
      if (pageSeq === previewPageSeqRef.current) {
        setLoadingPreviewRows(false)
      }
    }
  }, [handleErr])

  const handlePreview = async () => {
    const curCat = latestChoiceRef.current.category || ''
    if (!curCat || (Boolean(draft.needs_target_confirm) && latestChoiceRef.current.confirmed !== true)) {
      onNoticeRef.current('warning', '请先选择并确认本批整理去向后再预览移动')
      return
    }
    const previewSeq = ++previewReqSeqRef.current
    const reqView = view
    const reqConflictPolicy = conflictPolicy
    const reqAllowConflicts = allowConflicts
    // 手机端底部抽屉随后会关闭卸载，提前将焦点归还目标回退到常驻的「选择去向」按钮
    const activeEl = document.activeElement instanceof HTMLElement && document.activeElement !== document.body
      ? document.activeElement
      : null
    previewTriggerRef.current = showTargetSheet && mobileTargetBtnRef.current
      ? mobileTargetBtnRef.current
      : activeEl
    setLoadingPreview(true)
    setShowTargetSheet(false)
    try {
      await saveChainRef.current
      if (previewSeq !== previewReqSeqRef.current) return
      const pendingErr = lastSaveErrorRef.current
      if (pendingErr?.isConflict) {
        onNoticeRef.current('warning', `${pendingErr.message}（请点击右上角「检查变化」刷新后再预览）`)
        return
      }
      if (pendingErr?.kind === 'other' || failedOtherOpsRef.current.size > 0) {
        const failedLabels = Array.from(failedOtherOpsRef.current.values()).map((it) => it.label)
        const detail = !privacyMode && failedLabels.length > 0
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
        targetDirtyRef.current
        || sourceDirtyRef.current
        || folderDirtyRef.current
        || pendingErr?.kind === 'target'
        || curSource !== (latest.source || '')
        || curFolder !== (latest.folder_name || '')
      ) {
        const merged: PeachInboxTargetChoice = {
          ...latest,
          source: curSource,
          folder_name: curFolder,
        }
        targetDirtyRef.current = true
        latestChoiceRef.current = merged
        const ok = await persistDraft({ target_choice: merged }, { preservePreviewRequest: true })
        if (!ok || previewSeq !== previewReqSeqRef.current) return
      }
      const res = await api.previewPeachInbox(reqView, reqConflictPolicy, reqAllowConflicts)
      // 预览生成期间若去向、选区、筛选或重名策略发生变化，直接丢弃过期回包
      if (previewSeq !== previewReqSeqRef.current) return
      const normalized: PeachInboxPreviewResponse = {
        ...res,
        conflict_policy: res.conflict_policy ?? reqConflictPolicy,
        allow_conflicts: res.allow_conflicts ?? reqAllowConflicts,
      }
      activePreviewIdRef.current = normalized.preview_id
      setPreviewResult(normalized)
      setPreviewRows(normalized.items.slice(0, PREVIEW_PAGE_SIZE))
      setPreviewRowsTotal(normalized.total_items ?? normalized.video_count)
      setPreviewRowsOffset(0)
      setPreviewStatusFilter('')
      void loadPreviewPage(normalized.preview_id, 0, '')
    } catch (err) {
      if (previewSeq !== previewReqSeqRef.current) return
      handleErr(err, '生成移动预览失败')
    } finally {
      if (previewSeq === previewReqSeqRef.current) {
        setLoadingPreview(false)
      }
    }
  }

  const handleExcludeAndRepreview = async (itemId: string) => {
    const nextExcluded = new Set(draft.excluded_items || [])
    nextExcluded.add(itemId)
    const ok = await persistDraft({ excluded_items: Array.from(nextExcluded) })
    if (!ok) return
    await handlePreview()
  }

  // 确认弹窗本身即为唯一完整确认步骤，不再叠加原生 window.confirm
  const handleExecute = async () => {
    if (!previewResult || !previewResult.execution_enabled) return
    const planned = previewResult.planned_video_count ?? previewResult.video_count
    if (planned <= 0) return
    setExecuting(true)
    try {
      const res = await api.executePeachInbox(previewResult.preview_id)
      clearPreviewState()
      if (res.task_id && (!res.already_executed || res.reused)) {
        onScanStarted(res.task_id, Boolean(res.reused), 'inbox-execute')
      } else if (res.already_executed) {
        onNoticeRef.current('info', res.error || '该预览批次已执行完成，已刷新当前列表')
        await loadGroups()
      }
    } catch (err) {
      clearPreviewState()
      handleErr(err, '启动待整理执行失败')
      void loadGroups()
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

  const counts = data?.counts || { total: 0, pending: 0, selected: 0, conflict: 0, deferred: 0, loose: 0, excluded: 0, override: 0 }
  const groups: PeachInboxGroup[] = data?.groups || []
  const stats = data?.stats || {}
  const hasSnapshot = Boolean(data && data.version > 0)
  const targetCategory = draft.target_choice.category || ''
  const needsTargetConfirm = !targetCategory || Boolean(draft.needs_target_confirm)
  const supportedModes = modeOptionsForCategory(targetCategory)
  const activeDirNode = dirFilter === 'all'
    ? null
    : (data?.dir_tree || []).find((d) => d.key === dirFilter) || null

  const renderTargetControls = () => (
    <>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
        <span style={{ fontWeight: 700, fontSize: 16 }}>整理到</span>
        <span className="badge badge--success">已选 {counts.selected} 部</span>
      </div>

      {needsTargetConfirm && (
        <div
          className="lib-warn-callout"
          role="status"
          style={{ display: 'flex', flexDirection: 'column', gap: 8 }}
        >
          <div style={{ fontWeight: 600 }}>请选择并确认本批整理去向</div>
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
            <div style={{ fontSize: 12.5 }}>新批次不会默认预选分类，请先选择目标分类。</div>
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

      {draft.target_choice.category === '03_动漫_3D' && (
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
        <span className="muted">目标示例（实际路径以预览为准）</span>
        <PathText
          value={exampleTargetPath({ ...draft.target_choice, source: sourceInput, folder_name: folderInput }, data?.unknown_platform_dir || '其他来源')}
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

            {draft.target_choice.category === '02_素人_社媒' && (
              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12.5 }}>
                <span className="muted">来源目录（留空自动识别或「{data?.unknown_platform_dir || '其他来源'}」）</span>
                <input
                  className="field"
                  type={privacyMode && !revealDraftInputs ? 'password' : 'text'}
                  placeholder="例如 x / tg / 其他来源"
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
              <span className="muted">合集名 / 番号目录（留空保留原层级）</span>
              <input
                className="field"
                type={privacyMode && !revealDraftInputs ? 'password' : 'text'}
                placeholder="填写则合并到该目录名"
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
        disabled={busy || loadingPreview || counts.selected === 0 || needsTargetConfirm}
        aria-busy={savingDraft || loadingPreview}
        onClick={() => void handlePreview()}
      >
        {loadingPreview ? '生成中…' : `预览移动 ${counts.selected} 部`}
        {!loadingPreview && <Icon name="arrow-right" size={15} />}
      </button>

      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
        <span className="muted" style={{ fontSize: 12 }}>
          {counts.selected === 0
            ? '请先勾选左侧分组'
            : needsTargetConfirm
              ? '请先选择并确认去向'
              : '确认前不会移动文件'}
        </span>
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
      {/* 精简头部：让分组与样图直接落入首屏 */}
      <div className="inbox-head">
        <div>
          <h1 className="inbox-head__title">待整理</h1>
          <div className="inbox-head__meta">
            <span className="num">{counts.pending}</span> 部视频待归类 · {formatTime(data?.updated_at)}
            {counts.deferred > 0 && <> · 暂缓 <span className="num">{counts.deferred}</span></>}
            {counts.excluded > 0 && <> · 已排除 <span className="num">{counts.excluded}</span></>}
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
            {hasSnapshot ? '检查变化' : '建立分组'}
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

      {data?.needs_rescan && (
        <div className="card" style={{ padding: '10px 14px', fontSize: 13, borderColor: 'var(--warning-border)', background: 'var(--warning-soft)', color: 'var(--warning)' }}>
          回滚或清理后待整理清单需要刷新，请点击右上角「检查变化」更新数量后再生成预览。
        </div>
      )}

      {failedOtherOpsCount > 0 && (
        <div
          className="card"
          style={{
            padding: '10px 14px',
            fontSize: 13,
            borderColor: 'var(--danger-border, var(--warning-border))',
            background: 'var(--danger-soft, var(--warning-soft))',
            color: 'var(--danger)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 10,
            flexWrap: 'wrap',
          }}
        >
          <span>
            有 {failedOtherOpsCount} 项勾选或设置变更保存失败
            {!privacyMode && failedOtherOpsRef.current.size > 0
              ? `：${Array.from(failedOtherOpsRef.current.values()).map((it) => it.label).join('、')}`
              : ''}
            。预览已暂停，请重新操作失败项或按服务端实际选区刷新核对。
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
                    onNoticeRef.current('warning', '刷新实际选区失败，预览仍保持暂停，请稍后重试')
                    return
                  }
                  failedOtherOpsRef.current.clear()
                  setFailedOtherOpsCount(0)
                  if (lastSaveErrorRef.current?.kind === 'other' && !lastSaveErrorRef.current.isConflict) {
                    lastSaveErrorRef.current = null
                  }
                  onNoticeRef.current('info', '已按服务端实际选区刷新，请确认勾选范围后再预览')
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
          <span>扫描范围：仅 <code className="mono">04_待整理_Inbox</code></span>
          <span>目录 <b className="num">{stats.scanned_dirs ?? 0}</b></span>
          <span>复用缓存 <b className="num">{stats.reused_items ?? 0}</b></span>
          <span>重读 NFO <b className="num">{stats.nfo_parsed ?? 0}</b></span>
          <span>NFO 缓存命中 <b className="num">{stats.nfo_cache_hits ?? 0}</b></span>
          <span>读取视频内容哈希 <b className="num">0 B</b></span>
        </div>
      )}

      {/* 筛选条：常驻核心项，目录树与分组方式按需打开 */}
      <div className="inbox-filterbar">
        <button type="button" className={statusFilter === '' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => setStatusFilter('')}>
          全部 <span className="num">{counts.pending}</span>
        </button>
        <button type="button" className={statusFilter === 'selected' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => setStatusFilter('selected')}>
          已选 <span className="num">{counts.selected}</span>
        </button>
        {counts.conflict > 0 && (
          <button type="button" className={statusFilter === 'conflict' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => setStatusFilter('conflict')}>
            冲突 <span className="num">{counts.conflict}</span>
          </button>
        )}
        {counts.deferred > 0 && (
          <button type="button" className={statusFilter === 'deferred' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => setStatusFilter('deferred')}>
            暂缓 <span className="num">{counts.deferred}</span>
          </button>
        )}

        <div style={{ flex: 1, minWidth: 8 }} />

        <select
          className="field"
          aria-label="分组方式"
          style={{ width: 'auto', minWidth: 112, height: 34 }}
          value={view}
          onChange={(e) => {
            setView(e.target.value as PeachInboxView)
            setExpandedGroup('')
            setGroupItems([])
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

      {/* 主体两栏：分组样图流 + 右侧目标面板（<900px 降为单列 + 底部面板） */}
      <div className="inbox-layout">
        <section className="inbox-list" aria-label="待整理分组列表">
          {!hasSnapshot && !loading && (
            <div className="card" style={{ padding: 28, textAlign: 'center', display: 'flex', flexDirection: 'column', gap: 10, alignItems: 'center' }}>
              <Icon name="inbox" size={28} />
              <div style={{ fontWeight: 600, fontSize: 15 }}>尚未建立待整理分组清单</div>
              <div className="muted" style={{ fontSize: 13 }}>
                点击「建立分组」只读扫描 04_待整理_Inbox（不会修改或移动任何文件）。
              </div>
              <button type="button" className="btn btn--primary btn--sm" disabled={busy} onClick={() => void handleScan(false)}>
                <Icon name="scan" size={14} /> 建立分组
              </button>
            </div>
          )}

          {loading && <div className="card muted" style={{ padding: 20 }}>正在读取本地分组快照…</div>}

          {hasSnapshot && groups.length === 0 && !loading && (
            <div className="card muted" style={{ padding: 20, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
              <span>{counts.total === 0 ? '待整理目录暂无视频。' : '当前筛选条件下没有匹配的分组。'}</span>
              {(dirFilter !== 'all' || statusFilter !== '') && (
                <button
                  type="button"
                  className="btn btn--sm"
                  onClick={() => {
                    setDirFilter('all')
                    setStatusFilter('')
                  }}
                >
                  清空筛选
                </button>
              )}
            </div>
          )}

          {groups.map((grp) => {
            const isExp = expandedGroup === grp.group_key
            return (
              <article
                key={grp.group_key}
                className={grp.selected ? 'card inbox-group-card is-selected' : 'card inbox-group-card'}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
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
                  {grp.conflict_count > 0 && (
                    <span className="badge badge--conflict">冲突 {grp.conflict_count}</span>
                  )}
                  {(grp.partial_selected || (!grp.selected && (grp.selected_count || 0) > 0)) && (
                    <>
                      <span className="badge badge--planned">
                        已选 {grp.selected_count}/{grp.selectable_count ?? grp.video_count}
                      </span>
                      <button
                        type="button"
                        className="btn btn--ghost btn--sm"
                        onClick={() => toggleGroupSelected(grp, false, false)}
                      >
                        取消本组
                      </button>
                    </>
                  )}
                  {(grp.total_video_count ?? grp.video_count) > grp.video_count && (
                    <button
                      type="button"
                      className="btn btn--ghost btn--sm"
                      onClick={() => toggleGroupSelected(grp, true, true)}
                      title="该组跨越多个目录，点击将选中全部目录中的该组成员"
                    >
                      跨目录共 {grp.total_video_count} 部（全选）
                    </button>
                  )}
                  <div style={{ flex: 1 }} />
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

                {/* 样图条：隐私模式不发起图片请求，失败支持点击重试 */}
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
                            src={`${api.peachInboxThumbnailUrl(sid, imgSlot)}&r=${retryToken}`}
                            alt="视频样图"
                            loading="lazy"
                            onError={() => setThumbFailed((prev) => ({ ...prev, [sid]: -(Math.abs(prev[sid] || 0) + 1) }))}
                          />
                        )}
                      </div>
                    )
                  })}
                </div>

                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', fontSize: 12.5 }}>
                  <span className="muted">
                    {privacyMode ? '来源线索已隐藏' : (grp.reason || '按规则聚合')}
                  </span>
                  <span className="badge badge--queued">
                    建议 {categoryShortLabel(grp.suggested_category)}
                  </span>
                </div>

                {isExp && (
                  <div style={{ borderTop: '1px solid var(--line-soft)', paddingTop: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <div className="muted" style={{ fontSize: 12.5, display: 'flex', flexWrap: 'wrap', gap: '4px 12px', alignItems: 'center' }}>
                      <span>配套文件 <b className="num">{grp.companion_count}</b> 个</span>
                      {grp.excluded_count > 0 && <span>已排除 <b className="num">{grp.excluded_count}</b></span>}
                      {grp.deferred_count > 0 && <span>已暂缓 <b className="num">{grp.deferred_count}</b></span>}
                      {!privacyMode && grp.top_tags.length > 0 && <span>标签：{grp.top_tags.join(' / ')}</span>}
                      <div style={{ flex: 1 }} />
                      <button
                        type="button"
                        className="btn btn--sm"
                        disabled={savingDraft || pageSelectedCount === 0}
                        onClick={handleDeferPageSelected}
                      >
                        暂缓本页已选 {pageSelectedCount} 部
                      </button>
                    </div>

                    {grp.notes.length > 0 && (
                      <div style={{ fontSize: 12.5, color: 'var(--warning)' }}>
                        {privacyMode ? '存在需人工确认的线索差异' : grp.notes.join('；')}
                      </div>
                    )}

                    {loadingItems && <div className="muted" style={{ fontSize: 13 }}>加载组内明细…</div>}
                    {!loadingItems && groupItems.map((it) => (
                      <div
                        key={it.item_id}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          gap: 8,
                          fontSize: 13,
                          padding: '8px 10px',
                          borderRadius: 8,
                          background: 'var(--surface-2)',
                          opacity: it.excluded || it.deferred ? 0.65 : 1,
                          flexWrap: 'wrap',
                        }}
                      >
                        <div style={{ flex: '1 1 200px', minWidth: 0 }}>
                          <PathText value={it.filename} privacyMode={privacyMode} />
                          <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
                            <span className="num">{formatSize(it.size)}</span>
                            {it.companions.length > 0 && <> · 配套文件 {it.companions.length}</>}
                            {it.shared_companions.length > 0 && <> · 共用配套 {it.shared_companions.length}</>}
                          </div>
                        </div>
                        {it.is_conflict && (
                          <span className="badge badge--conflict" title={privacyMode ? undefined : it.conflict_reason}>冲突</span>
                        )}
                        {it.override && <span className="badge badge--planned">单片覆盖</span>}
                        <select
                          className="field"
                          value={it.override?.category || ''}
                          disabled={savingDraft}
                          onChange={(e) => setItemCategoryOverride(it, e.target.value)}
                          aria-label="单片分类覆盖"
                          style={{ width: 'auto', minWidth: 112, height: 32, fontSize: 12.5, padding: '0 26px 0 8px' }}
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
                          播放
                        </button>
                        <button
                          type="button"
                          className={it.excluded ? 'btn btn--primary btn--sm' : 'btn btn--ghost btn--sm'}
                          disabled={savingDraft}
                          onClick={() => toggleItemExcluded(it.item_id)}
                        >
                          {it.excluded ? '取消排除' : '排除'}
                        </button>
                        <button
                          type="button"
                          className={it.deferred ? 'btn btn--primary btn--sm' : 'btn btn--ghost btn--sm'}
                          disabled={savingDraft}
                          onClick={() => toggleItemDeferred(it.item_id)}
                        >
                          {it.deferred ? '恢复' : '暂缓'}
                        </button>
                        {!it.detected_code && (it.override?.category === '01_可刮削影视' || (!it.override && draft.target_choice.category === '01_可刮削影视')) && (
                          <div
                            style={{
                              flex: '1 1 100%',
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
                                  ? '已确认无番号归入 01'
                                  : '无可靠番号，归入 01 需逐片确认：'}
                            </span>
                            <input
                              className="field mono"
                              type={privacyMode && !revealDraftInputs ? 'password' : 'text'}
                              autoComplete="off"
                              placeholder="填写番号，如 MIDA-849"
                              aria-label="填写正确番号"
                              value={manualCodeDrafts[it.item_id] ?? it.override?.manual_code ?? ''}
                              onChange={(e) => {
                                const val = e.target.value
                                setManualCodeDrafts((prev) => ({ ...prev, [it.item_id]: val }))
                              }}
                              style={{ width: 170, height: 30, fontSize: 12, padding: '0 8px' }}
                            />
                            <button
                              type="button"
                              className="btn btn--sm"
                              disabled={savingDraft || !(manualCodeDrafts[it.item_id] ?? it.override?.manual_code ?? '').trim()}
                              onClick={() => {
                                const codeVal = (manualCodeDrafts[it.item_id] ?? it.override?.manual_code ?? '').trim()
                                updateItemScrapableConfirm(it, { manual_code: codeVal })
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
                                onChange={(e) => updateItemScrapableConfirm(it, { confirm_no_code: e.target.checked })}
                              />
                              确认无番号仍归入 01
                            </label>
                          </div>
                        )}
                      </div>
                    ))}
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
        </section>

        {/* 桌面右侧固定目标面板 */}
        <aside className="card inbox-target-panel" aria-label="目标去向设置">
          {renderTargetControls()}
        </aside>
      </div>

      {/* 手机端精简底栏 */}
      <div className="inbox-mobile-bar">
        <div style={{ minWidth: 0 }}>
          <div style={{ fontWeight: 700, fontSize: 14 }}>已选 <span className="num">{counts.selected}</span> 部</div>
          <div className="muted" style={{ fontSize: 12 }}>
            {needsTargetConfirm
              ? (targetCategory ? `${categoryShortLabel(targetCategory)} · 待确认` : '请选择去向')
              : categoryShortLabel(targetCategory)}
          </div>
        </div>
        <button
          ref={mobileTargetBtnRef}
          type="button"
          className="btn btn--primary"
          onClick={() => setShowTargetSheet(true)}
        >
          选择去向 <Icon name="arrow-right" size={15} />
        </button>
      </div>

      {/* 手机端目标选择底部抽屉 */}
      <ConfirmDialog
        open={showTargetSheet}
        variant="sheet"
        title="选择去向"
        onClose={() => setShowTargetSheet(false)}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {renderTargetControls()}
        </div>
      </ConfirmDialog>

      {/* 原目录树筛选抽屉 */}
      <ConfirmDialog
        open={showDirDrawer}
        title="按原目录筛选"
        subtitle="筛选只影响当前查看与整组勾选范围，不会清空已选草稿。"
        maxWidth={460}
        onClose={() => setShowDirDrawer(false)}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <button
            type="button"
            className={dirFilter === 'all' ? 'btn btn--primary' : 'btn'}
            style={{ justifyContent: 'space-between' }}
            onClick={() => {
              setDirFilter('all')
              setExpandedGroup('')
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
                setExpandedGroup('')
                setShowDirDrawer(false)
              }}
            >
              <span className="path-wrap" style={{ textAlign: 'left', fontSize: 13 }}>
                {privacyMode && !d.is_loose ? MASK_TEXT : d.label}
              </span>
              <span className="num">{d.count}</span>
            </button>
          ))}
        </div>
      </ConfirmDialog>

      {/* 全量重扫确认弹层 */}
      <ConfirmDialog
        open={confirmFullScanOpen}
        title="确认全量重扫 04_待整理_Inbox"
        subtitle="将重新核对目录下所有文件与配套信息（仍不计算视频内容哈希），在数千部文件或网络盘上耗时可能较长。"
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

      {/* 移动确认弹层（单次完整确认 + 文件名/从/到分行折行 + Esc 关闭） */}
      <ConfirmDialog
        open={Boolean(previewResult)}
        title={`确认移动 ${previewResult?.planned_video_count ?? 0} 部视频`}
        subtitle={
          previewResult
            ? `选中 ${previewResult.video_count} 部，移动 ${previewResult.planned_video_count ?? 0} 部，跳过 ${previewResult.skipped_video_count ?? 0} 部，另有 ${previewResult.companion_count} 个配套文件。`
            : undefined
        }
        maxWidth={860}
        onClose={() => clearPreviewState()}
        returnFocusRef={previewTriggerRef}
        footer={
          previewResult ? (
            <>
              <span className="muted" style={{ fontSize: 12.5 }}>
                {previewResult.conflict_policy === 'rename' ? '同名整组改名保留' : '同名默认跳过'} · 执行后可在「操作记录」整批回滚
              </span>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <button type="button" className="btn btn--sm" onClick={() => clearPreviewState()}>
                  返回调整
                </button>
                <button
                  type="button"
                  className="btn btn--primary btn--sm"
                  disabled={executing || savingDraft || busy || !previewResult.execution_enabled || (previewResult.planned_video_count ?? 0) <= 0}
                  onClick={() => void handleExecute()}
                >
                  {executing ? '提交中…' : `确认移动 ${previewResult.planned_video_count ?? 0} 部`}
                </button>
              </div>
            </>
          ) : null
        }
      >
        {previewResult && (
          <>
            {(previewResult.copy_files || 0) > 0 && (
              <div className="card" style={{ padding: '9px 12px', fontSize: 13, borderColor: 'var(--warning-border)', background: 'var(--warning-soft)', color: 'var(--warning)' }}>
                跨卷移动提醒：需复制 {previewResult.copy_files} 个文件，共 {formatSize(previewResult.copy_bytes || 0)}，耗时可能较长。
              </div>
            )}

            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
              {PREVIEW_STATUS_TABS.map((tab) => (
                <button
                  key={tab.key || '__all'}
                  type="button"
                  className={previewStatusFilter === tab.key ? 'btn btn--primary btn--sm' : 'btn btn--ghost btn--sm'}
                  disabled={loadingPreviewRows}
                  onClick={() => void loadPreviewPage(previewResult.preview_id, 0, tab.key)}
                >
                  {tab.label}
                </button>
              ))}
              <span className="muted num" style={{ fontSize: 12.5, marginLeft: 'auto' }}>
                {previewRowsTotal > 0
                  ? `共 ${previewRowsTotal} 条 · ${previewRowsOffset + 1}–${Math.min(previewRowsOffset + PREVIEW_PAGE_SIZE, previewRowsTotal)}`
                  : '0 条明细'}
              </span>
            </div>

            {loadingPreviewRows && <div className="muted" style={{ fontSize: 13, padding: 8 }}>正在加载明细…</div>}
            {!loadingPreviewRows && previewRows.map((row) => {
              const st = row.status || 'PLANNED'
              const showDetail = !privacyMode || Boolean(revealedIds[row.item_id])
              const badgeClass =
                st === 'PLANNED'
                  ? (row.renamed ? 'badge badge--retrying' : 'badge badge--success')
                  : st === 'REVIEW'
                    ? 'badge badge--conflict'
                    : 'badge badge--skipped'
              const badgeText =
                st === 'PLANNED'
                  ? (row.renamed ? '改名保留' : (row.move_mode === 'copy' ? '跨卷复制' : '快速移动'))
                  : st === 'REVIEW'
                    ? '冲突保留'
                    : '跳过'
              return (
                <div key={row.item_id} className="preview-row-card">
                  <div className="preview-row-card__head">
                    <span className="path-wrap" style={{ fontWeight: 600, flex: '1 1 180px' }}>
                      {showDetail ? fileNameFromRel(row.src_rel) : MASK_TEXT}
                    </span>
                    <span className={badgeClass}>{badgeText}</span>
                    {row.override_applied && <span className="badge badge--planned">单片覆盖</span>}
                    {!showDetail && (
                      <button type="button" className="btn btn--ghost btn--sm" onClick={() => revealItem(row.item_id)}>
                        显示详情
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn btn--ghost btn--sm"
                      disabled={savingDraft || loadingPreview || executing}
                      onClick={() => void handleExcludeAndRepreview(row.item_id)}
                    >
                      排除并重预览
                    </button>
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
          </>
        )}
      </ConfirmDialog>

      {/* 视频只读预览弹窗 */}
      <ConfirmDialog
        open={Boolean(videoPreviewId)}
        title="待整理视频预览（只读）"
        maxWidth={840}
        onClose={() => setVideoPreviewId('')}
      >
        {videoPreviewId && (
          <video
            controls
            preload="metadata"
            src={api.peachInboxPreviewUrl(videoPreviewId)}
            style={{ width: '100%', maxHeight: '68vh', borderRadius: 8, background: '#000' }}
          />
        )}
      </ConfirmDialog>
    </div>
  )
}
