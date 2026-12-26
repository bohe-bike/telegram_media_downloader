import { useCallback, useEffect, useMemo, useState } from 'react'
import { api, AuthRequiredError } from '../api/client'
import type {
  PeachInboxConflictPolicy,
  PeachInboxDraft,
  PeachInboxGroup,
  PeachInboxGroupsResponse,
  PeachInboxItem,
  PeachInboxPreviewResponse,
  PeachInboxTargetChoice,
  PeachInboxTargetMode,
  PeachInboxView,
} from '../api/types'
import { Icon } from './Icon'

interface Props {
  privacyMode: boolean
  busy: boolean
  refreshTick: number
  onScanStarted: (taskId: string, reused?: boolean, kind?: 'inbox' | 'inbox-execute') => void
  onNotice: (kind: 'info' | 'success' | 'warning' | 'danger', message: string) => void
  onAuthRequired: () => void
}

const MASK_TEXT = '••••/••••'
const ITEM_PAGE_SIZE = 50

const VIEW_TABS: Array<{ key: PeachInboxView; label: string }> = [
  { key: 'dir', label: '原目录' },
  { key: 'account', label: '账号' },
  { key: 'collection', label: '合集' },
  { key: 'actor', label: 'NFO 人物' },
  { key: 'loose', label: '散件' },
]

const CATEGORY_OPTIONS: Array<{ key: string; label: string }> = [
  { key: '01_可刮削影视', label: '可刮削影视' },
  { key: '02_素人_社媒', label: '素人 / 社媒' },
  { key: '03_动漫_3D', label: '动漫 / 3D' },
]

const MODE_OPTIONS: Array<{ key: PeachInboxTargetMode; label: string }> = [
  { key: 'split_by_account', label: '按账号拆分' },
  { key: 'keep_collection', label: '保留合集' },
  { key: 'direct', label: '直接归入所选目录' },
]

const ANIME_SUBCATEGORIES = ['', 'MMD', '3D', '2D', '游戏动画']

function formatSize(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 MB'
  if (bytes >= 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GiB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`
}

function formatTime(ts?: number): string {
  if (!ts || ts <= 0) return '尚未建立分组'
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}

function exampleTargetPath(choice: PeachInboxTargetChoice, unknownDir: string): string {
  const cat = choice.category
  const source = choice.source.trim() || unknownDir || '其他来源'
  const folder = choice.folder_name.trim() || '示例合集'
  if (cat === '01_可刮削影视') {
    if (choice.mode === 'direct') return `01_可刮削影视/${choice.folder_name.trim() ? `${choice.folder_name.trim()}/` : ''}原文件名.mp4`
    return `01_可刮削影视/${choice.folder_name.trim() || 'ABC-123'}/原文件名.mp4`
  }
  if (cat === '02_素人_社媒') {
    if (choice.mode === 'split_by_account') return `02_素人_社媒/${source}/@示例账号/原文件名.mp4`
    if (choice.mode === 'direct') return `02_素人_社媒/${source}/${choice.folder_name.trim() ? `${choice.folder_name.trim()}/` : ''}原文件名.mp4`
    return `02_素人_社媒/${source}/${folder}/原文件名.mp4`
  }
  const parts = ['03_动漫_3D']
  if (choice.subcategory) parts.push(choice.subcategory)
  if (choice.mode !== 'direct') parts.push(folder)
  else if (choice.folder_name.trim()) parts.push(choice.folder_name.trim())
  return `${parts.join('/')}/原文件名.mp4`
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
  const [videoPreviewId, setVideoPreviewId] = useState<string>('')
  const [previewResult, setPreviewResult] = useState<PeachInboxPreviewResponse | null>(null)
  const [loadingPreview, setLoadingPreview] = useState(false)
  const [executing, setExecuting] = useState(false)
  const [conflictPolicy, setConflictPolicy] = useState<PeachInboxConflictPolicy>('skip')
  const [allowConflicts, setAllowConflicts] = useState(false)
  const [sourceInput, setSourceInput] = useState('')
  const [folderInput, setFolderInput] = useState('')

  const handleErr = useCallback((err: unknown, fallback: string) => {
    if (err instanceof AuthRequiredError) {
      onAuthRequired()
      return
    }
    onNotice('danger', err instanceof Error ? err.message : fallback)
  }, [onAuthRequired, onNotice])

  // 仅读取本地 SQLite 分组快照，绝不在挂载或切视图时自动触发磁盘扫描
  const loadGroups = useCallback(async () => {
    setLoading(true)
    try {
      const res = await api.getPeachInboxGroups({
        view,
        dir: dirFilter === 'all' ? '' : dirFilter,
        status: statusFilter,
        sample_seed: sampleSeed,
      })
      setData(res)
    } catch (err) {
      handleErr(err, '读取待整理分组失败')
    } finally {
      setLoading(false)
    }
  }, [dirFilter, handleErr, sampleSeed, statusFilter, view])

  useEffect(() => {
    void loadGroups()
  }, [loadGroups, refreshTick])

  const loadGroupItems = useCallback(async (groupKey: string, offset = 0) => {
    if (!groupKey) return
    setLoadingItems(true)
    try {
      const res = await api.getPeachInboxItems({
        view,
        dir: dirFilter === 'all' ? '' : dirFilter,
        group_key: groupKey,
        status: statusFilter,
        offset,
        limit: ITEM_PAGE_SIZE,
      })
      setGroupItems(res.items)
      setGroupItemsTotal(res.total)
      setGroupItemsOffset(res.offset)
    } catch (err) {
      handleErr(err, '读取组内文件失败')
    } finally {
      setLoadingItems(false)
    }
  }, [dirFilter, handleErr, statusFilter, view])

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
      target_choice: {
        category: '02_素人_社媒',
        mode: 'split_by_account',
        source: '',
        subcategory: '',
        folder_name: '',
      },
      can_undo: false,
    }
  }, [data?.draft])

  useEffect(() => {
    setSourceInput(draft.target_choice.source || '')
    setFolderInput(draft.target_choice.folder_name || '')
  }, [draft.target_choice.folder_name, draft.target_choice.source])

  const persistDraft = useCallback(async (patch: Partial<PeachInboxDraft> & { action?: 'undo' }) => {
    setSavingDraft(true)
    try {
      const res = await api.savePeachInboxDraft({
        version: data?.version || draft.version || 0,
        ...patch,
      })
      if (res.draft) {
        await loadGroups()
        if (expandedGroup) void loadGroupItems(expandedGroup, groupItemsOffset)
      }
    } catch (err) {
      handleErr(err, '保存分拣草稿失败')
    } finally {
      setSavingDraft(false)
    }
  }, [data?.version, draft.version, expandedGroup, groupItemsOffset, handleErr, loadGroupItems, loadGroups])

  const toggleGroupSelected = (groupKey: string) => {
    const cur = new Set(draft.selected_groups || [])
    if (cur.has(groupKey)) cur.delete(groupKey)
    else cur.add(groupKey)
    void persistDraft({ selected_groups: Array.from(cur) })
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

  const handleDeferSelected = () => {
    const nextDeferred = new Set(draft.deferred_items || [])
    const beforeCount = nextDeferred.size
    for (const item of groupItems) {
      if (item.selected && !item.excluded) {
        nextDeferred.add(item.item_id)
      }
    }
    if (nextDeferred.size === beforeCount) {
      onNotice('info', '当前展开页没有可暂缓的已选视频')
      return
    }
    void persistDraft({
      deferred_items: Array.from(nextDeferred),
    })
    onNotice('info', '已将当前展开页中选中的项加入暂缓（仅记录状态，不移动文件）')
  }

  const handleScan = async (forceFull: boolean) => {
    try {
      const started = await api.scanPeachInbox(forceFull)
      onScanStarted(started.task_id, started.reused, 'inbox')
    } catch (err) {
      handleErr(err, '启动待整理扫描失败')
    }
  }

  const handlePreview = async () => {
    setLoadingPreview(true)
    try {
      const res = await api.previewPeachInbox(view, conflictPolicy, allowConflicts)
      setPreviewResult(res)
    } catch (err) {
      handleErr(err, '生成移动预览失败')
    } finally {
      setLoadingPreview(false)
    }
  }

  const handleExecute = async () => {
    if (!previewResult || !previewResult.execution_enabled) return
    const planned = previewResult.planned_video_count ?? previewResult.video_count
    if (planned <= 0) return
    const policyLabel = conflictPolicy === 'rename' ? '重名时整组同后缀改名保留' : '重名时整组跳过'
    const ok = window.confirm(
      `确认移动 ${planned} 部主视频及 ${previewResult.companion_count} 个配套文件吗？\n冲突策略：${policyLabel}\n执行后可在「回滚记录」中整批恢复。`,
    )
    if (!ok) return
    setExecuting(true)
    try {
      const res = await api.executePeachInbox(previewResult.preview_id)
      setPreviewResult(null)
      if (res.task_id && (!res.already_executed || res.reused)) {
        onScanStarted(res.task_id, Boolean(res.reused), 'inbox-execute')
      } else if (res.already_executed) {
        onNotice('info', res.error || '该预览批次已执行完成，已刷新当前列表')
        await loadGroups()
      }
    } catch (err) {
      handleErr(err, '启动待整理执行失败')
    } finally {
      setExecuting(false)
    }
  }

  const updateChoice = (patch: Partial<PeachInboxTargetChoice>) => {
    const next: PeachInboxTargetChoice = { ...draft.target_choice, ...patch }
    void persistDraft({ target_choice: next })
  }

  const canShowMedia = (itemId: string) => !privacyMode || Boolean(revealedIds[itemId])
  const revealItem = (itemId: string) => setRevealedIds((prev) => ({ ...prev, [itemId]: true }))

  const counts = data?.counts || { total: 0, pending: 0, selected: 0, conflict: 0, deferred: 0, loose: 0, excluded: 0, override: 0 }
  const groups: PeachInboxGroup[] = data?.groups || []
  const stats = data?.stats || {}
  const hasSnapshot = Boolean(data && data.version > 0)

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* 顶部概览与操作条 */}
      <section className="card" style={{ padding: '14px 18px', display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span className="badge badge--planned">P0-B 手动批量整理</span>
          <span style={{ fontSize: 13, fontWeight: 600 }}>仅处理 04_待整理_Inbox（先预览确认，执行后支持整批回滚）</span>
          <span className="muted mono" style={{ fontSize: 12 }}>
            更新：{formatTime(data?.updated_at)}
          </span>
          <div style={{ flex: 1 }} />
          <button
            type="button"
            className="btn btn--sm"
            disabled={busy}
            onClick={() => setSampleSeed((s) => s + 1)}
            title="切换每组首/中/尾样图"
          >
            <Icon name="refresh" size={14} />
            换一组样本
          </button>
          <button
            type="button"
            className="btn btn--primary btn--sm"
            disabled={busy}
            onClick={() => void handleScan(false)}
          >
            <Icon name="scan" size={14} />
            {hasSnapshot ? '检查变化' : '建立分组'}
          </button>
          {hasSnapshot && (
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              disabled={busy}
              onClick={() => void handleScan(true)}
            >
              全量重扫
            </button>
          )}
        </div>

        <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
          <button type="button" className={statusFilter === '' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => setStatusFilter('')}>
            全部待处理 <span className="mono">{counts.pending}</span>
          </button>
          <button type="button" className={statusFilter === 'selected' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => setStatusFilter('selected')}>
            已选 <span className="mono">{counts.selected}</span>
          </button>
          <button type="button" className={statusFilter === 'conflict' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => setStatusFilter('conflict')}>
            冲突 <span className="mono">{counts.conflict}</span>
          </button>
          <button type="button" className={statusFilter === 'deferred' ? 'btn btn--sm btn--primary' : 'btn btn--sm'} onClick={() => setStatusFilter('deferred')}>
            暂缓 <span className="mono">{counts.deferred}</span>
          </button>
          {hasSnapshot && (
            <span className="muted mono" style={{ fontSize: 12, marginLeft: 'auto' }}>
              目录 {stats.scanned_dirs ?? 0} · 复用 {stats.reused_items ?? 0} · 重读NFO {stats.nfo_parsed ?? 0} · NFO缓存 {stats.nfo_cache_hits ?? 0} · 视频哈希 0 B
            </span>
          )}
        </div>
      </section>

      {/* 三栏工作区 */}
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(200px, 240px) minmax(0, 1fr) minmax(240px, 290px)', gap: 14, alignItems: 'start' }}>
        {/* 左侧：视图切换 + 原目录树 */}
        <aside className="card" style={{ padding: 14, display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {VIEW_TABS.map((vt) => (
              <button
                key={vt.key}
                type="button"
                className={view === vt.key ? 'btn btn--primary btn--sm' : 'btn btn--ghost btn--sm'}
                onClick={() => {
                  setView(vt.key)
                  setExpandedGroup('')
                  setGroupItems([])
                }}
              >
                {vt.label}
              </button>
            ))}
          </div>
          <div style={{ borderTop: '1px solid var(--line-soft)', paddingTop: 10, display: 'flex', flexDirection: 'column', gap: 4, maxHeight: 520, overflowY: 'auto' }}>
            <button
              type="button"
              className={dirFilter === 'all' ? 'btn btn--sm' : 'btn btn--ghost btn--sm'}
              style={{ justifyContent: 'space-between', textAlign: 'left' }}
              onClick={() => setDirFilter('all')}
            >
              <span>全部目录</span>
              <span className="mono">{counts.total}</span>
            </button>
            {(data?.dir_tree || []).map((d) => (
              <button
                key={d.key}
                type="button"
                className={dirFilter === d.key ? 'btn btn--sm' : 'btn btn--ghost btn--sm'}
                style={{ justifyContent: 'space-between', textAlign: 'left', gap: 8 }}
                onClick={() => {
                  setDirFilter(d.key)
                  setExpandedGroup('')
                }}
                title={privacyMode ? MASK_TEXT : d.label}
              >
                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {privacyMode && !d.is_loose ? MASK_TEXT : d.label}
                </span>
                <span className="mono">{d.count}</span>
              </button>
            ))}
          </div>
        </aside>

        {/* 中间：分组卡片 + 样图 + 展开明细 */}
        <section style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {!hasSnapshot && !loading && (
            <div className="card" style={{ padding: 28, textAlign: 'center', display: 'flex', flexDirection: 'column', gap: 10, alignItems: 'center' }}>
              <Icon name="inbox" size={28} />
              <div style={{ fontWeight: 600 }}>尚未建立待整理分组清单</div>
              <div className="muted" style={{ fontSize: 13 }}>
                点击右上角「建立分组」只读扫描 04_待整理_Inbox（不会修改或移动任何文件）。
              </div>
            </div>
          )}

          {loading && <div className="card muted" style={{ padding: 20 }}>正在读取本地分组快照…</div>}

          {hasSnapshot && groups.length === 0 && !loading && (
            <div className="card muted" style={{ padding: 20 }}>当前筛选条件下没有匹配的分组。</div>
          )}

          {groups.map((grp) => {
            const isExp = expandedGroup === grp.group_key
            return (
              <article
                key={grp.group_key}
                className="card"
                style={{
                  padding: '14px 16px',
                  borderColor: grp.selected ? 'var(--primary)' : undefined,
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 10,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                  <input
                    type="checkbox"
                    checked={grp.selected}
                    disabled={savingDraft}
                    onChange={() => toggleGroupSelected(grp.group_key)}
                    aria-label={`勾选分组 ${grp.label}`}
                  />
                  <span style={{ fontWeight: 600, fontSize: 14 }}>
                    {privacyMode ? MASK_TEXT : grp.label}
                  </span>
                  <span className="mono muted" style={{ fontSize: 12 }}>
                    {grp.video_count} 部 · 旁车 {grp.companion_count}
                  </span>
                  {grp.conflict_count > 0 && (
                    <span className="badge badge--conflict">冲突 {grp.conflict_count}</span>
                  )}
                  {!grp.selected && (grp.selected_count || 0) > 0 && (
                    <span className="badge badge--planned">已选 {grp.selected_count}/{grp.video_count}</span>
                  )}
                  {grp.excluded_count > 0 && (
                    <span className="badge badge--retrying">排除 {grp.excluded_count}</span>
                  )}
                  {grp.deferred_count > 0 && (
                    <span className="badge badge--retrying">暂缓 {grp.deferred_count}</span>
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
                    {isExp ? '收起' : '展开全部'}
                  </button>
                </div>

                <div className="muted" style={{ fontSize: 12, display: 'flex', gap: 10, flexWrap: 'wrap' }}>
                  <span>依据：{grp.reason}</span>
                  <span>建议：{grp.suggested_category}</span>
                  {grp.top_tags.length > 0 && !privacyMode && (
                    <span>标签：{grp.top_tags.join(' / ')}</span>
                  )}
                </div>

                {grp.notes.length > 0 && (
                  <div style={{ fontSize: 12, color: 'var(--warning)' }}>
                    {privacyMode ? '存在需人工确认的线索差异' : grp.notes.join('；')}
                  </div>
                )}

                {/* 样图条（隐私模式不发起图片请求，点击揭示后按需加载） */}
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {grp.sample_ids.map((sid) => {
                    const show = canShowMedia(sid)
                    return (
                      <div
                        key={sid}
                        style={{
                          width: 148,
                          height: 92,
                          borderRadius: 6,
                          overflow: 'hidden',
                          border: '1px solid var(--line-soft)',
                          background: 'var(--surface-2)',
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'center',
                          cursor: 'pointer',
                        }}
                        onClick={() => {
                          if (!show) revealItem(sid)
                          else setVideoPreviewId(sid)
                        }}
                        title={show ? '点击预览视频' : '隐私模式：点击加载样图'}
                      >
                        {show ? (
                          <img
                            src={api.peachInboxThumbnailUrl(sid, sampleSeed % 3)}
                            alt="样图"
                            loading="lazy"
                            style={{ width: '100%', height: '100%', objectFit: 'cover' }}
                            onError={(e) => { (e.currentTarget as HTMLImageElement).style.display = 'none' }}
                          />
                        ) : (
                          <span className="muted" style={{ fontSize: 11, display: 'flex', alignItems: 'center', gap: 4 }}>
                            <Icon name="eye-off" size={13} /> 点击揭示
                          </span>
                        )}
                      </div>
                    )
                  })}
                </div>

                {/* 展开组内全部文件（支持单部排除/暂缓） */}
                {isExp && (
                  <div style={{ borderTop: '1px solid var(--line-soft)', paddingTop: 10, display: 'flex', flexDirection: 'column', gap: 6 }}>
                    {loadingItems && <div className="muted" style={{ fontSize: 12 }}>加载组内明细…</div>}
                    {!loadingItems && groupItems.map((it) => (
                      <div
                        key={it.item_id}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          gap: 8,
                          fontSize: 12,
                          padding: '6px 8px',
                          borderRadius: 6,
                          background: it.excluded ? 'var(--surface-2)' : undefined,
                          opacity: it.excluded || it.deferred ? 0.65 : 1,
                          flexWrap: 'wrap',
                        }}
                      >
                        <span className="mono" style={{ fontWeight: 500, flex: '1 1 220px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {privacyMode ? MASK_TEXT : it.filename}
                        </span>
                        <span className="muted mono">{formatSize(it.size)}</span>
                        {it.companions.length > 0 && (
                          <span className="muted">旁车 {it.companions.length}</span>
                        )}
                        {it.shared_companions.length > 0 && (
                          <span className="badge badge--conflict">共用旁车 {it.shared_companions.length}</span>
                        )}
                        {it.is_conflict && (
                          <span className="badge badge--conflict" title={privacyMode ? '' : it.conflict_reason}>冲突</span>
                        )}
                        <button
                          type="button"
                          className="btn btn--ghost btn--sm"
                          onClick={() => {
                            if (privacyMode) revealItem(it.item_id)
                            setVideoPreviewId(it.item_id)
                          }}
                        >
                          预览
                        </button>
                        <button
                          type="button"
                          className={it.excluded ? 'btn btn--primary btn--sm' : 'btn btn--ghost btn--sm'}
                          disabled={savingDraft}
                          onClick={() => toggleItemExcluded(it.item_id)}
                        >
                          {it.excluded ? '已排除' : '排除'}
                        </button>
                        <button
                          type="button"
                          className={it.deferred ? 'btn btn--primary btn--sm' : 'btn btn--ghost btn--sm'}
                          disabled={savingDraft}
                          onClick={() => toggleItemDeferred(it.item_id)}
                        >
                          {it.deferred ? '恢复' : '暂缓'}
                        </button>
                      </div>
                    ))}
                    {groupItemsTotal > ITEM_PAGE_SIZE && (
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', paddingTop: 6 }}>
                        <span className="muted mono" style={{ fontSize: 12 }}>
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

        {/* 右侧：目标去向与路径示例 */}
        <aside className="card" style={{ padding: 14, display: 'flex', flexDirection: 'column', gap: 12, position: 'sticky', top: 14 }}>
          <div style={{ fontWeight: 600, fontSize: 14 }}>指定去向（草稿）</div>

          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
            <span className="muted">目标大类</span>
            <select
              value={draft.target_choice.category}
              onChange={(e) => updateChoice({ category: e.target.value })}
            >
              {CATEGORY_OPTIONS.map((c) => (
                <option key={c.key} value={c.key}>{c.label}（{c.key}）</option>
              ))}
            </select>
          </label>

          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
            <span className="muted">归档方式</span>
            <select
              value={draft.target_choice.mode}
              onChange={(e) => updateChoice({ mode: e.target.value as PeachInboxTargetMode })}
            >
              {MODE_OPTIONS.map((m) => (
                <option key={m.key} value={m.key}>{m.label}</option>
              ))}
            </select>
          </label>

          {draft.target_choice.category === '02_素人_社媒' && (
            <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
              <span className="muted">来源目录（留空则有平台用平台，否则「{data?.unknown_platform_dir || '其他来源'}」）</span>
              <input
                type="text"
                placeholder="例如 x / tg / 其他来源"
                value={sourceInput}
                onChange={(e) => setSourceInput(e.target.value)}
                onBlur={() => {
                  if (sourceInput !== draft.target_choice.source) updateChoice({ source: sourceInput })
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && sourceInput !== draft.target_choice.source) {
                    updateChoice({ source: sourceInput })
                  }
                }}
              />
            </label>
          )}

          {draft.target_choice.category === '03_动漫_3D' && (
            <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
              <span className="muted">子类（可选）</span>
              <select
                value={draft.target_choice.subcategory}
                onChange={(e) => updateChoice({ subcategory: e.target.value })}
              >
                {ANIME_SUBCATEGORIES.map((sc) => (
                  <option key={sc || '__none'} value={sc}>{sc || '不指定子类'}</option>
                ))}
              </select>
            </label>
          )}

          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
            <span className="muted">合集名 / 番号目录（可选）</span>
            <input
              type="text"
              placeholder="保留合集时使用"
              value={folderInput}
              onChange={(e) => setFolderInput(e.target.value)}
              onBlur={() => {
                if (folderInput !== draft.target_choice.folder_name) updateChoice({ folder_name: folderInput })
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && folderInput !== draft.target_choice.folder_name) {
                  updateChoice({ folder_name: folderInput })
                }
              }}
            />
          </label>

          <div style={{ padding: 10, borderRadius: 6, background: 'var(--surface-2)', fontSize: 12, display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">目标路径示例</span>
            <code className="mono" style={{ wordBreak: 'break-all' }}>
              {privacyMode ? MASK_TEXT : exampleTargetPath(draft.target_choice, data?.unknown_platform_dir || '其他来源')}
            </code>
          </div>

          <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
            <span className="muted">目标重名处理</span>
            <select
              value={conflictPolicy}
              onChange={(e) => {
                setConflictPolicy(e.target.value as PeachInboxConflictPolicy)
                setPreviewResult(null)
              }}
            >
              <option value="skip">整组跳过（默认，不覆盖）</option>
              <option value="rename">整组同后缀改名保留</option>
            </select>
          </label>

          <label className="check-line" style={{ fontSize: 12 }}>
            <input
              type="checkbox"
              className="rowcheck"
              checked={allowConflicts}
              onChange={(e) => {
                setAllowConflicts(e.target.checked)
                setPreviewResult(null)
              }}
            />
            允许一并处理冲突项（不抢占共用旁车）
          </label>
        </aside>
      </div>

      {/* 底栏：草稿统计与操作 */}
      <footer className="card" style={{ padding: '12px 18px', display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap', position: 'sticky', bottom: 8 }}>
        <span style={{ fontSize: 13 }}>
          已选 <b className="mono">{counts.selected}</b> 部 · 排除 <b className="mono">{counts.excluded}</b> · 暂缓 <b className="mono">{counts.deferred}</b> · 冲突 <b className="mono">{counts.conflict}</b>
        </span>
        <div style={{ flex: 1 }} />
        <button type="button" className="btn btn--sm" disabled={savingDraft || !draft.can_undo} onClick={() => void persistDraft({ action: 'undo' })}>
          <Icon name="rotate-ccw" size={14} />
          撤销上一步
        </button>
        <button type="button" className="btn btn--sm" disabled={savingDraft || counts.selected === 0} onClick={handleDeferSelected}>
          暂缓当前展开选中
        </button>
        <button type="button" className="btn btn--primary btn--sm" disabled={loadingPreview || counts.selected === 0} onClick={() => void handlePreview()}>
          <Icon name="arrow-right" size={14} />
          {loadingPreview ? '生成中…' : '生成移动预览'}
        </button>
      </footer>

      {/* 移动预览与确认弹窗 */}
      {previewResult && (
        <div
          style={{
            position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.45)',
            display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 900, padding: 20,
          }}
          onClick={() => setPreviewResult(null)}
        >
          <div className="card" style={{ width: 'min(940px, 100%)', maxHeight: '84vh', display: 'flex', flexDirection: 'column', gap: 12, padding: 18 }} onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <span className={previewResult.execution_enabled ? 'badge badge--planned' : 'badge badge--retrying'}>
                {previewResult.execution_enabled ? '移动预览 · 待确认' : '当前无可移动项'}
              </span>
              <span style={{ fontWeight: 600 }}>
                待移动 {previewResult.planned_video_count ?? previewResult.video_count} 部 · 跳过 {previewResult.skipped_video_count ?? 0} · 配套 {previewResult.companion_count} 个 · 冲突 {previewResult.conflict_count}
              </span>
              {(previewResult.copy_files || 0) > 0 && (
                <span className="badge badge--conflict">
                  预计复制 {previewResult.copy_files} 文件（{formatSize(previewResult.copy_bytes || 0)}）
                </span>
              )}
              <div style={{ flex: 1 }} />
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => setPreviewResult(null)}>
                <Icon name="x" size={15} />
              </button>
            </div>
            <div className="muted" style={{ fontSize: 12 }}>{previewResult.notice}</div>
            <div style={{ overflowY: 'auto', flex: 1, display: 'flex', flexDirection: 'column', gap: 6 }}>
              {previewResult.items.map((row) => {
                const st = row.status || 'PLANNED'
                const badgeClass =
                  st === 'PLANNED'
                    ? (row.renamed ? 'badge badge--retrying' : 'badge badge--planned')
                    : st === 'REVIEW'
                      ? 'badge badge--conflict'
                      : 'badge badge--skipped'
                const badgeText =
                  st === 'PLANNED'
                    ? (row.renamed ? '改名保留' : (row.move_mode === 'copy' ? '复制' : '快速移动'))
                    : st === 'REVIEW'
                      ? '冲突保留'
                      : '跳过'
                return (
                  <div key={row.item_id} style={{ fontSize: 12, padding: '8px 10px', borderRadius: 6, background: 'var(--surface-2)', display: 'flex', flexDirection: 'column', gap: 3 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <span className={badgeClass}>{badgeText}</span>
                      {row.override_applied && <span className="badge badge--queued">单片覆盖</span>}
                      <span className="mono" style={{ wordBreak: 'break-all', flex: 1 }}>
                        {privacyMode ? MASK_TEXT : `${row.src_rel} → ${row.dst_rel}`}
                      </span>
                    </div>
                    <div className="muted">
                      {row.reason} · 旁车 {row.companions.length}
                      {row.shared_companions.length > 0 ? ` · 共用旁车 ${row.shared_companions.length}（不移动）` : ''}
                      {row.is_conflict && !privacyMode ? ` · 冲突：${row.conflict_reason}` : ''}
                    </div>
                  </div>
                )
              })}
              {previewResult.truncated && (
                <div className="muted" style={{ fontSize: 12, textAlign: 'center' }}>仅展示前 300 条明细。</div>
              )}
            </div>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, paddingTop: 10, borderTop: '1px solid var(--line-soft)', flexWrap: 'wrap' }}>
              <span className="muted" style={{ fontSize: 12 }}>
                策略：{conflictPolicy === 'rename' ? '重名整组同后缀改名' : '重名整组跳过'} · 冻结清单仅移动当前预览成员
              </span>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="btn btn--sm" onClick={() => setPreviewResult(null)}>
                  返回调整
                </button>
                <button
                  type="button"
                  className="btn btn--primary btn--sm"
                  disabled={executing || busy || !previewResult.execution_enabled || (previewResult.planned_video_count ?? 0) <= 0}
                  onClick={() => void handleExecute()}
                >
                  <Icon name="play" size={13} />
                  {executing ? '提交中…' : `确认并执行移动（${previewResult.planned_video_count ?? 0} 部）`}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* 视频预览弹窗 */}
      {videoPreviewId && (
        <div
          style={{
            position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.6)',
            display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 910, padding: 20,
          }}
          onClick={() => setVideoPreviewId('')}
        >
          <div className="card" style={{ width: 'min(840px, 100%)', padding: 14, display: 'flex', flexDirection: 'column', gap: 10 }} onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span style={{ fontWeight: 600, fontSize: 13 }}>待整理视频预览（只读）</span>
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => setVideoPreviewId('')}>
                <Icon name="x" size={15} />
              </button>
            </div>
            <video
              controls
              preload="metadata"
              src={api.peachInboxPreviewUrl(videoPreviewId)}
              style={{ width: '100%', maxHeight: '68vh', borderRadius: 6, background: '#000' }}
            />
          </div>
        </div>
      )}
    </div>
  )
}
