import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, AuthRequiredError } from '../api/client'
import type { ConflictPolicy, OrganizeEntry, OrganizeExecuteJob, OrganizePlan } from '../api/types'
import { Icon } from '../components/Icon'
import { OrganizeBadge } from '../components/Badges'
import { channelColor, fileKind, fileTag } from '../lib/format'

interface Props {
  onAuthRequired: () => void
  onCount: (n: number) => void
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

export function OrganizePage({ onAuthRequired, onCount }: Props) {
  const [plan, setPlan] = useState<OrganizePlan | null>(null)
  const [folder, setFolder] = useState('all')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [toast, setToast] = useState('')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editAuthor, setEditAuthor] = useState('')
  const [saveAlias, setSaveAlias] = useState(false)
  const [saveChannelRule, setSaveChannelRule] = useState(false)
  const [conflictPolicy, setConflictPolicy] = useState<ConflictPolicy>('skip')
  const [fallbackTagError, setFallbackTagError] = useState(false)
  const [job, setJob] = useState<OrganizeExecuteJob | null>(null)
  const optionsInitRef = useRef(false)
  const navigate = useNavigate()

  const load = useCallback(async (refresh = false) => {
    try {
      const data = refresh ? await api.refreshOrganizePlan() : await api.getOrganizePlan()
      setPlan(data)
      onCount(data.summary.move + data.summary.conflict + data.summary.pending)
      if (!optionsInitRef.current && data.options) {
        optionsInitRef.current = true
        setConflictPolicy(data.options.conflict_policy)
        setFallbackTagError(data.options.fallback_move_on_tag_error)
      }
      // 默认选中已确认作者、待执行且无冲突的项；未确认作者的项留给用户先修正
      setSelected(
        new Set(
          data.entries
            .filter((e) => e.action === 'move' && e.status === 'planned' && !e.conflict && Boolean(e.author))
            .map((e) => e.id),
        ),
      )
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

  useEffect(() => { load() }, [load])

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

  const filtered = useMemo(() => {
    if (!plan) return []
    return folder === 'all'
      ? plan.entries
      : plan.entries.filter((e) => (e.channel_folder || '下载根目录') === folder)
  }, [plan, folder])

  const selectable = useMemo(
    () => filtered.filter((e) => canSelectEntry(e, conflictPolicy)),
    [filtered, conflictPolicy],
  )
  const visibleSelectedIds = useMemo(
    () => selectable.filter((e) => selected.has(e.id)).map((e) => e.id),
    [selectable, selected],
  )
  const allSelected = selectable.length > 0 && visibleSelectedIds.length === selectable.length

  function toggleOne(id: string) {
    setSelected((prev) => {
      const next = new Set(prev)
      next.has(id) ? next.delete(id) : next.add(id)
      return next
    })
  }
  function toggleAll() {
    setSelected((prev) => {
      const next = new Set(prev)
      if (allSelected) selectable.forEach((e) => next.delete(e.id))
      else selectable.forEach((e) => next.add(e.id))
      return next
    })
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

  async function submitEdit(entry: OrganizeEntry) {
    const trimmed = editAuthor.trim()
    setBusy(true)
    setToast('')
    try {
      const res = await api.updateOrganizeEntry({
        entry_id: entry.id,
        author: trimmed,
        save_alias: saveAlias && entry.author && entry.author !== trimmed ? entry.author : '',
        save_channel_rule: saveChannelRule && Boolean(entry.channel_folder) && Boolean(trimmed),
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
      cancelEdit()
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('更新作者失败，请稍后重试')
    } finally {
      setBusy(false)
    }
  }

  async function execute(ids?: string[]) {
    setBusy(true)
    setToast('')
    try {
      const res = await api.startExecuteOrganizePlan({
        entry_ids: ids,
        conflict_policy: conflictPolicy,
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
      else setToast('执行失败，请查看日志')
      setBusy(false)
    }
  }

  async function refresh() {
    setBusy(true)
    try { await load(true) } finally { setBusy(false) }
  }

  const summary = plan?.summary

  return (
    <>
      <div className="topbar">
        <div className="topbar__title">
          <h1>整理计划</h1>
          <p>确认后才会移动文件 · 执行前自动备份并校验</p>
        </div>
        <div className="topbar__spacer" />
        {plan && !plan.enabled && (
          <span className="badge badge--skipped"><i className="dot" />整理未启用</span>
        )}
        <button className="btn btn--sm" onClick={refresh} disabled={busy}>
          <Icon name="refresh" size={14} /> 刷新计划
        </button>
      </div>

      <div className="tabs">
        <button className="tab" onClick={() => navigate('/')}>进行中</button>
        <button className="tab" onClick={() => navigate('/results')}>任务结果</button>
        <button className="tab is-active">整理计划 <span className="count">{plan?.entries.length ?? 0}</span></button>
        <span className="tabs__spacer" />
      </div>

      {plan && !plan.enabled && (
        <div className="card" style={{ padding: '20px 24px', marginTop: 16, color: 'var(--text-muted)' }}>
          整理功能未启用。请在 <code className="mono">config.yaml</code> 中配置 <code className="mono">organize.enable: true</code> 和 <code className="mono">organize.sync_root</code> 后重启。
        </div>
      )}

      {plan?.warning && (
        <div className="card" style={{ padding: '12px 18px', marginTop: 16, color: 'var(--warning)', borderColor: 'var(--warning-soft)' }}>
          ⚠ {plan.warning}
        </div>
      )}

      {plan?.enabled && (
        <>
          <div className="summary" style={{ display: 'flex', gap: 10, flexWrap: 'wrap', marginTop: 20 }}>
            <span className="chip" style={chipStyle}><i style={{ ...dotStyle, background: 'var(--info)' }} />待执行 <b>{summary?.move ?? 0}</b></span>
            <span className="chip" style={chipStyle}><i style={{ ...dotStyle, background: 'var(--warning)' }} />冲突 <b>{summary?.conflict ?? 0}</b></span>
            <span className="chip" style={chipStyle}><i style={{ ...dotStyle, background: 'var(--text-faint)' }} />未整理 <b>{summary?.pending ?? 0}</b></span>
            <span className="chip" style={chipStyle}><i style={{ ...dotStyle, background: 'var(--success)' }} />已执行 <b>{summary?.done ?? 0}</b></span>
            <span className="chip" style={chipStyle}><i style={{ ...dotStyle, background: 'var(--danger)' }} />失败 <b>{summary?.failed ?? 0}</b></span>
          </div>

          {job?.running && (
            <div className="card" style={{ padding: '14px 18px', marginTop: 16 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, fontSize: 'var(--fs-sm)' }}>
                <span>
                  <b>正在后台执行整理</b>
                  {job.current_file ? <span className="muted"> · {job.current_file}</span> : null}
                </span>
                <span className="mono muted">
                  {job.completed} / {job.total}（成功 {job.done} · 跳过 {job.skipped} · 失败 {job.failed}）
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

          <div className="toolbar" style={{ flexWrap: 'wrap', gap: 10 }}>
            <select className="field filter-select" value={folder} onChange={(e) => setFolder(e.target.value)}>
              <option value="all">全部频道文件夹</option>
              {folders.map((f) => <option key={f} value={f}>{f}</option>)}
            </select>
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
                checked={fallbackTagError}
                disabled={busy}
                onChange={(e) => setFallbackTagError(e.target.checked)}
              />
              标签写入失败时仍移动
            </label>
            <span className="toolbar__spacer" />
            {toast && <span className="muted" style={{ fontSize: 'var(--fs-sm)' }}>{toast}</span>}
            <button
              className="btn btn--sm"
              disabled={busy || visibleSelectedIds.length === 0}
              onClick={() => execute(visibleSelectedIds)}
            >
              执行选中 ({visibleSelectedIds.length})
            </button>
            <button
              className="btn btn--primary btn--sm"
              disabled={busy || selectable.length === 0}
              onClick={() => execute(selectable.map((e) => e.id))}
            >
              {busy ? '执行中…' : folder === 'all' ? '执行全部' : '执行当前筛选'}
            </button>
          </div>

          <datalist id="organize-known-authors">
            {knownAuthors.map((name) => (
              <option key={name} value={name} />
            ))}
          </datalist>

          <div className="tablecard">
            <table className="tbl">
              <thead>
                <tr>
                  <th style={{ width: 44 }}>
                    <input type="checkbox" className="rowcheck" checked={allSelected} onChange={toggleAll} style={checkStyle} />
                  </th>
                  <th style={{ width: 72 }}>类型</th>
                  <th style={{ width: '14%' }}>频道文件夹</th>
                  <th style={{ width: '24%' }}>作者</th>
                  <th>目标路径</th>
                  <th style={{ width: 96 }}>状态</th>
                </tr>
              </thead>
              <tbody>
                {loading && (
                  <tr><td colSpan={6} className="empty">加载中…</td></tr>
                )}
                {!loading && filtered.length === 0 && (
                  <tr><td colSpan={6} className="empty">没有待整理的条目</td></tr>
                )}
                {filtered.map((entry: OrganizeEntry) => {
                  const canSelect = canSelectEntry(entry, conflictPolicy)
                  const isEditing = editingId === entry.id
                  const trimmedEdit = editAuthor.trim()
                  const canSaveAlias = Boolean(entry.author && trimmedEdit && entry.author !== trimmedEdit)
                  return (
                    <tr key={entry.id}>
                      <td>
                        <input
                          type="checkbox"
                          className="rowcheck"
                          disabled={!canSelect}
                          checked={selected.has(entry.id)}
                          onChange={() => toggleOne(entry.id)}
                          style={{ ...checkStyle, opacity: canSelect ? 1 : 0.3 }}
                        />
                      </td>
                      <td>
                        <span className="kind" style={{ display: 'inline-flex', alignItems: 'center', gap: 7, whiteSpace: 'nowrap' }}>
                          <span className={`fname__ic ${fileKind(entry.filename)}`}>{fileTag(entry.filename)}</span>
                          {entry.kind === 'audio' ? '音频' : '视频'}
                        </span>
                      </td>
                      <td>
                        <span className="chan">
                          <i className="chan__dot" style={{ background: channelColor(entry.channel_folder) }} />
                          <span className="chan__name">{entry.channel_folder || '下载根目录'}</span>
                        </span>
                      </td>
                      <td style={{ paddingTop: isEditing ? 8 : undefined, paddingBottom: isEditing ? 8 : undefined }}>
                        {isEditing ? (
                          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                              <input
                                className="field"
                                list="organize-known-authors"
                                value={editAuthor}
                                onChange={(e) => setEditAuthor(e.target.value)}
                                onKeyDown={(e) => {
                                  if (e.key === 'Enter') submitEdit(entry)
                                  else if (e.key === 'Escape') cancelEdit()
                                }}
                                placeholder="输入或选择作者（留空重置）"
                                autoFocus
                                style={{ height: 32, fontSize: 'var(--fs-xs)', padding: '0 10px', minWidth: 120 }}
                              />
                              <button
                                className="btn btn--primary btn--sm"
                                disabled={busy}
                                onClick={() => submitEdit(entry)}
                              >
                                保存
                              </button>
                              <button
                                className="btn btn--ghost btn--sm"
                                disabled={busy}
                                onClick={cancelEdit}
                              >
                                取消
                              </button>
                            </div>
                            {(canSaveAlias || (entry.channel_folder && trimmedEdit)) && (
                              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, fontSize: 12, color: 'var(--text-muted)' }}>
                                {canSaveAlias && (
                                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, cursor: 'pointer' }}>
                                    <input
                                      type="checkbox"
                                      checked={saveAlias}
                                      onChange={(e) => setSaveAlias(e.target.checked)}
                                    />
                                    记住别名（{entry.author} → {trimmedEdit}）
                                  </label>
                                )}
                                {entry.channel_folder && trimmedEdit && (
                                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, cursor: 'pointer' }}>
                                    <input
                                      type="checkbox"
                                      checked={saveChannelRule}
                                      onChange={(e) => setSaveChannelRule(e.target.checked)}
                                    />
                                    设为「{entry.channel_folder}」默认作者
                                  </label>
                                )}
                              </div>
                            )}
                          </div>
                        ) : (
                          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }} title={entry.reason}>
                            {entry.author ? (
                              <>
                                <i style={{ ...dotStyle, background: channelColor(entry.author) }} />
                                {entry.author}
                                <span className="conf" style={confStyle(entry.confidence)}>
                                  {entry.confidence.toFixed(2).replace(/0$/, '').replace(/\.$/, '')}
                                </span>
                              </>
                            ) : (
                              <span className="faint">未确认</span>
                            )}
                            {entry.status === 'planned' && (
                              <button
                                type="button"
                                className="btn btn--ghost btn--sm"
                                style={{ height: 24, padding: '0 6px', borderColor: 'transparent', color: 'var(--text-faint)' }}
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
                        <span className="path" title={entry.target}>{renderPath(entry)}</span>
                      </td>
                      <td title={entry.message || entry.reason}>
                        <OrganizeBadge
                          status={entry.status}
                          conflict={entry.conflict}
                          duplicate={entry.duplicate}
                          action={entry.action}
                          author={entry.author}
                        />
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  )
}

const chipStyle: React.CSSProperties = {
  display: 'inline-flex', alignItems: 'center', gap: 8, height: 40, padding: '0 16px',
  borderRadius: 'var(--radius)', background: 'var(--surface)', border: '1px solid var(--line)',
  fontSize: 'var(--fs-sm)', color: 'var(--text-muted)',
}
const dotStyle: React.CSSProperties = { width: 8, height: 8, borderRadius: '50%', display: 'inline-block' }
const checkStyle: React.CSSProperties = { width: 18, height: 18, accentColor: 'var(--primary)', cursor: 'pointer' }

function confStyle(confidence: number): React.CSSProperties {
  const base: React.CSSProperties = {
    fontFamily: 'var(--font-mono)', fontSize: 12, padding: '1px 7px', borderRadius: 999,
    border: '1px solid var(--line)', color: 'var(--text-muted)',
  }
  if (confidence >= 0.95) return { ...base, color: 'var(--success)', borderColor: 'var(--success-soft)', background: 'var(--success-soft)' }
  if (confidence >= 0.6) return { ...base, color: 'var(--warning)', borderColor: 'var(--warning-soft)', background: 'var(--warning-soft)' }
  return base
}

function renderPath(entry: OrganizeEntry) {
  // 目标路径形如 <sync_root>/mp3|mp4|未整理/<...>/<file>：只展示库内相对部分并突出目录
  const target = (entry.target || '').replace(/\\/g, '/')
  const markers = ['/mp3/', '/mp4/', '/未整理/']
  let idx = -1
  for (const m of markers) {
    const i = target.indexOf(m)
    if (i >= 0) { idx = i; break }
  }
  if (idx >= 0) {
    const rel = target.slice(idx + 1)
    const lastSlash = rel.lastIndexOf('/')
    const dir = rel.slice(0, lastSlash + 1)
    const file = rel.slice(lastSlash + 1)
    return <><b>{dir}</b>{file}</>
  }
  // 兜底：只显示文件名
  const lastSlash = target.lastIndexOf('/')
  return lastSlash >= 0 ? target.slice(lastSlash + 1) : target
}
