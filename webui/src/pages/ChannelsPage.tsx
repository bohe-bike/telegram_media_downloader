import { useCallback, useEffect, useState } from 'react'
import { api, AuthRequiredError } from '../api/client'
import type { AutoSyncStatus, ChannelSubscription } from '../api/types'
import { Icon } from '../components/Icon'
import { MASK_TEXT, usePrivacy } from '../lib/usePrivacy'

interface Props {
  onAuthRequired: () => void
  onCount?: (n: number) => void
}

interface EditorState {
  open: boolean
  originalChatId: string
  chatId: string
  lastReadId: string
  downloadFilter: string
  uploadChatId: string
  autoSync: boolean
}

const EMPTY_EDITOR: EditorState = {
  open: false,
  originalChatId: '',
  chatId: '',
  lastReadId: '0',
  downloadFilter: '',
  uploadChatId: '',
  autoSync: true,
}

export function ChannelsPage({ onAuthRequired, onCount }: Props) {
  const { privacyMode } = usePrivacy()
  const [channels, setChannels] = useState<ChannelSubscription[]>([])
  const [canSync, setCanSync] = useState(false)
  const [canSyncAll, setCanSyncAll] = useState(false)
  const [autoSyncStatus, setAutoSyncStatus] = useState<AutoSyncStatus | null>(null)
  const [loading, setLoading] = useState(true)
  const [busyKey, setBusyKey] = useState('')
  const [toast, setToast] = useState('')
  const [editor, setEditor] = useState<EditorState>(EMPTY_EDITOR)
  const [revealEditorFields, setRevealEditorFields] = useState(false)

  useEffect(() => {
    if (privacyMode) setRevealEditorFields(false)
  }, [privacyMode])

  const load = useCallback(async () => {
    try {
      const data = await api.getChannels()
      setChannels(data.channels)
      setCanSync(data.can_sync)
      setCanSyncAll(Boolean(data.can_sync_all))
      setAutoSyncStatus(data.auto_sync_status || null)
      onCount?.(data.total)
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('读取频道订阅列表失败')
    } finally {
      setLoading(false)
    }
  }, [onAuthRequired, onCount])

  useEffect(() => {
    load()
  }, [load])

  function openCreate() {
    setRevealEditorFields(false)
    setEditor({ ...EMPTY_EDITOR, open: true })
    setToast('')
  }

  function openEdit(ch: ChannelSubscription) {
    setRevealEditorFields(false)
    setEditor({
      open: true,
      originalChatId: ch.chat_id_str,
      chatId: ch.chat_id_str,
      lastReadId: String(ch.last_read_message_id),
      downloadFilter: ch.download_filter || '',
      uploadChatId: ch.upload_telegram_chat_id || '',
      autoSync: ch.auto_sync !== false,
    })
    setToast('')
  }

  async function handleSave(e: React.FormEvent) {
    e.preventDefault()
    if (!editor.chatId.trim()) {
      setToast('请填写频道 ID 或 @用户名')
      return
    }
    setBusyKey('__save__')
    setToast('')
    try {
      const res = await api.saveChannel({
        chat_id: editor.chatId.trim(),
        ...(editor.originalChatId ? { original_chat_id: editor.originalChatId } : {}),
        last_read_message_id: Math.max(0, Number(editor.lastReadId) || 0),
        download_filter: editor.downloadFilter.trim(),
        upload_telegram_chat_id: editor.uploadChatId.trim(),
        auto_sync: editor.autoSync,
      })
      setToast(res.message)
      if (res.ok) {
        setChannels(res.channels)
        if (res.auto_sync_status) setAutoSyncStatus(res.auto_sync_status)
        onCount?.(res.total)
        setEditor(EMPTY_EDITOR)
      }
    } catch (err) {
      if (err instanceof AuthRequiredError) onAuthRequired()
      else setToast('保存频道订阅失败')
    } finally {
      setBusyKey('')
    }
  }

  async function handleSyncAll() {
    setBusyKey('__sync_all__')
    setToast('')
    try {
      const res = await api.syncAllChannels()
      setToast(res.message)
      if (res.auto_sync_status) setAutoSyncStatus(res.auto_sync_status)
    } catch (err) {
      if (err instanceof AuthRequiredError) onAuthRequired()
      else setToast('一键同步全部频道失败')
    } finally {
      setBusyKey('')
    }
  }

  async function handleDelete(ch: ChannelSubscription) {
    if (!window.confirm(`确认移除频道订阅 ${privacyMode ? MASK_TEXT : ch.chat_id_str} 吗？`)) return
    setBusyKey(`del:${ch.chat_id_str}`)
    setToast('')
    try {
      const res = await api.deleteChannel(ch.chat_id)
      setToast(res.message)
      if (res.ok) {
        setChannels(res.channels)
        onCount?.(res.total)
      }
    } catch (err) {
      if (err instanceof AuthRequiredError) onAuthRequired()
      else setToast('删除频道订阅失败')
    } finally {
      setBusyKey('')
    }
  }

  async function handleSync(ch: ChannelSubscription) {
    setBusyKey(`sync:${ch.chat_id_str}`)
    setToast('')
    try {
      const res = await api.syncChannel({
        chat_id: ch.chat_id,
        start_id: Math.max(1, ch.last_read_message_id + 1),
        download_filter: ch.download_filter || undefined,
      })
      setToast(res.message)
    } catch (err) {
      if (err instanceof AuthRequiredError) onAuthRequired()
      else setToast('触发单频道扫描失败')
    } finally {
      setBusyKey('')
    }
  }

  const totalRetry = channels.reduce((acc, c) => acc + c.ids_to_retry_count, 0)
  const withFilter = channels.filter((c) => Boolean(c.download_filter)).length

  return (
    <>
      <div className="topbar">
        <div className="topbar__title">
          <span className="hud-kicker">频道管理</span>
          <h1>频道订阅管理</h1>
          <p>CONFIG.YAML CHANNELS · READ CURSOR · FILTER RULES · ON-DEMAND SYNC</p>
        </div>
        <div className="topbar__spacer" />
        {toast && <span className="mono" style={{ fontSize: 12, color: 'var(--accent)' }}>{toast}</span>}
        <button className="btn btn--sm" onClick={load} disabled={loading}>
          <Icon name="refresh" size={14} /> 刷新
        </button>
        <button
          className="btn btn--sm"
          onClick={handleSyncAll}
          disabled={busyKey === '__sync_all__' || channels.length === 0 || !canSyncAll}
          title={canSyncAll ? '立即扫描全部启用自动追更的频道' : '启动主程序后可用'}
        >
          <Icon name="play" size={13} /> {busyKey === '__sync_all__' ? '同步中…' : '一键同步全部'}
        </button>
        <button className="btn btn--primary" onClick={openCreate}>
          <Icon name="plus" size={15} /> 添加频道订阅
        </button>
      </div>

      <div className="stat-grid" style={{ marginBottom: 18 }}>
        <div className="card stat">
          <div className="stat__head">
            <span className="stat__k">已订阅频道</span>
            <span className="stat__tag">已订阅频道</span>
          </div>
          <div className="stat__v">{channels.length} <span>个</span></div>
          <div className="stat__sub">SYNCED WITH CONFIG.YAML</div>
        </div>
        <div className="card stat">
          <div className="stat__head">
            <span className="stat__k">定时追更</span>
            <span className="stat__tag">定时自动追更</span>
          </div>
          <div className="stat__v">
            {autoSyncStatus?.enabled ? `${autoSyncStatus.interval_minutes}` : 'OFF'}
            <span>{autoSyncStatus?.enabled ? ' 分钟' : ''}</span>
          </div>
          <div className="stat__sub">
            {autoSyncStatus?.last_message
              ? autoSyncStatus.last_message
              : autoSyncStatus?.enabled
                ? '已启用 · 可在系统设置调整周期'
                : '未启用 · 可在系统设置开启'}
          </div>
        </div>
        <div className="card stat">
          <div className="stat__head">
            <span className="stat__k">重试队列</span>
            <span className="stat__tag">过滤 {withFilter} · 待重试</span>
          </div>
          <div className="stat__v">{totalRetry} <span>条</span></div>
          <div className="stat__sub">
            {canSync ? '在线 · 支持单频道即时扫描' : 'PREVIEW // 仅管理配置（启动主程序可即时扫描）'}
          </div>
        </div>
      </div>

      <div className="tablecard">
        {loading ? (
          <div className="empty">正在读取频道订阅配置…</div>
        ) : channels.length === 0 ? (
          <div className="empty">
            <div style={{ marginBottom: 10 }}>[ EMPTY // 尚未配置任何 Telegram 频道订阅 ]</div>
            <button className="btn btn--primary btn--sm" onClick={openCreate}>
              <Icon name="plus" size={14} /> 添加第一个频道
            </button>
          </div>
        ) : (
          <table className="tbl">
            <thead>
              <tr>
                <th>频道 ID / 标识</th>
                <th>已读消息 ID</th>
                <th>下载过滤表达式</th>
                <th>重试 / 进度</th>
                <th style={{ width: 250, textAlign: 'right' }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {channels.map((ch) => (
                <tr key={ch.chat_id_str}>
                  <td>
                    <div className="mono" style={{ fontWeight: 600, color: 'var(--text)' }}>
                      {privacyMode ? MASK_TEXT : ch.chat_id_str}
                    </div>
                    {ch.upload_telegram_chat_id && (
                      <div className="mono muted" style={{ fontSize: 11, marginTop: 2 }}>
                        FORWARD → {privacyMode ? MASK_TEXT : ch.upload_telegram_chat_id}
                      </div>
                    )}
                  </td>
                  <td className="mono">#{ch.last_read_message_id}</td>
                  <td>
                    {ch.download_filter ? (
                      <code className="mono" style={{ fontSize: 12, color: 'var(--accent)', wordBreak: 'break-all' }}>
                        {privacyMode ? MASK_TEXT : ch.download_filter}
                      </code>
                    ) : (
                      <span className="mono muted" style={{ fontSize: 12 }}>ALL // 无过滤（全量）</span>
                    )}
                  </td>
                  <td>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <span className={`badge ${ch.auto_sync !== false ? 'badge--planned' : 'badge--skipped'}`}>
                        <i className="dot" /> {ch.auto_sync !== false ? 'AUTO' : 'MANUAL'}
                      </span>
                      {ch.ids_to_retry_count > 0 ? (
                        <span className="badge badge--retrying">
                          <i className="dot" /> 重试 {ch.ids_to_retry_count}
                        </span>
                      ) : (
                        <span className="badge badge--done">
                          <i className="dot" /> READY
                        </span>
                      )}
                      {ch.total_task > 0 && (
                        <span className="mono muted" style={{ fontSize: 11 }}>
                          {ch.finish_task}/{ch.total_task}
                        </span>
                      )}
                    </div>
                  </td>
                  <td style={{ textAlign: 'right' }}>
                    <div style={{ display: 'inline-flex', gap: 6, justifyContent: 'flex-end' }}>
                      <button
                        className="btn btn--sm btn--primary"
                        disabled={busyKey === `sync:${ch.chat_id_str}`}
                        onClick={() => handleSync(ch)}
                        title={`从消息 #${ch.last_read_message_id + 1} 起立即扫描该频道`}
                      >
                        <Icon name="play" size={12} /> {busyKey === `sync:${ch.chat_id_str}` ? '扫描中…' : '立即扫描'}
                      </button>
                      <button className="btn btn--sm" onClick={() => openEdit(ch)}>
                        <Icon name="edit" size={12} /> 编辑
                      </button>
                      <button
                        className="btn btn--sm btn--ghost"
                        style={{ color: 'var(--danger)' }}
                        disabled={busyKey === `del:${ch.chat_id_str}`}
                        onClick={() => handleDelete(ch)}
                      >
                        <Icon name="trash" size={12} />
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {editor.open && (
        <div className="hud-modal-backdrop" onClick={() => setEditor(EMPTY_EDITOR)}>
          <form className="hud-modal card" onClick={(e) => e.stopPropagation()} onSubmit={handleSave}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16, gap: 8 }}>
              <div>
                <span className="hud-kicker">频道订阅 · {editor.originalChatId ? 'EDIT' : 'NEW'}</span>
                <h3 className="display" style={{ margin: '4px 0 0', fontSize: 17 }}>
                  {editor.originalChatId
                    ? (privacyMode ? `编辑频道 ${MASK_TEXT}` : `编辑频道 ${editor.originalChatId}`)
                    : '添加频道订阅'}
                </h3>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                {privacyMode && (
                  <button
                    type="button"
                    className="btn btn--sm btn--ghost"
                    onClick={() => setRevealEditorFields((v) => !v)}
                  >
                    <Icon name={revealEditorFields ? 'eye-off' : 'eye'} size={14} />
                    {revealEditorFields ? '隐藏内容' : '显示内容'}
                  </button>
                )}
                <button type="button" className="btn btn--sm btn--ghost" onClick={() => setEditor(EMPTY_EDITOR)}>
                  <Icon name="x" size={15} />
                </button>
              </div>
            </div>

            <div className="form-row">
              <label>频道 ID、@用户名 或 t.me 链接</label>
              <input
                className="field mono"
                type={privacyMode && !revealEditorFields ? 'password' : 'text'}
                autoComplete="off"
                value={editor.chatId}
                onChange={(e) => setEditor((p) => ({ ...p, chatId: e.target.value }))}
                placeholder="例如 -1001234567890、@my_asmr_channel 或 me"
                autoFocus
              />
            </div>

            <div className="form-two">
              <div className="form-row">
                <label>起始消息 ID（0 表示从头）</label>
                <input
                  type="number"
                  min={0}
                  className="field mono"
                  value={editor.lastReadId}
                  onChange={(e) => setEditor((p) => ({ ...p, lastReadId: e.target.value }))}
                />
              </div>
              <div className="form-row">
                <label>转发目标频道（可选）</label>
                <input
                  className="field mono"
                  type={privacyMode && !revealEditorFields ? 'password' : 'text'}
                  autoComplete="off"
                  value={editor.uploadChatId}
                  onChange={(e) => setEditor((p) => ({ ...p, uploadChatId: e.target.value }))}
                  placeholder="留空不转发"
                />
              </div>
            </div>

            <div className="form-row">
              <label>下载过滤表达式（可选）</label>
              <input
                className="field mono"
                type={privacyMode && !revealEditorFields ? 'password' : 'text'}
                autoComplete="off"
                value={editor.downloadFilter}
                onChange={(e) => setEditor((p) => ({ ...p, downloadFilter: e.target.value }))}
                placeholder="例如 media_type == audio or file_size > 10MB"
              />
            </div>

            <div className="form-row">
              <label className="check-line">
                <input
                  type="checkbox"
                  className="rowcheck"
                  checked={editor.autoSync}
                  onChange={(e) => setEditor((p) => ({ ...p, autoSync: e.target.checked }))}
                />
                参与定时自动追更（开启全局自动追更或点击「一键同步全部」时自动增量扫描）
              </label>
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, marginTop: 18 }}>
              <button type="button" className="btn btn--ghost" onClick={() => setEditor(EMPTY_EDITOR)}>
                取消
              </button>
              <button type="submit" className="btn btn--primary" disabled={busyKey === '__save__'}>
                <Icon name="check-circle" size={14} /> {busyKey === '__save__' ? '保存中…' : '保存订阅'}
              </button>
            </div>
          </form>
        </div>
      )}
    </>
  )
}
