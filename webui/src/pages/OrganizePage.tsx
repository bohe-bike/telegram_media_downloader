import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, AuthRequiredError } from '../api/client'
import type {
  ChannelProfile,
  ConflictPolicy,
  MediaRule,
  OrganizeBackupsResponse,
  OrganizeEntry,
  OrganizeExecuteJob,
  OrganizePlan,
  OrganizeRules,
  OrganizeRuleType,
  PeachCategory,
} from '../api/types'
import { Icon } from '../components/Icon'
import { OrganizeBadge } from '../components/Badges'
import { OrganizeProfilesPanel } from '../components/OrganizeProfilesPanel'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { PathText } from '../components/PathText'
import { channelColor, fileKind, fileTag } from '../lib/format'
import { MASK_TEXT, usePrivacy } from '../lib/usePrivacy'

interface Props {
  onAuthRequired: () => void
  onCount: (n: number) => void
}

type SubView = 'plan' | 'profiles' | 'rules' | 'backups'

const PEACH_CATEGORIES: PeachCategory[] = [
  '01_可刮削影视',
  '02_素人_社媒',
  '03_动漫_3D',
  '04_待整理_Inbox',
  '99_图片_图集',
]

const PEACH_CATEGORY_LABELS: Record<PeachCategory, string> = {
  '01_可刮削影视': '01 可刮削',
  '02_素人_社媒': '02 素人/社媒',
  '03_动漫_3D': '03 动漫/3D',
  '04_待整理_Inbox': '04 待整理',
  '99_图片_图集': '99 图集',
}

function canSelectEntry(entry: OrganizeEntry, conflictPolicy: ConflictPolicy): boolean {
  if (entry.status !== 'planned') return false
  if (entry.action === 'move' && !entry.conflict) return true
  if (entry.conflict) {
    if (conflictPolicy === 'rename') return true
    if (conflictPolicy === 'dedupe' && entry.duplicate) return true
  }
  return false
}

function formatTs(ts: number): string {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  return d.toLocaleString('zh-CN', { hour12: false })
}

export function OrganizePage({ onAuthRequired, onCount }: Props) {
  const { privacyMode } = usePrivacy()
  const [view, setView] = useState<SubView>('plan')
  const [planLayout, setPlanLayout] = useState<'list' | 'grid'>('list')
  const [plan, setPlan] = useState<OrganizePlan | null>(null)
  const [folder, setFolder] = useState('all')
  const [profileFilter, setProfileFilter] = useState('all')
  const [styleFilter, setStyleFilter] = useState('all')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [toast, setToast] = useState('')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editAuthor, setEditAuthor] = useState('')
  const [saveAlias, setSaveAlias] = useState(false)
  const [saveChannelRule, setSaveChannelRule] = useState(false)
  const [bulkAuthor, setBulkAuthor] = useState('')
  const [bulkSavePattern, setBulkSavePattern] = useState(false)
  const [bulkPatternText, setBulkPatternText] = useState('')
  const [revealBulkFields, setRevealBulkFields] = useState(false)

  useEffect(() => {
    if (privacyMode) setRevealBulkFields(false)
  }, [privacyMode])
  const [conflictPolicy, setConflictPolicy] = useState<ConflictPolicy>('skip')
  const [fallbackTagError, setFallbackTagError] = useState(false)
  const [job, setJob] = useState<OrganizeExecuteJob | null>(null)

  // 媒体预览 Dock 状态
  const [previewEntry, setPreviewEntry] = useState<OrganizeEntry | null>(null)
  const [quickAuthor, setQuickAuthor] = useState('')

  // 确认弹窗状态（替代原生 window.confirm，严格锁定待执行的 entry_ids）
  const [confirmExec, setConfirmExec] = useState<{
    title: string
    subtitle: string
    scopeHint: string
    ids: string[]
    entries: OrganizeEntry[]
    policy: ConflictPolicy | 'drop_source'
    confirmLabel: string
  } | null>(null)
  const [preselectedCount, setPreselectedCount] = useState(0)
  const userTouchedSelectionRef = useRef(false)
  const hasLoadedOnceRef = useRef(false)

  // 规则库状态
  const [rules, setRules] = useState<OrganizeRules | null>(null)
  const [newRuleType, setNewRuleType] = useState<OrganizeRuleType>('author_alias')
  const [newRuleKey, setNewRuleKey] = useState('')
  const [newRuleVal, setNewRuleVal] = useState('')

  // 备份回滚状态
  const [backups, setBackups] = useState<OrganizeBackupsResponse | null>(null)
  const [expandedBatch, setExpandedBatch] = useState<string | null>(null)

  const optionsInitRef = useRef(false)

  const loadPlan = useCallback(async (refresh = false) => {
    try {
      const data = refresh ? await api.refreshOrganizePlan() : await api.getOrganizePlan()
      setPlan(data)
      onCount(data.summary.move + data.summary.conflict + data.summary.pending)
      if (!optionsInitRef.current && data.options) {
        optionsInitRef.current = true
        setConflictPolicy(data.options.conflict_policy)
        setFallbackTagError(data.options.fallback_move_on_tag_error)
      }
      if (!hasLoadedOnceRef.current && !userTouchedSelectionRef.current) {
        hasLoadedOnceRef.current = true
        const preIds = data.entries
          .filter(
            (e) =>
              e.action === 'move' &&
              e.status === 'planned' &&
              !e.conflict &&
              (Boolean(e.author) ||
                e.rule_layout === 'flat' ||
                e.rule_layout === 'by_channel' ||
                (e.rule_layout === 'peach_vault' && !e.peach_review && e.peach_category !== '04_待整理_Inbox')),
          )
          .map((e) => e.id)
        setSelected(new Set(preIds))
        setPreselectedCount(preIds.length)
      } else {
        const validSet = new Set(data.entries.map((e) => e.id))
        setSelected((prev) => new Set(Array.from(prev).filter((id) => validSet.has(id))))
      }
      if (!refresh) {
        const st = await api.getOrganizeExecuteStatus().catch(() => null)
        if (st?.job?.running) {
          setJob(st.job)
          setBusy(true)
        }
      }
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
    } finally {
      setLoading(false)
    }
  }, [onAuthRequired, onCount])

  const loadRules = useCallback(async () => {
    try {
      const r = await api.getOrganizeRules()
      setRules(r)
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
    }
  }, [onAuthRequired])

  const loadBackups = useCallback(async () => {
    try {
      const b = await api.getOrganizeBackups()
      setBackups(b)
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
    }
  }, [onAuthRequired])

  useEffect(() => { loadPlan() }, [loadPlan])
  useEffect(() => {
    if (view === 'rules' || view === 'profiles') loadRules()
    else if (view === 'backups') loadBackups()
  }, [view, loadRules, loadBackups])

  // 后台异步执行进度轮询
  useEffect(() => {
    if (!job?.running) return
    let alive = true
    const poll = async () => {
      try {
        const st = await api.getOrganizeExecuteStatus()
        if (!alive) return
        setJob(st.job)
        setPlan(st.plan)
        onCount(st.plan.summary.move + st.plan.summary.conflict + st.plan.summary.pending)
        if (!st.job.running) {
          setBusy(false)
          setToast(st.job.message)
          setSelected(new Set())
        }
      } catch (e) {
        if (!alive) return
        if (e instanceof AuthRequiredError) onAuthRequired()
      }
    }
    const id = window.setInterval(poll, 400)
    return () => { alive = false; window.clearInterval(id) }
  }, [job?.running, onAuthRequired, onCount])

  const folders = useMemo(() => {
    if (!plan) return []
    return Array.from(new Set(plan.entries.map((e) => e.channel_folder || '下载根目录')))
  }, [plan])

  const knownAuthors = useMemo(() => plan?.known_authors ?? [], [plan])

  const styleGroups = useMemo(() => {
    if (!plan) return []
    const counts = new Map<string, number>()
    for (const e of plan.entries) {
      if (e.style_group) {
        counts.set(e.style_group, (counts.get(e.style_group) ?? 0) + 1)
      }
    }
    return Array.from(counts.entries()).sort((a, b) => b[1] - a[1])
  }, [plan])

  const profileOptions = useMemo(() => {
    if (!plan) return []
    const map = new Map<string, string>()
    for (const p of plan.channel_profiles ?? []) {
      map.set(p.id, p.name)
    }
    for (const e of plan.entries) {
      if (e.profile_id) map.set(e.profile_id, e.profile_name || e.profile_id)
    }
    return Array.from(map.entries())
  }, [plan])

  const conflictEntries = useMemo(
    () => (plan ? plan.entries.filter((e) => e.conflict && e.status === 'planned') : []),
    [plan],
  )
  const duplicateEntries = useMemo(
    () => conflictEntries.filter((e) => Boolean(e.duplicate)),
    [conflictEntries],
  )

  const filtered = useMemo(() => {
    if (!plan) return []
    return plan.entries.filter((e) => {
      if (folder !== 'all' && (e.channel_folder || '下载根目录') !== folder) return false
      if (profileFilter === '__default__' && e.profile_id) return false
      if (profileFilter !== 'all' && profileFilter !== '__default__' && e.profile_id !== profileFilter) return false
      if (styleFilter === 'unconfirmed') {
        return (
          ((e.rule_layout || 'by_author') === 'by_author' && !e.author && e.status === 'planned') ||
          (e.rule_layout === 'peach_vault' && (Boolean(e.peach_review) || e.peach_category === '04_待整理_Inbox') && e.status === 'planned')
        )
      }
      if (styleFilter === 'conflict') {
        return e.conflict && e.status === 'planned'
      }
      if (styleFilter === 'duplicate') {
        return e.conflict && Boolean(e.duplicate) && e.status === 'planned'
      }
      if (styleFilter === 'video') return e.kind === 'video'
      if (styleFilter === 'audio') return e.kind === 'audio'
      if (styleFilter.startsWith('style:')) return e.style_group === styleFilter.slice(6)
      return true
    })
  }, [plan, folder, profileFilter, styleFilter])

  const selectable = useMemo(
    () => filtered.filter((e) => canSelectEntry(e, conflictPolicy)),
    [filtered, conflictPolicy],
  )
  const filteredConflictEntries = useMemo(
    () => filtered.filter((e) => e.conflict && e.status === 'planned'),
    [filtered],
  )
  const filteredDuplicateEntries = useMemo(
    () => filteredConflictEntries.filter((e) => Boolean(e.duplicate)),
    [filteredConflictEntries],
  )
  const visibleSelectedEntries = useMemo(
    () => selectable.filter((e) => selected.has(e.id)),
    [selectable, selected],
  )
  const visibleSelectedIds = useMemo(
    () => visibleSelectedEntries.map((e) => e.id),
    [visibleSelectedEntries],
  )
  const selectedSuggestedPattern = useMemo(() => {
    const pats = new Set(
      selectable
        .filter((e) => selected.has(e.id) && e.suggested_pattern)
        .map((e) => e.suggested_pattern as string),
    )
    return pats.size === 1 ? Array.from(pats)[0] : ''
  }, [selectable, selected])

  useEffect(() => {
    if (selectedSuggestedPattern) {
      setBulkPatternText(selectedSuggestedPattern)
    } else if (visibleSelectedIds.length === 0) {
      setBulkPatternText('')
      setBulkSavePattern(false)
    }
  }, [selectedSuggestedPattern, visibleSelectedIds.length])
  const allSelected = selectable.length > 0 && visibleSelectedIds.length === selectable.length

  function toggleOne(id: string) {
    userTouchedSelectionRef.current = true
    setPreselectedCount(0)
    setSelected((prev) => {
      const next = new Set(prev)
      next.has(id) ? next.delete(id) : next.add(id)
      return next
    })
  }
  function toggleAll() {
    userTouchedSelectionRef.current = true
    setPreselectedCount(0)
    setSelected((prev) => {
      const next = new Set(prev)
      if (allSelected) selectable.forEach((e) => next.delete(e.id))
      else selectable.forEach((e) => next.add(e.id))
      return next
    })
  }
  function selectCurrentFiltered() {
    userTouchedSelectionRef.current = true
    setPreselectedCount(0)
    setSelected((prev) => {
      const next = new Set(prev)
      selectable.forEach((e) => next.add(e.id))
      return next
    })
  }
  function clearSelection() {
    userTouchedSelectionRef.current = true
    setPreselectedCount(0)
    setSelected(new Set())
  }

  function startEdit(entry: OrganizeEntry) {
    setEditingId(entry.id)
    setEditAuthor(entry.author || '')
    setSaveAlias(false)
    setSaveChannelRule(false)
  }

  function cancelEdit() {
    setEditingId(null)
    setEditAuthor('')
    setSaveAlias(false)
    setSaveChannelRule(false)
  }

  function openPreview(entry: OrganizeEntry) {
    setPreviewEntry(entry)
    setQuickAuthor(entry.author || '')
  }

  async function handleChangePeachCategory(entry: OrganizeEntry, category: PeachCategory) {
    setBusy(true)
    setToast('')
    try {
      const res = await api.updateOrganizeEntryCategory(entry.id, category)
      setToast(res.message)
      setPlan(res.plan)
      onCount(res.plan.summary.move + res.plan.summary.conflict + res.plan.summary.pending)
      if (res.entry && res.entry.status === 'planned' && !res.entry.conflict) {
        setSelected((prev) => {
          const next = new Set(prev)
          next.delete(entry.id)
          next.add(res.entry!.id)
          return next
        })
      }
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('修改 Peach 分类失败')
    } finally {
      setBusy(false)
    }
  }

  async function applyAuthorUpdate(
    entry: OrganizeEntry,
    authorValue: string,
    opts?: { alias?: string; channelRule?: boolean },
  ) {
    setBusy(true)
    setToast('')
    try {
      const res = await api.updateOrganizeEntry({
        entry_id: entry.id,
        author: authorValue.trim(),
        save_alias: opts?.alias || '',
        save_channel_rule: Boolean(opts?.channelRule),
      })
      setToast(res.message)
      setPlan(res.plan)
      onCount(res.plan.summary.move + res.plan.summary.conflict + res.plan.summary.pending)
      const validIds = new Set(
        res.plan.entries
          .filter((e) => canSelectEntry(e, conflictPolicy))
          .map((e) => e.id),
      )
      setSelected((prev) => {
        const next = new Set(Array.from(prev).filter((id) => validIds.has(id)))
        if (res.entry && res.entry.author && validIds.has(res.entry.id)) {
          next.add(res.entry.id)
        }
        return next
      })
      if (previewEntry && previewEntry.id === entry.id && res.entry) {
        setPreviewEntry(res.entry)
        setQuickAuthor(res.entry.author || '')
      }
      return true
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('更新作者失败，请稍后重试')
      return false
    } finally {
      setBusy(false)
    }
  }

  async function submitEdit(entry: OrganizeEntry) {
    const trimmed = editAuthor.trim()
    const ok = await applyAuthorUpdate(entry, trimmed, {
      alias: saveAlias && entry.author && entry.author !== trimmed ? entry.author : '',
      channelRule: saveChannelRule && Boolean(entry.channel_folder) && Boolean(trimmed),
    })
    if (ok) cancelEdit()
  }

  async function submitBulkAssign(e: React.FormEvent) {
    e.preventDefault()
    if (visibleSelectedIds.length === 0) return
    setBusy(true)
    setToast('')
    try {
      const res = await api.bulkUpdateOrganizeEntries({
        entry_ids: visibleSelectedIds,
        author: bulkAuthor.trim(),
        save_pattern: bulkSavePattern ? bulkPatternText.trim() : '',
      })
      setToast(res.message)
      setPlan(res.plan)
      onCount(res.plan.summary.move + res.plan.summary.conflict + res.plan.summary.pending)
      const validIds = new Set(
        res.plan.entries
          .filter((item) => canSelectEntry(item, conflictPolicy))
          .map((item) => item.id),
      )
      setSelected((prev) => new Set(Array.from(prev).filter((id) => validIds.has(id))))
      if (res.ok) {
        setBulkAuthor('')
        setBulkSavePattern(false)
      }
    } catch (err) {
      if (err instanceof AuthRequiredError) onAuthRequired()
      else setToast('批量指定作者失败')
    } finally {
      setBusy(false)
    }
  }

  async function execute(ids: string[], overridePolicy?: ConflictPolicy | 'drop_source') {
    const cleanIds = Array.from(new Set(ids.filter(Boolean)))
    if (cleanIds.length === 0) {
      setToast('请先勾选要执行的整理项')
      return
    }
    setConfirmExec(null)
    setBusy(true)
    setToast('')
    setPreviewEntry(null)
    try {
      const res = await api.startExecuteOrganizePlan({
        entry_ids: cleanIds,
        conflict_policy: overridePolicy ?? conflictPolicy,
        fallback_move_on_tag_error: fallbackTagError,
      })
      setJob(res.job)
      setPlan(res.plan)
      onCount(res.plan.summary.move + res.plan.summary.conflict + res.plan.summary.pending)
      if (!res.started && !res.job?.running) {
        setToast(res.message)
        setBusy(false)
      }
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast(e instanceof Error ? e.message : '执行失败，请查看日志')
      setBusy(false)
    }
  }

  function policyLabel(p: ConflictPolicy | 'drop_source'): string {
    if (p === 'rename') return '重命名保留 / 重复去重'
    if (p === 'dedupe') return '仅清理完全重复源文件（自动备份）'
    if (p === 'drop_source') return '保留库内文件并备份移除源文件'
    return '冲突跳过（默认）'
  }

  function recoveryTargetLabel(entry: OrganizeEntry, policy: ConflictPolicy | 'drop_source'): string {
    if (policy === 'drop_source' || (policy === 'dedupe' && entry.duplicate)) {
      return entry.rule_layout === 'peach_vault'
        ? '移入 Peach 回收站（回退时备份至 .organize_backup），具体恢复位置以执行结果为准'
        : '备份至 .organize_backup 并移除源文件'
    }
    if (policy === 'rename' && entry.duplicate) {
      return entry.rule_layout === 'peach_vault'
        ? '内容一致将去重移入 Peach 回收站（回退时备份至 .organize_backup）'
        : '内容一致将去重并备份至 .organize_backup'
    }
    if (policy === 'rename' && entry.conflict) {
      return `${entry.target || '目标位置'}（内容不同则重命名为「文件名 (1)」保留两份；若实测相同则去重）`
    }
    return entry.target || '规则跳过'
  }

  function openExecutePreview() {
    if (visibleSelectedEntries.length === 0) {
      setToast('请先勾选要入库的项目')
      return
    }
    setConfirmExec({
      title: `确认执行已选 ${visibleSelectedEntries.length} 项`,
      subtitle: `冲突策略：${policyLabel(conflictPolicy)}。${conflictPolicy === 'rename' ? '若实测内容相同将自动走去重（回收站或备份），不同内容则重命名保留。' : ''}`,
      scopeHint: `仅提交当前已勾选的 ${visibleSelectedEntries.length} 项，不会扩大到未勾选项`,
      ids: visibleSelectedEntries.map((e) => e.id),
      entries: visibleSelectedEntries,
      policy: conflictPolicy,
      confirmLabel: `确认执行 ${visibleSelectedEntries.length} 项`,
    })
  }

  function handleDropSource(entry: OrganizeEntry) {
    setConfirmExec({
      title: '确认移除待整理源文件',
      subtitle: entry.rule_layout === 'peach_vault'
        ? '保留库内已有文件，源文件优先移入 Peach 回收站（回退时备份至 .organize_backup），实际恢复位置以执行结果为准。'
        : '保留库内已有文件，源文件将备份到 .organize_backup，可随时回滚。',
      scopeHint: '仅处理上方这一条文件',
      ids: [entry.id],
      entries: [entry],
      policy: 'drop_source',
      confirmLabel: '确认移除源文件',
    })
  }

  function openSingleDedupeConfirm(entry: OrganizeEntry) {
    setConfirmExec({
      title: '确认清理重复源文件',
      subtitle: entry.rule_layout === 'peach_vault'
        ? '已检测到完全重复，库内已有文件保留不动；源文件优先移入 Peach 回收站（回退时备份至 .organize_backup），实际恢复位置以执行结果为准。'
        : '已检测到完全重复，库内已有文件保留不动；源文件将备份至 .organize_backup 后移除。',
      scopeHint: '仅处理上方这一条完全重复项',
      ids: [entry.id],
      entries: [entry],
      policy: 'dedupe',
      confirmLabel: '确认清理重复副本',
    })
  }

  function openSingleRenameConfirm(entry: OrganizeEntry) {
    setConfirmExec({
      title: '确认重命名保留两份',
      subtitle: entry.rule_layout === 'peach_vault'
        ? '内容不同将重命名为「文件名 (1)」保留两份；若执行时检测到内容相同将自动去重并移入 Peach 回收站（回退时备份至 .organize_backup）。'
        : '内容不同将重命名为「文件名 (1)」保留两份；若执行时检测到内容相同将自动去重并备份至 .organize_backup。',
      scopeHint: '仅处理上方这一条文件',
      ids: [entry.id],
      entries: [entry],
      policy: 'rename',
      confirmLabel: '确认执行',
    })
  }

  function batchBackupSubtitle(entries: OrganizeEntry[], kind: 'dedupe' | 'rename'): string {
    const hasPeach = entries.some((e) => e.rule_layout === 'peach_vault')
    const hasOrdinary = entries.some((e) => e.rule_layout !== 'peach_vault')
    if (kind === 'dedupe') {
      if (hasPeach && hasOrdinary) {
        return '仅处理当前筛选范围内的完全重复源文件：Peach 规则优先移入 Peach 回收站，普通规则备份至 .organize_backup，具体以每条结果为准，库内文件不受影响。'
      }
      if (hasPeach) {
        return '仅处理当前筛选范围内的完全重复源文件：优先移入 Peach 回收站（回退时备份至 .organize_backup），库内文件不受影响。'
      }
      return '仅处理当前筛选范围内的完全重复源文件：将备份至 .organize_backup 后移除，可随时回滚，库内文件不受影响。'
    }
    if (hasPeach && hasOrdinary) {
      return '相同内容将自动去重（Peach 规则优先移入 Peach 回收站，普通规则备份至 .organize_backup，具体以每条结果为准），不同内容重命名为「文件名 (1)」保留两份。'
    }
    if (hasPeach) {
      return '相同内容将自动去重（优先移入 Peach 回收站，回退时备份至 .organize_backup），不同内容重命名为「文件名 (1)」保留两份。'
    }
    return '相同内容将自动去重（备份至 .organize_backup，可随时回滚），不同内容重命名为「文件名 (1)」保留两份。'
  }

  function handleCleanupFilteredDuplicates() {
    if (filteredDuplicateEntries.length === 0) return
    setConfirmExec({
      title: `确认清理当前筛选重复 ${filteredDuplicateEntries.length} 项`,
      subtitle: batchBackupSubtitle(filteredDuplicateEntries, 'dedupe'),
      scopeHint: `按当前筛选范围提交 ${filteredDuplicateEntries.length} 项（可能包含未勾选的同筛选冲突项），请核对上方清单`,
      ids: filteredDuplicateEntries.map((e) => e.id),
      entries: filteredDuplicateEntries,
      policy: 'dedupe',
      confirmLabel: `确认清理 ${filteredDuplicateEntries.length} 项`,
    })
  }

  function handleRenameFilteredConflicts() {
    if (filteredConflictEntries.length === 0) return
    setConfirmExec({
      title: `确认处理当前筛选冲突 ${filteredConflictEntries.length} 项`,
      subtitle: batchBackupSubtitle(filteredConflictEntries, 'rename'),
      scopeHint: `按当前筛选范围提交 ${filteredConflictEntries.length} 项（可能包含未勾选的同筛选冲突项），请核对上方清单`,
      ids: filteredConflictEntries.map((e) => e.id),
      entries: filteredConflictEntries,
      policy: 'rename',
      confirmLabel: `确认处理 ${filteredConflictEntries.length} 项`,
    })
  }

  async function refresh() {
    setBusy(true)
    try {
      if (view === 'plan') await loadPlan(true)
      else if (view === 'rules' || view === 'profiles') await loadRules()
      else await loadBackups()
    } finally {
      setBusy(false)
    }
  }

  async function handleSaveProfiles(mediaRules: MediaRule[], channelProfiles: ChannelProfile[]): Promise<boolean> {
    setBusy(true)
    setToast('')
    try {
      const res = await api.saveOrganizeProfiles({
        media_rules: mediaRules,
        channel_profiles: channelProfiles,
      })
      setToast(res.message)
      if (res.ok) {
        setRules(res.rules)
        setPlan(res.plan)
        onCount(res.plan.summary.move + res.plan.summary.conflict + res.plan.summary.pending)
        if (!hasLoadedOnceRef.current && !userTouchedSelectionRef.current) {
          hasLoadedOnceRef.current = true
          const preIds = res.plan.entries
            .filter(
              (e) =>
                e.action === 'move' &&
                e.status === 'planned' &&
                !e.conflict &&
                (Boolean(e.author) ||
                  e.rule_layout === 'flat' ||
                  e.rule_layout === 'by_channel' ||
                  (e.rule_layout === 'peach_vault' && !e.peach_review && e.peach_category !== '04_待整理_Inbox')),
            )
            .map((e) => e.id)
          setSelected(new Set(preIds))
          setPreselectedCount(preIds.length)
        } else {
          const validSet = new Set(res.plan.entries.map((e) => e.id))
          setSelected((prev) => new Set(Array.from(prev).filter((id) => validSet.has(id))))
        }
        return true
      }
      return false
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('保存频道方案与规则失败')
      return false
    } finally {
      setBusy(false)
    }
  }

  async function handleAddRule(e: React.FormEvent) {
    e.preventDefault()
    if (!newRuleKey.trim() || !newRuleVal.trim()) return
    setBusy(true)
    setToast('')
    try {
      const res = await api.saveOrganizeRule(newRuleType, newRuleKey.trim(), newRuleVal.trim())
      setRules(res.rules)
      setToast(res.message)
      setNewRuleKey('')
      setNewRuleVal('')
      await loadPlan(true)
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('保存规则失败')
    } finally {
      setBusy(false)
    }
  }

  async function handleDeleteRule(ruleType: OrganizeRuleType, key: string) {
    setBusy(true)
    setToast('')
    try {
      const res = await api.deleteOrganizeRule(ruleType, key)
      setRules(res.rules)
      setToast(res.message)
      await loadPlan(true)
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('删除规则失败')
    } finally {
      setBusy(false)
    }
  }

  async function handleRollback(batchId: string) {
    if (!window.confirm(`确认将批次 ${batchId} 回滚到整理前的位置？`)) return
    setBusy(true)
    setToast('')
    try {
      const res = await api.rollbackOrganizeBackup(batchId)
      setBackups(res.backups)
      setToast(res.message)
      await loadPlan(true)
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('回滚失败')
    } finally {
      setBusy(false)
    }
  }

  async function handleCleanupBackup(payload: { batch_id?: string; older_than_days?: number }, confirmText: string) {
    if (!window.confirm(confirmText)) return
    setBusy(true)
    setToast('')
    try {
      const res = await api.cleanupOrganizeBackups(payload)
      setBackups(res.backups)
      setToast(res.message)
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('清理备份失败')
    } finally {
      setBusy(false)
    }
  }

  const summary = plan?.summary
  const aliasEntries = Object.entries(rules?.author_aliases ?? {})
  const channelEntries = Object.entries(rules?.channel_authors ?? {})
  const patternEntries = Object.entries(rules?.pattern_rules ?? {})
  const ffmpegAvailable = Boolean(plan?.options?.ffmpeg_available)

  return (
    <div style={{ paddingBottom: previewEntry ? 140 : 0 }}>
      <div className="topbar">
        <div className="topbar__title">
          <span className="hud-kicker">文件归档</span>
          <h1>整理计划</h1>
          <p>VERIFY &amp; ARCHIVE · PREVIEW · RULES · BACKUP ROLLBACK</p>
        </div>
        <div className="topbar__spacer" />
        {plan && !plan.enabled && (
          <span className="badge badge--skipped"><i className="dot" />未启用</span>
        )}
        {plan?.enabled && plan.options?.remote_mount_mode && (
          <span className={`badge ${plan.mount_health?.ok === false ? 'badge--failed' : 'badge--planned'}`}>
            <i className="dot" />
            {plan.mount_health?.ok === false ? '远程挂载异常' : '远程挂载模式'}
          </span>
        )}
        <button className="btn btn--sm" onClick={refresh} disabled={busy}>
          <Icon name="refresh" size={14} /> 刷新
        </button>
      </div>

      <div className="subnav" role="tablist">
        <button className={`subnav__btn ${view === 'plan' ? 'is-active' : ''}`} onClick={() => setView('plan')}>
          整理计划 [{plan?.entries.length ?? 0}]
        </button>
        <button className={`subnav__btn ${view === 'profiles' ? 'is-active' : ''}`} onClick={() => setView('profiles')}>
          频道规则 [{plan?.channel_profiles?.length ?? rules?.channel_profiles?.length ?? 0}]
        </button>
        <button className={`subnav__btn ${view === 'rules' ? 'is-active' : ''}`} onClick={() => setView('rules')}>
          别名与模板
        </button>
        <button className={`subnav__btn ${view === 'backups' ? 'is-active' : ''}`} onClick={() => setView('backups')}>
          备份与回滚
        </button>
      </div>

      {toast && view !== 'plan' && (
        <div className="card mono" style={{ padding: '10px 16px', marginBottom: 16, fontSize: 12, color: 'var(--accent)' }}>
          {toast}
        </div>
      )}

      {/* ==================== VIEW 1: PLAN ==================== */}
      {view === 'plan' && (
        <>
          {plan && !plan.enabled && (
            <div className="card" style={{ padding: '20px 24px', color: 'var(--text-muted)' }}>
              整理引擎未启用。请在「系统设置」页开启整理并填写同步库根目录（<code className="mono" style={{ color: 'var(--accent)' }}>sync_root</code>）。
            </div>
          )}

          {plan?.mount_health && !plan.mount_health.ok && (
            <div className="card" style={{ padding: '12px 18px', marginBottom: 16, color: 'var(--danger)', borderColor: 'var(--danger)' }}>
              [MOUNT BLOCKED] {plan.mount_health.error}
            </div>
          )}

          {plan?.warning && plan?.mount_health?.ok !== false && (
            <div className="card" style={{ padding: '12px 18px', marginBottom: 16, color: 'var(--warning)', borderColor: 'var(--warning)' }}>
              [WARN] {plan.warning}
            </div>
          )}

          {plan?.enabled && (
            <>
              <div className="summary-bar">
                <button
                  type="button"
                  className="hud-chip"
                  style={{ cursor: 'pointer', borderColor: styleFilter === 'all' ? 'var(--accent)' : undefined }}
                  onClick={() => setStyleFilter('all')}
                  title="显示全部条目"
                >
                  <i className="hud-chip__dot" style={{ background: 'var(--accent)' }} />待执行 <b>{summary?.move ?? 0}</b>
                </button>
                <button
                  type="button"
                  className="hud-chip"
                  style={{ cursor: 'pointer', borderColor: styleFilter === 'conflict' ? 'var(--warning)' : undefined }}
                  onClick={() => setStyleFilter((v) => (v === 'conflict' ? 'all' : 'conflict'))}
                  title="点击只看同名冲突项"
                >
                  <i className="hud-chip__dot" style={{ background: 'var(--warning)' }} />冲突 <b>{summary?.conflict ?? 0}</b>
                </button>
                <button
                  type="button"
                  className="hud-chip"
                  style={{ cursor: 'pointer', borderColor: styleFilter === 'unconfirmed' ? 'var(--text-muted)' : undefined }}
                  onClick={() => setStyleFilter((v) => (v === 'unconfirmed' ? 'all' : 'unconfirmed'))}
                  title="点击只看未识别作者项"
                >
                  <i className="hud-chip__dot" style={{ background: 'var(--text-faint)' }} />未整理 <b>{summary?.pending ?? 0}</b>
                </button>
                <span className="hud-chip"><i className="hud-chip__dot" style={{ background: 'var(--success)' }} />已执行 <b>{summary?.done ?? 0}</b></span>
                <span className="hud-chip"><i className="hud-chip__dot" style={{ background: 'var(--danger)' }} />失败 <b>{summary?.failed ?? 0}</b></span>
              </div>

              {filteredConflictEntries.length > 0 && (
                <div
                  className="card"
                  style={{
                    padding: '10px 14px',
                    marginBottom: 12,
                    borderColor: 'var(--warning-border)',
                    background: 'var(--warning-soft)',
                    display: 'flex',
                    alignItems: 'center',
                    gap: 10,
                    flexWrap: 'wrap',
                    fontSize: 12.5,
                  }}
                >
                  <span style={{ color: 'var(--warning)' }}>
                    当前筛选命中 {filteredConflictEntries.length} 个同名冲突
                    {filteredConflictEntries.length < conflictEntries.length ? `（全计划共 ${conflictEntries.length} 个）` : ''}
                    ，其中 {filteredDuplicateEntries.length} 个完全重复可安全清理
                  </span>
                  <span style={{ flex: 1 }} />
                  <button
                    type="button"
                    className="btn btn--ghost btn--sm"
                    style={{ height: 28, borderColor: 'var(--warning-border)', color: 'var(--warning)' }}
                    onClick={() => setStyleFilter((v) => (v === 'conflict' ? 'all' : 'conflict'))}
                  >
                    {styleFilter === 'conflict' ? '显示全部' : `只看冲突 (${conflictEntries.length})`}
                  </button>
                  {filteredDuplicateEntries.length > 0 && (
                    <button
                      type="button"
                      className="btn btn--sm"
                      style={{ height: 28, borderColor: 'var(--warning-border)', color: 'var(--warning)' }}
                      disabled={busy || plan?.mount_health?.ok === false}
                      onClick={handleCleanupFilteredDuplicates}
                    >
                      清理当前筛选重复 ({filteredDuplicateEntries.length})
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn--ghost btn--sm"
                    style={{ height: 28 }}
                    disabled={busy || plan?.mount_health?.ok === false}
                    onClick={handleRenameFilteredConflicts}
                  >
                    处理当前筛选冲突 ({filteredConflictEntries.length})
                  </button>
                </div>
              )}

              {job?.running && (
                <div className="card" style={{ padding: '14px 18px', marginBottom: 16 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, fontSize: 'var(--fs-sm)', gap: 8, flexWrap: 'wrap' }}>
                    <span>
                      <b className="display" style={{ color: 'var(--accent)' }}>后台整理中</b>
                      {job.current_file ? (
                        <span className="muted path-wrap" style={{ fontSize: 12 }}> · {privacyMode ? MASK_TEXT : job.current_file}</span>
                      ) : null}
                    </span>
                    <span className="mono muted" style={{ fontSize: 12 }}>
                      {job.completed} / {job.total}（OK {job.done} · SKIP {job.skipped} · ERR {job.failed}）
                    </span>
                  </div>
                  <div className="progress">
                    <div
                      className="progress__bar"
                      style={{ width: `${job.total > 0 ? Math.min(100, Math.round((job.completed / job.total) * 100)) : 0}%` }}
                    />
                  </div>
                </div>
              )}

              <div className="toolbar">
                <select className="field filter-select" value={folder} onChange={(e) => setFolder(e.target.value)} aria-label="按频道文件夹筛选">
                  <option value="all">全部频道文件夹 ({plan.entries.length})</option>
                  {folders.map((f, idx) => (
                    <option key={f} value={f}>{privacyMode ? `频道 ${idx + 1}` : f}</option>
                  ))}
                </select>
                {profileOptions.length > 0 && (
                  <select
                    className="field filter-select"
                    value={profileFilter}
                    onChange={(e) => setProfileFilter(e.target.value)}
                    title={privacyMode ? undefined : '按命中的频道整理方案筛选'}
                    aria-label="按整理方案筛选"
                  >
                    <option value="all">全部方案</option>
                    {profileOptions.map(([pid, pname], idx) => (
                      <option key={pid} value={pid}>{privacyMode ? `方案 ${idx + 1}` : `方案：${pname}`}</option>
                    ))}
                    <option value="__default__">默认规则（未命中方案）</option>
                  </select>
                )}
                <select
                  className="field filter-select"
                  value={styleFilter}
                  onChange={(e) => setStyleFilter(e.target.value)}
                  title={privacyMode ? undefined : '按媒体类型、待确认状态或命名风格聚类筛选'}
                  aria-label="按类型或状态筛选"
                >
                  <option value="all">全部条目 ({plan.entries.length})</option>
                  <option value="conflict">仅冲突项 ({conflictEntries.length})</option>
                  <option value="duplicate">完全重复可去重 ({duplicateEntries.length})</option>
                  <option value="unconfirmed">仅待确认作者 ({summary?.pending ?? 0})</option>
                  <option value="video">仅视频 (MP4/MOV)</option>
                  <option value="audio">仅音频 (MP3/FLAC)</option>
                  {styleGroups.map(([grp, cnt], idx) => (
                    <option key={grp} value={`style:${grp}`}>{privacyMode ? `分组 ${idx + 1} (${cnt})` : `${grp} (${cnt})`}</option>
                  ))}
                </select>
                <div style={{ display: 'inline-flex', border: '1px solid var(--line)' }}>
                  <button
                    type="button"
                    className={`btn btn--sm ${planLayout === 'list' ? 'btn--primary' : 'btn--ghost'}`}
                    style={{ border: 'none', height: 32 }}
                    onClick={() => setPlanLayout('list')}
                    title="表格列表视图"
                  >
                    <Icon name="list" size={13} /> 列表
                  </button>
                  <button
                    type="button"
                    className={`btn btn--sm ${planLayout === 'grid' ? 'btn--primary' : 'btn--ghost'}`}
                    style={{ border: 'none', height: 32 }}
                    onClick={() => setPlanLayout('grid')}
                    title="视频多帧缩略图 + 音频封面审阅墙"
                  >
                    <Icon name="grid" size={13} /> 缩略图墙
                  </button>
                </div>
                <select
                  className="field filter-select"
                  value={conflictPolicy}
                  disabled={busy}
                  onChange={(e) => setConflictPolicy(e.target.value as ConflictPolicy)}
                  title="同名目标文件处理策略"
                >
                  <option value="skip">冲突：跳过（默认）</option>
                  <option value="rename">冲突：重命名保留 / 重复去重</option>
                  <option value="dedupe">冲突：仅清理完全重复</option>
                </select>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)', cursor: 'pointer', whiteSpace: 'nowrap' }}>
                  <input
                    type="checkbox"
                    className="rowcheck"
                    checked={fallbackTagError}
                    disabled={busy}
                    onChange={(e) => setFallbackTagError(e.target.checked)}
                  />
                  标签失败仍移动
                </label>
                <span className="toolbar__spacer" />
                {toast && <span className="muted" style={{ fontSize: 12, color: 'var(--accent)' }}>{toast}</span>}
                {preselectedCount > 0 && selected.size > 0 && (
                  <span className="badge badge--planned" title="系统已自动预选高置信度条目，可随时清空">
                    系统预选 {preselectedCount} 项
                  </span>
                )}
                <button
                  type="button"
                  className="btn btn--ghost btn--sm"
                  disabled={busy || selectable.length === 0}
                  onClick={selectCurrentFiltered}
                >
                  选中当前筛选的 {selectable.length} 项
                </button>
                {selected.size > 0 && (
                  <button
                    type="button"
                    className="btn btn--ghost btn--sm"
                    disabled={busy}
                    onClick={clearSelection}
                  >
                    清空选择
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn--primary btn--sm"
                  disabled={busy || visibleSelectedIds.length === 0 || plan?.mount_health?.ok === false}
                  title={visibleSelectedIds.length === 0 ? '请先勾选要入库的项目' : '打开确认清单核对后再执行'}
                  onClick={openExecutePreview}
                >
                  {busy ? '执行中…' : `预览已选 ${visibleSelectedIds.length} 项`}
                  {!busy && <Icon name="arrow-right" size={14} />}
                </button>
              </div>

              {visibleSelectedIds.length > 0 && (
                <form className="card bulk-bar" onSubmit={submitBulkAssign}>
                  <span className="hud-kicker">批量指定 · 已选 {visibleSelectedIds.length} 项</span>
                  <input
                    className="field mono"
                    type={privacyMode && !revealBulkFields ? 'password' : 'text'}
                    autoComplete="off"
                    list={privacyMode ? undefined : 'organize-known-authors'}
                    style={{ width: 200, height: 32, fontSize: 12 }}
                    placeholder="输入或选择目标作者（留空重置）"
                    value={bulkAuthor}
                    onChange={(e) => setBulkAuthor(e.target.value)}
                  />
                  {privacyMode && (
                    <button
                      type="button"
                      className="btn btn--ghost btn--sm"
                      style={{ height: 32 }}
                      onClick={() => setRevealBulkFields((v) => !v)}
                    >
                      <Icon name={revealBulkFields ? 'eye-off' : 'eye'} size={13} />
                      {revealBulkFields ? '隐藏' : '显示'}
                    </button>
                  )}
                  <label className="check-line" style={{ fontSize: 12 }}>
                    <input
                      type="checkbox"
                      className="rowcheck"
                      checked={bulkSavePattern}
                      onChange={(e) => setBulkSavePattern(e.target.checked)}
                    />
                    同时保存命名模板正则
                  </label>
                  {bulkSavePattern && (
                    <input
                      className="field mono"
                      type={privacyMode && !revealBulkFields ? 'password' : 'text'}
                      autoComplete="off"
                      style={{ width: 240, height: 32, fontSize: 12 }}
                      placeholder="例如 ^ASMR剧情.*【Hires"
                      value={bulkPatternText}
                      onChange={(e) => setBulkPatternText(e.target.value)}
                    />
                  )}
                  <button type="submit" className="btn btn--primary btn--sm" style={{ height: 32 }} disabled={busy}>
                    <Icon name="check-circle" size={13} /> 批量指派作者
                  </button>
                  <button
                    type="button"
                    className="btn btn--ghost btn--sm"
                    style={{ height: 32 }}
                    onClick={clearSelection}
                  >
                    取消全选
                  </button>
                </form>
              )}

              <datalist id="organize-known-authors">
                {!privacyMode && knownAuthors.map((name) => (
                  <option key={name} value={name} />
                ))}
              </datalist>

              {planLayout === 'grid' ? (
                <>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 12, flexWrap: 'wrap' }}>
                    <label className="check-line" style={{ fontSize: 12 }}>
                      <input type="checkbox" className="rowcheck" checked={allSelected} onChange={toggleAll} />
                      全选当前筛选 ({selectable.length} 项)
                    </label>
                    <span className="mono muted" style={{ fontSize: 11 }}>
                      {ffmpegAvailable
                        ? '缩略图模式（已启用三帧快览）'
                        : '缩略图模式（浏览器原生预览；安装 ffmpeg 可启用三帧快览）'}
                    </span>
                  </div>
                  {loading ? (
                    <div className="card empty">正在生成整理计划…</div>
                  ) : filtered.length === 0 ? (
                    <div className="card empty">当前筛选没有待整理条目</div>
                  ) : (
                    <div className="thumb-grid">
                      {filtered.map((entry: OrganizeEntry) => {
                        const canSelect = canSelectEntry(entry, conflictPolicy)
                        const isChecked = selected.has(entry.id)
                        return (
                          <div key={entry.id} className={`card thumb-card ${isChecked ? 'is-selected' : ''}`}>
                            <div className="thumb-card__head">
                              <input
                                type="checkbox"
                                className="rowcheck"
                                disabled={!canSelect}
                                checked={isChecked}
                                onChange={() => toggleOne(entry.id)}
                                style={{ opacity: canSelect ? 1 : 0.28 }}
                              />
                              <span className={`fname__ic ${fileKind(entry.filename)}`}>{fileTag(entry.filename)}</span>
                              {entry.style_group && (
                                <span
                                  className="mono"
                                  style={{
                                    fontSize: 10,
                                    color: 'var(--accent)',
                                    border: '1px solid var(--line)',
                                    padding: '1px 6px',
                                    overflow: 'hidden',
                                    textOverflow: 'ellipsis',
                                    whiteSpace: 'nowrap',
                                    maxWidth: 165,
                                  }}
                                  title={privacyMode ? undefined : entry.style_group}
                                >
                                  {privacyMode ? MASK_TEXT : entry.style_group}
                                </span>
                              )}
                              <span style={{ flex: 1 }} />
                              <OrganizeBadge
                                status={entry.status}
                                conflict={entry.conflict}
                                duplicate={entry.duplicate}
                                action={entry.action}
                                author={entry.author}
                                ruleLayout={entry.rule_layout}
                              />
                            </div>

                            <div onClick={() => canSelect && toggleOne(entry.id)} style={{ cursor: canSelect ? 'pointer' : 'default' }}>
                              {privacyMode ? (
                                <div className="thumb-strip" style={{ gridTemplateColumns: '1fr' }}>
                                  <div className="thumb-slot" style={{ aspectRatio: '16 / 9' }}>
                                    <span className="muted" style={{ fontSize: 12, display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                                      <Icon name="eye-off" size={14} /> 隐私模式已隐藏
                                    </span>
                                  </div>
                                </div>
                              ) : (
                                <MediaThumbStrip entry={entry} ffmpegAvailable={ffmpegAvailable} />
                              )}
                            </div>

                            <div className="thumb-card__title path-wrap" title={privacyMode ? undefined : entry.filename}>
                              {privacyMode ? MASK_TEXT : entry.filename}
                            </div>

                            <div className="thumb-card__foot">
                              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, minWidth: 0, overflow: 'hidden' }} title={privacyMode ? undefined : entry.reason}>
                                {entry.author ? (
                                  <>
                                    <i style={{ width: 6, height: 6, flexShrink: 0, transform: 'rotate(45deg)', background: channelColor(entry.author) }} />
                                    <span style={{ fontSize: 12, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                      {privacyMode ? MASK_TEXT : entry.author}
                                    </span>
                                    <span style={confStyle(entry.confidence)}>
                                      {entry.confidence.toFixed(2).replace(/0$/, '').replace(/\.$/, '')}
                                    </span>
                                  </>
                                ) : entry.rule_layout === 'peach_vault' ? (
                                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                                    {entry.status === 'planned' ? (
                                      <select
                                        className="field"
                                        style={{ height: 26, fontSize: 11, padding: '0 24px 0 8px', width: 'auto', minWidth: 116 }}
                                        value={entry.peach_category || '04_待整理_Inbox'}
                                        disabled={busy}
                                        onChange={(e) => handleChangePeachCategory(entry, e.target.value as PeachCategory)}
                                      >
                                        {PEACH_CATEGORIES.map((cat) => (
                                          <option key={cat} value={cat}>{PEACH_CATEGORY_LABELS[cat]}</option>
                                        ))}
                                      </select>
                                    ) : (
                                      <span className="badge badge--planned">
                                        {PEACH_CATEGORY_LABELS[entry.peach_category || '04_待整理_Inbox']}
                                      </span>
                                    )}
                                    {entry.peach_code && !privacyMode && (
                                      <span className="mono" style={{ fontSize: 10, color: 'var(--success)' }}>{entry.peach_code}</span>
                                    )}
                                    {entry.peach_review && (
                                      <span className="badge badge--conflict" style={{ height: 20, fontSize: 10 }}>待核对</span>
                                    )}
                                    {entry.peach_companions && entry.peach_companions.length > 0 && (
                                      <span className="mono muted" style={{ fontSize: 10 }}>+{entry.peach_companions.length}配套</span>
                                    )}
                                  </span>
                                ) : entry.rule_layout && entry.rule_layout !== 'by_author' ? (
                                  <span className="mono" style={{ fontSize: 11, color: 'var(--accent)' }}>
                                    {privacyMode ? layoutChipLabel(entry.rule_layout) : (entry.rule_name || layoutChipLabel(entry.rule_layout))}
                                  </span>
                                ) : (
                                  <span className="faint mono" style={{ fontSize: 11 }}>待确认</span>
                                )}
                              </span>
                              <div style={{ display: 'inline-flex', gap: 4, flexShrink: 0, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                                {entry.conflict && entry.status === 'planned' && (
                                  entry.duplicate ? (
                                    <button
                                      type="button"
                                      className="btn btn--sm"
                                      style={{ height: 24, padding: '0 8px', borderColor: 'var(--warning-border)', color: 'var(--warning)' }}
                                      disabled={busy}
                                      onClick={() => openSingleDedupeConfirm(entry)}
                                    >
                                      清理重复副本
                                    </button>
                                  ) : (
                                    <>
                                      <button
                                        type="button"
                                        className="btn btn--sm"
                                        style={{ height: 24, padding: '0 8px' }}
                                        disabled={busy}
                                        onClick={() => openSingleRenameConfirm(entry)}
                                      >
                                        重命名保留
                                      </button>
                                      <button
                                        type="button"
                                        className="btn btn--ghost btn--sm"
                                        style={{ height: 24, padding: '0 8px', color: 'var(--warning)' }}
                                        disabled={busy}
                                        onClick={() => handleDropSource(entry)}
                                      >
                                        删源留库
                                      </button>
                                    </>
                                  )
                                )}
                                <button
                                  type="button"
                                  className="btn btn--ghost btn--sm"
                                  style={{ height: 24, padding: '0 8px' }}
                                  onClick={() => openPreview(entry)}
                                >
                                  <Icon name="play" size={11} /> 预览
                                </button>
                                {entry.status === 'planned' && (
                                  <button
                                    type="button"
                                    className="btn btn--sm"
                                    style={{ height: 24, padding: '0 8px' }}
                                    onClick={() => {
                                      openPreview(entry)
                                      setQuickAuthor(entry.author || '')
                                    }}
                                  >
                                    <Icon name="edit" size={11} /> 作者
                                  </button>
                                )}
                              </div>
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  )}
                </>
              ) : (
              <div className="tablecard">
                <table className="tbl">
                  <thead>
                    <tr>
                      <th style={{ width: 42 }}>
                        <input type="checkbox" className="rowcheck" checked={allSelected} onChange={toggleAll} />
                      </th>
                      <th style={{ width: 92 }}>TYPE</th>
                      <th style={{ width: '13%' }}>频道</th>
                      <th style={{ width: '24%' }}>作者</th>
                      <th>目标路径</th>
                      <th style={{ width: 104 }}>STATUS</th>
                    </tr>
                  </thead>
                  <tbody>
                    {loading && (
                      <tr><td colSpan={6} className="empty">正在生成整理计划…</td></tr>
                    )}
                    {!loading && filtered.length === 0 && (
                      <tr><td colSpan={6} className="empty">没有待整理的条目</td></tr>
                    )}
                    {filtered.map((entry: OrganizeEntry) => {
                      const canSelect = canSelectEntry(entry, conflictPolicy)
                      const isEditing = editingId === entry.id
                      const trimmedEdit = editAuthor.trim()
                      const canSaveAlias = Boolean(entry.author && trimmedEdit && entry.author !== trimmedEdit)
                      const isPreviewing = previewEntry?.id === entry.id
                      return (
                        <tr key={entry.id}>
                          <td>
                            <input
                              type="checkbox"
                              className="rowcheck"
                              disabled={!canSelect}
                              checked={selected.has(entry.id)}
                              onChange={() => toggleOne(entry.id)}
                              style={{ opacity: canSelect ? 1 : 0.28 }}
                            />
                          </td>
                          <td>
                            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, whiteSpace: 'nowrap' }}>
                              <button
                                type="button"
                                className="btn btn--ghost btn--sm"
                                style={{
                                  height: 22,
                                  width: 24,
                                  padding: 0,
                                  justifyContent: 'center',
                                  color: isPreviewing ? 'var(--primary)' : 'var(--accent)',
                                  borderColor: isPreviewing ? 'var(--primary)' : 'var(--line-soft)',
                                }}
                                title="试听 / 预览媒体"
                                aria-label="试听或预览"
                                onClick={() => openPreview(entry)}
                              >
                                <Icon name="play" size={11} />
                              </button>
                              <span className={`fname__ic ${fileKind(entry.filename)}`}>{fileTag(entry.filename)}</span>
                            </span>
                          </td>
                          <td>
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                              <span className="chan">
                                <i className="chan__dot" style={{ background: channelColor(entry.channel_folder) }} />
                                <span className="chan__name">{privacyMode ? MASK_TEXT : (entry.channel_folder || '下载根目录')}</span>
                              </span>
                              {entry.profile_name && (
                                <span
                                  className="mono"
                                  style={{
                                    fontSize: 10,
                                    color: 'var(--accent)',
                                    opacity: 0.85,
                                    paddingLeft: 12,
                                  }}
                                  title={privacyMode ? undefined : (entry.rule_name ? `方案：${entry.profile_name} · 规则：${entry.rule_name}` : `方案：${entry.profile_name}`)}
                                >
                                  {privacyMode ? '已匹配方案' : entry.profile_name}
                                </span>
                              )}
                            </div>
                          </td>
                          <td style={{ paddingTop: isEditing ? 8 : undefined, paddingBottom: isEditing ? 8 : undefined }}>
                            {isEditing ? (
                              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                                <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                                  <input
                                    className="field mono"
                                    type={privacyMode ? 'password' : 'text'}
                                    list="organize-known-authors"
                                    value={editAuthor}
                                    onChange={(e) => setEditAuthor(e.target.value)}
                                    onKeyDown={(e) => {
                                      if (e.key === 'Enter') submitEdit(entry)
                                      else if (e.key === 'Escape') cancelEdit()
                                    }}
                                    placeholder="输入或选择作者（留空重置）"
                                    autoFocus
                                    style={{ height: 30, fontSize: 12, padding: '0 8px', minWidth: 120 }}
                                  />
                                  <button
                                    className="btn btn--primary btn--sm"
                                    style={{ height: 30 }}
                                    disabled={busy}
                                    onClick={() => submitEdit(entry)}
                                  >
                                    保存
                                  </button>
                                  <button
                                    className="btn btn--ghost btn--sm"
                                    style={{ height: 30 }}
                                    disabled={busy}
                                    onClick={cancelEdit}
                                  >
                                    取消
                                  </button>
                                </div>
                                {(canSaveAlias || (entry.channel_folder && trimmedEdit)) && (
                                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, fontSize: 11, color: 'var(--text-muted)' }}>
                                    {canSaveAlias && (
                                      <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, cursor: 'pointer' }}>
                                        <input
                                          type="checkbox"
                                          checked={saveAlias}
                                          onChange={(e) => setSaveAlias(e.target.checked)}
                                        />
                                        {privacyMode ? '记住别名映射' : `记住别名（${entry.author} → ${trimmedEdit}）`}
                                      </label>
                                    )}
                                    {entry.channel_folder && trimmedEdit && (
                                      <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, cursor: 'pointer' }}>
                                        <input
                                          type="checkbox"
                                          checked={saveChannelRule}
                                          onChange={(e) => setSaveChannelRule(e.target.checked)}
                                        />
                                        设为「{privacyMode ? MASK_TEXT : entry.channel_folder}」默认作者
                                      </label>
                                    )}
                                  </div>
                                )}
                              </div>
                            ) : (
                              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }} title={privacyMode ? undefined : entry.reason}>
                                {entry.author ? (
                                  <>
                                    <i style={{ width: 6, height: 6, display: 'inline-block', transform: 'rotate(45deg)', background: channelColor(entry.author) }} />
                                    {privacyMode ? MASK_TEXT : entry.author}
                                    <span style={confStyle(entry.confidence)}>
                                      {entry.confidence.toFixed(2).replace(/0$/, '').replace(/\.$/, '')}
                                    </span>
                                  </>
                                ) : entry.rule_layout === 'peach_vault' ? (
                                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                                    {entry.status === 'planned' ? (
                                      <select
                                        className="field"
                                        style={{ height: 26, fontSize: 11, padding: '0 24px 0 8px', width: 'auto', minWidth: 116 }}
                                        value={entry.peach_category || '04_待整理_Inbox'}
                                        disabled={busy}
                                        onChange={(e) => handleChangePeachCategory(entry, e.target.value as PeachCategory)}
                                      >
                                        {PEACH_CATEGORIES.map((cat) => (
                                          <option key={cat} value={cat}>{PEACH_CATEGORY_LABELS[cat]}</option>
                                        ))}
                                      </select>
                                    ) : (
                                      <span className="badge badge--planned">
                                        {PEACH_CATEGORY_LABELS[entry.peach_category || '04_待整理_Inbox']}
                                      </span>
                                    )}
                                    {entry.peach_code && !privacyMode && (
                                      <span className="mono" style={{ fontSize: 10, color: 'var(--success)' }}>{entry.peach_code}</span>
                                    )}
                                    {entry.peach_review && (
                                      <span className="badge badge--conflict" style={{ height: 20, fontSize: 10 }}>待核对</span>
                                    )}
                                    {entry.peach_companions && entry.peach_companions.length > 0 && (
                                      <span className="mono muted" style={{ fontSize: 10 }}>+{entry.peach_companions.length}配套</span>
                                    )}
                                  </span>
                                ) : entry.rule_layout && entry.rule_layout !== 'by_author' ? (
                                  <span
                                    className="mono"
                                    style={{
                                      fontSize: 11,
                                      padding: '1px 6px',
                                      border: '1px solid var(--line)',
                                      color: entry.rule_layout === 'skip' ? 'var(--text-faint)' : 'var(--accent)',
                                    }}
                                  >
                                    {privacyMode ? layoutChipLabel(entry.rule_layout) : (entry.rule_name || layoutChipLabel(entry.rule_layout))}
                                  </span>
                                ) : (
                                  <span className="faint mono" style={{ fontSize: 12 }}>待确认</span>
                                )}
                                {entry.status === 'planned' && entry.rule_layout !== 'peach_vault' && (
                                  <button
                                    type="button"
                                    className="btn btn--ghost btn--sm"
                                    style={{ height: 22, padding: '0 6px', borderColor: 'transparent', color: 'var(--text-faint)' }}
                                    title="修改作者"
                                    aria-label="修改作者"
                                    disabled={busy}
                                    onClick={() => startEdit(entry)}
                                  >
                                    <Icon name="edit" size={13} />
                                  </button>
                                )}
                              </span>
                            )}
                          </td>
                          <td>
                            <span className="path path-wrap" title={privacyMode ? undefined : (entry.target || entry.reason)}>
                              {privacyMode ? MASK_TEXT : renderPath(entry, (plan?.target_roots?.length ?? 0) > 1)}
                            </span>
                          </td>
                          <td title={privacyMode ? undefined : (entry.message || entry.reason)}>
                            <div style={{ display: 'inline-flex', flexDirection: 'column', alignItems: 'flex-start', gap: 4 }}>
                              <OrganizeBadge
                                status={entry.status}
                                conflict={entry.conflict}
                                duplicate={entry.duplicate}
                                action={entry.action}
                                author={entry.author}
                                ruleLayout={entry.rule_layout}
                              />
                              {entry.conflict && entry.status === 'planned' && (
                                <div style={{ display: 'inline-flex', gap: 4, flexWrap: 'wrap' }}>
                                  {entry.duplicate ? (
                                    <button
                                      type="button"
                                      className="btn btn--ghost btn--sm"
                                      style={{ height: 20, padding: '0 6px', fontSize: 10, borderColor: 'var(--warning-border)', color: 'var(--warning)' }}
                                      disabled={busy}
                                      title="已确认与库内文件一致，弹窗确认后清理重复源文件"
                                      onClick={() => openSingleDedupeConfirm(entry)}
                                    >
                                      清理重复副本
                                    </button>
                                  ) : (
                                    <>
                                      <button
                                        type="button"
                                        className="btn btn--ghost btn--sm"
                                        style={{ height: 20, padding: '0 6px', fontSize: 10, color: 'var(--warning)' }}
                                        disabled={busy}
                                        title="保留库内文件，弹窗确认后移除待整理源文件"
                                        onClick={() => handleDropSource(entry)}
                                      >
                                        删源留库
                                      </button>
                                      <button
                                        type="button"
                                        className="btn btn--ghost btn--sm"
                                        style={{ height: 20, padding: '0 6px', fontSize: 10 }}
                                        disabled={busy}
                                        title="内容不同时重命名为「文件名 (1)」保留两份（若实测相同将走去重）"
                                        onClick={() => openSingleRenameConfirm(entry)}
                                      >
                                        重命名保留
                                      </button>
                                    </>
                                  )}
                                </div>
                              )}
                            </div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
              )}
            </>
          )}
        </>
      )}

      {/* ==================== VIEW 2: PROFILES & MEDIA RULES ==================== */}
      {view === 'profiles' && (
        <OrganizeProfilesPanel
          initialRules={rules?.media_rules ?? plan?.media_rules ?? []}
          initialProfiles={rules?.channel_profiles ?? plan?.channel_profiles ?? []}
          availableChannels={rules?.available_channels ?? plan?.available_channels ?? []}
          defaultSyncRoot={plan?.sync_root ?? ''}
          busy={busy}
          onSave={handleSaveProfiles}
        />
      )}

      {/* ==================== VIEW 2: RULES ==================== */}
      {view === 'rules' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
          <form className="card" style={{ padding: '18px 20px' }} onSubmit={handleAddRule}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <span className="hud-kicker" style={{ marginRight: 6 }}>新增规则</span>
              <select
                className="field"
                style={{ width: 170, height: 34, fontSize: 12 }}
                value={newRuleType}
                onChange={(e) => setNewRuleType(e.target.value as OrganizeRuleType)}
              >
                <option value="author_alias">作者别名映射</option>
                <option value="channel_author">频道默认作者</option>
                <option value="pattern_rule">命名模板正则</option>
              </select>
              <input
                className="field mono"
                style={{ width: 240, height: 34, fontSize: 12 }}
                placeholder={
                  newRuleType === 'author_alias'
                    ? '别名（如 RealDada / btc）'
                    : newRuleType === 'channel_author'
                      ? '频道文件夹名'
                      : '正则（如 ^音频_ASMR.*Hi_Res）'
                }
                value={newRuleKey}
                onChange={(e) => setNewRuleKey(e.target.value)}
              />
              <span className="mono muted">→</span>
              <input
                className="field"
                list="organize-known-authors"
                style={{ width: 210, height: 34, fontSize: 12 }}
                placeholder="正式作者名"
                value={newRuleVal}
                onChange={(e) => setNewRuleVal(e.target.value)}
              />
              <button className="btn btn--primary btn--sm" type="submit" disabled={busy || !newRuleKey.trim() || !newRuleVal.trim()}>
                <Icon name="plus" size={14} /> 添加规则
              </button>
            </div>
          </form>

          <div className="settings-grid">
            <div className="tablecard">
              <table className="tbl">
                <thead>
                  <tr>
                    <th>作者别名</th>
                    <th>正式作者</th>
                    <th style={{ width: 70 }}>OP</th>
                  </tr>
                </thead>
                <tbody>
                  {aliasEntries.length === 0 && (
                    <tr><td colSpan={3} className="empty">暂无已保存的别名规则</td></tr>
                  )}
                  {aliasEntries.map(([alias, canonical]) => (
                    <tr key={alias}>
                      <td className="mono">{alias}</td>
                      <td style={{ color: 'var(--accent)' }}>{canonical}</td>
                      <td>
                        <button
                          type="button"
                          className="btn btn--ghost btn--sm"
                          style={{ height: 26, padding: '0 8px', color: 'var(--danger)' }}
                          disabled={busy}
                          onClick={() => handleDeleteRule('author_alias', alias)}
                        >
                          <Icon name="trash" size={13} />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="tablecard">
              <table className="tbl">
                <thead>
                  <tr>
                    <th>频道文件夹</th>
                    <th>默认作者</th>
                    <th style={{ width: 70 }}>OP</th>
                  </tr>
                </thead>
                <tbody>
                  {channelEntries.length === 0 && (
                    <tr><td colSpan={3} className="empty">暂无频道默认作者规则</td></tr>
                  )}
                  {channelEntries.map(([ch, canonical]) => (
                    <tr key={ch}>
                      <td>{ch}</td>
                      <td style={{ color: 'var(--accent)' }}>{canonical}</td>
                      <td>
                        <button
                          type="button"
                          className="btn btn--ghost btn--sm"
                          style={{ height: 26, padding: '0 8px', color: 'var(--danger)' }}
                          disabled={busy}
                          onClick={() => handleDeleteRule('channel_author', ch)}
                        >
                          <Icon name="trash" size={13} />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="tablecard">
            <table className="tbl">
              <thead>
                <tr>
                  <th>命名模板正则（命中文件名片段）</th>
                  <th>正式作者</th>
                  <th style={{ width: 70 }}>OP</th>
                </tr>
              </thead>
              <tbody>
                {patternEntries.length === 0 && (
                  <tr><td colSpan={3} className="empty">[ EMPTY // 暂无命名模板正则规则（可在计划页批量指派时自动生成） ]</td></tr>
                )}
                {patternEntries.map(([pat, canonical]) => (
                  <tr key={pat}>
                    <td className="mono" style={{ fontSize: 12 }}>{pat}</td>
                    <td style={{ color: 'var(--accent)' }}>{canonical}</td>
                    <td>
                      <button
                        type="button"
                        className="btn btn--ghost btn--sm"
                        style={{ height: 26, padding: '0 8px', color: 'var(--danger)' }}
                        disabled={busy}
                        onClick={() => handleDeleteRule('pattern_rule', pat)}
                      >
                        <Icon name="trash" size={13} />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* ==================== VIEW 3: BACKUPS ==================== */}
      {view === 'backups' && (
        <>
          <div className="toolbar">
            <span className="hud-chip">
              <i className="hud-chip__dot" style={{ background: 'var(--accent)' }} />
              备份总占用 <b>{backups?.total_size ?? '0 B'}</b>（{backups?.batches.length ?? 0} 批）
            </span>
            <span className="toolbar__spacer" />
            <button
              className="btn btn--sm"
              disabled={busy || !backups?.batches.length}
              onClick={() => handleCleanupBackup({ older_than_days: 7 }, '确认清理 7 天前的所有整理备份？')}
            >
              <Icon name="trash" size={14} /> 清理 7 天前
            </button>
            <button
              className="btn btn--danger btn--sm"
              disabled={busy || !backups?.batches.length}
              onClick={() => handleCleanupBackup({ older_than_days: 0 }, '确认清空全部整理备份？清空后将无法回滚历史批次。')}
            >
              <Icon name="trash" size={14} /> 清空全部备份
            </button>
          </div>

          <div className="tablecard">
            <table className="tbl">
              <thead>
                <tr>
                  <th>批次</th>
                  <th>时间</th>
                  <th>FILES</th>
                  <th>SIZE</th>
                  <th style={{ width: 210 }}>ACTIONS</th>
                </tr>
              </thead>
              <tbody>
                {(!backups || backups.batches.length === 0) && (
                  <tr><td colSpan={5} className="empty">当前没有整理备份记录</td></tr>
                )}
                {backups?.batches.map((b) => (
                  <Fragment key={b.batch_id}>
                    <tr>
                      <td className="mono" style={{ color: 'var(--accent)' }}>
                        <button
                          type="button"
                          className="btn btn--ghost btn--sm"
                          style={{ height: 24, padding: '0 6px', marginRight: 6 }}
                          onClick={() => setExpandedBatch(expandedBatch === b.batch_id ? null : b.batch_id)}
                        >
                          {expandedBatch === b.batch_id ? '−' : '+'}
                        </button>
                        {b.batch_id}
                      </td>
                      <td className="mono muted" style={{ fontSize: 12 }}>{formatTs(b.created_at)}</td>
                      <td className="num">{b.file_count}</td>
                      <td className="num muted">{b.total_size}</td>
                      <td>
                        <div style={{ display: 'flex', gap: 6 }}>
                          <button
                            type="button"
                            className="btn btn--sm"
                            style={{ height: 28 }}
                            disabled={busy || !b.has_manifest}
                            title={b.has_manifest ? '将本批文件还原到整理前路径' : '旧批次缺少 manifest.json，无法自动回滚'}
                            onClick={() => handleRollback(b.batch_id)}
                          >
                            <Icon name="rotate-ccw" size={13} /> 一键回滚
                          </button>
                          <button
                            type="button"
                            className="btn btn--ghost btn--sm"
                            style={{ height: 28, color: 'var(--danger)' }}
                            disabled={busy}
                            onClick={() => handleCleanupBackup({ batch_id: b.batch_id }, `确认删除备份批次 ${b.batch_id}？`)}
                          >
                            <Icon name="trash" size={13} />
                          </button>
                        </div>
                      </td>
                    </tr>
                    {expandedBatch === b.batch_id && (
                      <tr key={`${b.batch_id}-detail`}>
                        <td colSpan={5} style={{ padding: '10px 20px', background: 'var(--bg-elevated)', height: 'auto' }}>
                          {b.items.length === 0 ? (
                            <span className="faint mono" style={{ fontSize: 12 }}>无清单明细</span>
                          ) : (
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                              {b.items.map((it, i) => (
                                <div key={`${b.batch_id}-${i}`} className="mono" style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                                  <span style={{ color: 'var(--accent)', marginRight: 8 }}>[{it.mode.toUpperCase()}]</span>
                                  <b style={{ color: 'var(--text)' }}>{it.filename}</b>
                                  <span style={{ margin: '0 8px' }}>→</span>
                                  <span>{it.target}</span>
                                </div>
                              ))}
                            </div>
                          )}
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {/* ==================== FLOATING MEDIA PREVIEW DOCK ==================== */}
      {previewEntry && (
        <div className="preview-dock">
          <div className="preview-dock__head">
            <span className="hud-kicker">媒体预览</span>
            <span className={`fname__ic ${fileKind(previewEntry.filename)}`}>{fileTag(previewEntry.filename)}</span>
            <b style={{ fontSize: 13, maxWidth: 320, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={privacyMode ? undefined : previewEntry.filename}>
              {privacyMode ? MASK_TEXT : previewEntry.filename}
            </b>
            <span style={{ flex: 1 }} />
            {previewEntry.status === 'planned' && (
              <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                <input
                  className="field mono"
                  type={privacyMode ? 'password' : 'text'}
                  list="organize-known-authors"
                  value={quickAuthor}
                  onChange={(e) => setQuickAuthor(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') applyAuthorUpdate(previewEntry, quickAuthor)
                  }}
                  placeholder="听后直接输入作者，回车保存"
                  style={{ width: 200, height: 30, fontSize: 12 }}
                />
                <button
                  type="button"
                  className="btn btn--primary btn--sm"
                  style={{ height: 30 }}
                  disabled={busy}
                  onClick={() => applyAuthorUpdate(previewEntry, quickAuthor)}
                >
                  指定作者
                </button>
              </div>
            )}
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              style={{ height: 30, padding: '0 8px' }}
              onClick={() => setPreviewEntry(null)}
              aria-label="关闭预览"
            >
              <Icon name="x" size={14} />
            </button>
          </div>
          <div className="preview-dock__media">
            {privacyMode ? (
              <div className="muted" style={{ padding: 24, textAlign: 'center', fontSize: 13 }}>
                已开启全局隐私模式，关闭后可预览媒体内容
              </div>
            ) : previewEntry.kind === 'audio' ? (
              <audio key={previewEntry.id} controls autoPlay src={api.previewOrganizeUrl(previewEntry.id)} />
            ) : previewEntry.kind === 'image' ? (
              <img key={previewEntry.id} alt={previewEntry.filename} src={api.previewOrganizeUrl(previewEntry.id)} style={{ maxHeight: 280, maxWidth: '100%', objectFit: 'contain' }} />
            ) : (
              <video key={previewEntry.id} controls autoPlay src={api.previewOrganizeUrl(previewEntry.id)} />
            )}
          </div>
        </div>
      )}

      {/* 入库执行 / 冲突清理确认弹窗（严格展示本次提交的精确 entry_ids） */}
      <ConfirmDialog
        open={Boolean(confirmExec)}
        title={confirmExec?.title || ''}
        subtitle={confirmExec?.subtitle}
        maxWidth={820}
        onClose={() => setConfirmExec(null)}
        footer={
          confirmExec ? (
            <>
              <span className="muted" style={{ fontSize: 12.5 }}>
                {confirmExec.scopeHint}
              </span>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="btn btn--sm" onClick={() => setConfirmExec(null)}>
                  返回调整
                </button>
                <button
                  type="button"
                  className="btn btn--primary btn--sm"
                  disabled={busy || confirmExec.ids.length === 0}
                  onClick={() => void execute(confirmExec.ids, confirmExec.policy)}
                >
                  {confirmExec.confirmLabel}
                </button>
              </div>
            </>
          ) : null
        }
      >
        {confirmExec && confirmExec.entries.map((entry) => (
          <div key={entry.id} className="preview-row-card">
            <div className="preview-row-card__head">
              <span className="path-wrap" style={{ fontWeight: 600, flex: '1 1 200px' }}>
                {privacyMode ? MASK_TEXT : entry.filename}
              </span>
              {entry.conflict && (
                <span className="badge badge--conflict">{entry.duplicate ? '完全重复' : '同名冲突'}</span>
              )}
              <span className="badge badge--queued">{layoutChipLabel(entry.rule_layout || '')}</span>
            </div>
            <div className="preview-row-card__paths">
              <PathText label="从" value={entry.channel_folder || '下载根目录'} privacyMode={privacyMode} />
              <PathText
                label="到"
                value={recoveryTargetLabel(entry, confirmExec.policy)}
                privacyMode={privacyMode}
              />
            </div>
          </div>
        ))}
      </ConfirmDialog>
    </div>
  )
}

function MediaThumbStrip({ entry, ffmpegAvailable }: { entry: OrganizeEntry; ffmpegAvailable: boolean }) {
  const [failedSlots, setFailedSlots] = useState<Record<number, boolean>>({})

  if (entry.kind === 'image') {
    return (
      <div className="thumb-strip" style={{ gridTemplateColumns: '1fr' }}>
        <div className="thumb-slot" style={{ aspectRatio: '16 / 9' }}>
          <img
            src={api.previewOrganizeUrl(entry.id)}
            alt={entry.filename}
            loading="lazy"
            style={{ width: '100%', height: '100%', objectFit: 'cover' }}
          />
          <span className="thumb-slot__tag">IMG</span>
        </div>
      </div>
    )
  }

  if (entry.kind === 'audio') {
    const coverFailed = Boolean(failedSlots[0])
    return (
      <div className="thumb-strip thumb-strip--audio">
        <div className="thumb-slot" style={{ aspectRatio: '1 / 1' }}>
          {!coverFailed ? (
            <img
              src={api.organizeThumbUrl(entry.id, 0)}
              alt=""
              loading="lazy"
              onError={() => setFailedSlots((p) => ({ ...p, 0: true }))}
            />
          ) : (
            <span className="mono faint" style={{ fontSize: 10 }}>NO COVER</span>
          )}
        </div>
        <div style={{ minWidth: 0, display: 'flex', flexDirection: 'column', gap: 4 }}>
          <span className="mono muted" style={{ fontSize: 10 }}>频道：{entry.channel_folder || '下载根目录'}</span>
          <span className="mono" style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            {entry.reason || '音频文件'}
          </span>
        </div>
      </div>
    )
  }

  // Video: 3-frame strip when ffmpeg is available; fallback to browser <video> metadata preview
  if (!ffmpegAvailable || failedSlots[0]) {
    return (
      <div className="thumb-strip" style={{ gridTemplateColumns: '1fr' }}>
        <div className="thumb-slot" style={{ aspectRatio: '16 / 9' }}>
          <video
            preload="metadata"
            muted
            playsInline
            src={`${api.previewOrganizeUrl(entry.id)}#t=2`}
          />
          <span className="thumb-slot__tag">00:02</span>
        </div>
      </div>
    )
  }

  const labels = ['01 片头', '02 22%', '03 55%']
  return (
    <div className="thumb-strip">
      {[0, 1, 2].map((slot) => (
        <div key={slot} className="thumb-slot">
          {!failedSlots[slot] ? (
            <img
              src={api.organizeThumbUrl(entry.id, slot)}
              alt=""
              loading="lazy"
              onError={() => setFailedSlots((p) => ({ ...p, [slot]: true }))}
            />
          ) : (
            <span className="mono faint" style={{ fontSize: 9 }}>—</span>
          )}
          <span className="thumb-slot__tag">{labels[slot]}</span>
        </div>
      ))}
    </div>
  )
}

function confStyle(confidence: number): React.CSSProperties {
  const base: React.CSSProperties = {
    fontFamily: 'var(--font-mono)',
    fontSize: 11,
    padding: '1px 6px',
    borderRadius: 5,
    border: '1px solid transparent',
    background: 'var(--surface-2)',
    color: 'var(--text-muted)',
  }
  if (confidence >= 0.95) {
    return { ...base, color: 'var(--success)', background: 'var(--success-soft)' }
  }
  if (confidence >= 0.6) {
    return { ...base, color: 'var(--warning)', borderColor: 'var(--warning-border)', background: 'var(--warning-soft)' }
  }
  return base
}

function layoutChipLabel(layout: string): string {
  if (layout === 'by_channel') return '按频道归档'
  if (layout === 'flat') return '平铺归档'
  if (layout === 'peach_vault') return 'Peach 智能分流'
  if (layout === 'skip') return '规则跳过'
  return '按作者归档'
}

function renderPath(entry: OrganizeEntry, showRootPrefix = false) {
  if (entry.rule_layout === 'skip' || !entry.target) {
    return <span className="faint mono">规则跳过</span>
  }
  const target = (entry.target || '').replace(/\\/g, '/')
  const rootNorm = (entry.target_root || '').replace(/\\/g, '/').replace(/\/+$/, '')
  let rel = ''
  if (rootNorm && target.toLowerCase().startsWith(`${rootNorm.toLowerCase()}/`)) {
    rel = target.slice(rootNorm.length + 1)
  } else {
    const markers = ['/mp3/', '/mp4/', '/未整理/']
    for (const m of markers) {
      const i = target.indexOf(m)
      if (i >= 0) {
        rel = target.slice(i + 1)
        break
      }
    }
  }
  const rootLabel = showRootPrefix && rootNorm ? rootNorm.split('/').filter(Boolean).pop() : ''
  if (rel) {
    const lastSlash = rel.lastIndexOf('/')
    const dir = lastSlash >= 0 ? rel.slice(0, lastSlash + 1) : ''
    const file = lastSlash >= 0 ? rel.slice(lastSlash + 1) : rel
    return (
      <>
        {rootLabel && (
          <span style={{ color: 'var(--accent)', marginRight: 5 }}>[{rootLabel}]</span>
        )}
        {dir ? <b>{dir}</b> : null}
        {file}
      </>
    )
  }
  const lastSlash = target.lastIndexOf('/')
  return lastSlash >= 0 ? target.slice(lastSlash + 1) : target
}
