import { useEffect, useMemo, useState } from 'react'
import type { MutableRefObject } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api, AuthRequiredError } from '../api/client'
import type { AppSettings, ConflictPolicy, VerifyTargetMode } from '../api/types'
import { Icon } from '../components/Icon'
import { TelegramAuthCard } from '../components/TelegramAuthCard'
import { MASK_TEXT, usePrivacy } from '../lib/usePrivacy'

export interface SettingsDraftSnapshot {
  settings: AppSettings
  savedSnapshot: string
  markersText: string
  extraDirsText: string
  archivePasswordsText: string
  peachExtSourcesText: string
  peachMountsText: string
  tgBotTokenInput: string
  embyKeyInput: string
  jellyfinKeyInput: string
  navidromePassInput: string
}

interface Props {
  onAuthRequired: () => void
  onDirtyChange?: (dirty: boolean) => void
  draftRef?: MutableRefObject<SettingsDraftSnapshot | null>
}

type SettingsTab = 'general' | 'organize' | 'integrations' | 'notify'

const SETTINGS_TABS: Array<{ key: SettingsTab; label: string; icon: 'download' | 'folder' | 'grid' | 'send' }> = [
  { key: 'general', label: '基础与下载', icon: 'download' },
  { key: 'organize', label: '整理与归档', icon: 'folder' },
  { key: 'integrations', label: '联动服务', icon: 'grid' },
  { key: 'notify', label: '通知与刷新', icon: 'send' },
]

function parseSettingsTab(raw: string | null): SettingsTab {
  if (raw === 'general' || raw === 'organize' || raw === 'integrations' || raw === 'notify') {
    return raw
  }
  return 'general'
}

export function SettingsPage({ onAuthRequired, onDirtyChange, draftRef }: Props) {
  const { privacyMode } = usePrivacy()
  const [searchParams, setSearchParams] = useSearchParams()
  const [tab, setTab] = useState<SettingsTab>(() => parseSettingsTab(searchParams.get('section')))
  const [settings, setSettings] = useState<AppSettings | null>(null)
  const [savedSnapshot, setSavedSnapshot] = useState('')
  const [revealSensitive, setRevealSensitive] = useState(false)
  const [markersText, setMarkersText] = useState('')
  const [extraDirsText, setExtraDirsText] = useState('')
  const [archivePasswordsText, setArchivePasswordsText] = useState('')
  const [peachExtSourcesText, setPeachExtSourcesText] = useState('')
  const [peachMountsText, setPeachMountsText] = useState('')
  const [tgBotTokenInput, setTgBotTokenInput] = useState('')
  const [embyKeyInput, setEmbyKeyInput] = useState('')
  const [jellyfinKeyInput, setJellyfinKeyInput] = useState('')
  const [navidromePassInput, setNavidromePassInput] = useState('')
  const [saving, setSaving] = useState(false)
  const [testingNotify, setTestingNotify] = useState(false)
  const [testingMedia, setTestingMedia] = useState(false)
  const [testingMeTube, setTestingMeTube] = useState(false)
  const [metubeTestResult, setMetubeTestResult] = useState<{ ok: boolean; message: string } | null>(null)
  const [runningAuto, setRunningAuto] = useState(false)
  const [extractingArchives, setExtractingArchives] = useState(false)
  const [toast, setToast] = useState('')

  useEffect(() => {
    const next = parseSettingsTab(searchParams.get('section'))
    setTab(next)
  }, [searchParams])

  const selectTab = (next: SettingsTab) => {
    setTab(next)
    const params = new URLSearchParams(searchParams)
    if (next === 'general') params.delete('section')
    else params.set('section', next)
    setSearchParams(params, { replace: true })
  }

  const currentSnapshot = useMemo(() => {
    if (!settings) return ''
    return JSON.stringify({
      settings,
      markersText,
      extraDirsText,
      archivePasswordsText,
      peachExtSourcesText,
      peachMountsText,
      tgBotTokenInput,
      embyKeyInput,
      jellyfinKeyInput,
      navidromePassInput,
    })
  }, [
    archivePasswordsText,
    embyKeyInput,
    extraDirsText,
    jellyfinKeyInput,
    markersText,
    navidromePassInput,
    peachExtSourcesText,
    peachMountsText,
    settings,
    tgBotTokenInput,
  ])

  const isDirty = Boolean(savedSnapshot && currentSnapshot && savedSnapshot !== currentSnapshot)

  useEffect(() => {
    if (privacyMode) setRevealSensitive(false)
  }, [privacyMode])

  useEffect(() => {
    onDirtyChange?.(isDirty)
    if (!draftRef) return
    if (isDirty && settings) {
      draftRef.current = {
        settings,
        savedSnapshot,
        markersText,
        extraDirsText,
        archivePasswordsText,
        peachExtSourcesText,
        peachMountsText,
        tgBotTokenInput,
        embyKeyInput,
        jellyfinKeyInput,
        navidromePassInput,
      }
    } else if (!isDirty) {
      draftRef.current = null
    }
  }, [
    archivePasswordsText,
    draftRef,
    embyKeyInput,
    extraDirsText,
    isDirty,
    jellyfinKeyInput,
    markersText,
    navidromePassInput,
    onDirtyChange,
    peachExtSourcesText,
    peachMountsText,
    savedSnapshot,
    settings,
    tgBotTokenInput,
  ])

  useEffect(() => {
    if (!isDirty) return
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => window.removeEventListener('beforeunload', onBeforeUnload)
  }, [isDirty])

  useEffect(() => {
    const cached = draftRef?.current
    if (cached) {
      setSettings(cached.settings)
      setSavedSnapshot(cached.savedSnapshot)
      setMarkersText(cached.markersText)
      setExtraDirsText(cached.extraDirsText)
      setArchivePasswordsText(cached.archivePasswordsText)
      setPeachExtSourcesText(cached.peachExtSourcesText)
      setPeachMountsText(cached.peachMountsText)
      setTgBotTokenInput(cached.tgBotTokenInput)
      setEmbyKeyInput(cached.embyKeyInput)
      setJellyfinKeyInput(cached.jellyfinKeyInput)
      setNavidromePassInput(cached.navidromePassInput)
      return
    }
    api.getSettings()
      .then((data) => {
        const nextMarkers = (data.organize.source_markers || []).join('\n')
        const nextExtraDirs = (data.organize.extra_scan_dirs || []).join('\n')
        const nextPasswords = (data.archive?.passwords || []).join('\n')
        const nextPeachExt = (data.peach?.external_sources || []).join('\n')
        const nextPeachMounts = Object.entries(data.peach?.mounts || {})
          .map(([k, v]) => `${k}=${v}`)
          .join('\n')
        setSettings(data)
        setMarkersText(nextMarkers)
        setExtraDirsText(nextExtraDirs)
        setArchivePasswordsText(nextPasswords)
        setPeachExtSourcesText(nextPeachExt)
        setPeachMountsText(nextPeachMounts)
        setSavedSnapshot(JSON.stringify({
          settings: data,
          markersText: nextMarkers,
          extraDirsText: nextExtraDirs,
          archivePasswordsText: nextPasswords,
          peachExtSourcesText: nextPeachExt,
          peachMountsText: nextPeachMounts,
          tgBotTokenInput: '',
          embyKeyInput: '',
          jellyfinKeyInput: '',
          navidromePassInput: '',
        }))
      })
      .catch((e) => {
        if (e instanceof AuthRequiredError) onAuthRequired()
      })
  }, [draftRef, onAuthRequired])

  function patchOrg<K extends keyof AppSettings['organize']>(key: K, val: AppSettings['organize'][K]) {
    setSettings((prev) => (prev ? { ...prev, organize: { ...prev.organize, [key]: val } } : prev))
  }

  function patchGen<K extends keyof AppSettings['general']>(key: K, val: AppSettings['general'][K]) {
    setSettings((prev) => (prev ? { ...prev, general: { ...prev.general, [key]: val } } : prev))
  }

  function patchNotify<K extends keyof AppSettings['notify']>(key: K, val: AppSettings['notify'][K]) {
    setSettings((prev) => (prev ? { ...prev, notify: { ...prev.notify, [key]: val } } : prev))
  }

  function patchMediaServer<K extends keyof AppSettings['media_server']>(key: K, val: AppSettings['media_server'][K]) {
    setSettings((prev) => (prev ? { ...prev, media_server: { ...prev.media_server, [key]: val } } : prev))
  }

  function patchMeTube<K extends keyof AppSettings['metube']>(key: K, val: AppSettings['metube'][K]) {
    setSettings((prev) => (prev ? { ...prev, metube: { ...prev.metube, [key]: val } } : prev))
  }

  function patchDiskGuard<K extends keyof AppSettings['disk_guard']>(key: K, val: AppSettings['disk_guard'][K]) {
    setSettings((prev) => (prev ? { ...prev, disk_guard: { ...prev.disk_guard, [key]: val } } : prev))
  }

  function patchArchive<K extends keyof AppSettings['archive']>(key: K, val: AppSettings['archive'][K]) {
    setSettings((prev) => (prev ? { ...prev, archive: { ...prev.archive, [key]: val } } : prev))
  }

  function patchPeach<K extends keyof NonNullable<AppSettings['peach']>>(key: K, val: NonNullable<AppSettings['peach']>[K]) {
    setSettings((prev) => {
      if (!prev) return prev
      const cur = prev.peach || {
        enable: false,
        library_root: '',
        external_sources_dir: '',
        external_sources: [],
        data_dir: 'log/peach',
        peach_config_path: '/peach/config.toml',
        peach_db_path: '/peach/database/ledger.db',
        peach_url: '',
        peach_token_file: '',
        mounts: {},
        legacy_sources_dir: '',
        legacy_target_dir: '',
        auto_organize_minutes: 0,
        auto_clean_tags_minutes: 0,
        auto_dislike_seconds: 60,
        maintenance_hours: 24,
      }
      return { ...prev, peach: { ...cur, [key]: val } }
    })
  }

  function patchXLikes<K extends keyof NonNullable<AppSettings['x_likes']>>(key: K, val: NonNullable<AppSettings['x_likes']>[K]) {
    setSettings((prev) => {
      if (!prev) return prev
      const cur = prev.x_likes || {
        enable: false,
        download_dir: '',
        data_dir: 'log/x_likes',
        cookies_file: 'sessions/x_cookies.txt',
        cookies_from_browser: '',
        video_only: true,
        auto_sync_enable: false,
        auto_sync_interval_minutes: 120,
        auto_sync_max_posts: 80,
        sleep_request_min: 1.0,
        sleep_request_max: 2.5,
        archive_by_author: true,
      }
      return { ...prev, x_likes: { ...cur, [key]: val } }
    })
  }

  async function handleExtractArchivesNow() {
    setExtractingArchives(true)
    setToast('')
    try {
      const res = await api.extractArchivesNow()
      if (draftRef) draftRef.current = null
      onDirtyChange?.(false)
      setToast(res.message)
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('扫描解压压缩包失败')
    } finally {
      setExtractingArchives(false)
    }
  }

  async function handleTestMeTube() {
    if (!settings) return
    setTestingMeTube(true)
    setMetubeTestResult(null)
    setToast('')
    try {
      const res = await api.testMeTube(settings.metube)
      setMetubeTestResult({ ok: Boolean(res.ok), message: res.message })
      if (draftRef) draftRef.current = null
      onDirtyChange?.(false)
      setToast(res.message)
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else {
        const msg = 'MeTube 连接测试失败（请检查地址、端口及容器网络连通性）'
        setMetubeTestResult({ ok: false, message: msg })
        setToast(msg)
      }
    } finally {
      setTestingMeTube(false)
    }
  }

  async function handleTestMediaServer() {
    if (!settings) return
    setTestingMedia(true)
    setToast('')
    try {
      const res = await api.testMediaServer({
        ...settings.media_server,
        ...(embyKeyInput.trim() ? { emby_api_key: embyKeyInput.trim() } : {}),
        ...(jellyfinKeyInput.trim() ? { jellyfin_api_key: jellyfinKeyInput.trim() } : {}),
        ...(navidromePassInput.trim() ? { navidrome_password: navidromePassInput.trim() } : {}),
      })
      if (draftRef) draftRef.current = null
      onDirtyChange?.(false)
      setToast(res.message)
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('媒体服务器刷新请求失败')
    } finally {
      setTestingMedia(false)
    }
  }

  async function handleRunAutoOrganizeNow() {
    if (!settings) return
    setRunningAuto(true)
    setToast('')
    try {
      const res = await api.runAutoOrganizeNow(settings.organize.auto_backup_cleanup_enable)
      if (draftRef) draftRef.current = null
      onDirtyChange?.(false)
      setToast(res.message)
      setSettings((prev) =>
        prev
          ? {
              ...prev,
              organize: {
                ...prev.organize,
                scheduler_status: res.status,
              },
            }
          : prev,
      )
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('执行高置信自动整理失败')
    } finally {
      setRunningAuto(false)
    }
  }

  async function handleTestNotify() {
    if (!settings) return
    setTestingNotify(true)
    setToast('')
    try {
      const res = await api.testNotification({
        ...settings.notify,
        ...(tgBotTokenInput.trim() ? { telegram_bot_token: tgBotTokenInput.trim() } : {}),
      })
      if (draftRef) draftRef.current = null
      onDirtyChange?.(false)
      setToast(res.message)
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('测试通知请求失败')
    } finally {
      setTestingNotify(false)
    }
  }

  async function handleSave(e: React.FormEvent) {
    e.preventDefault()
    if (!settings) return
    setSaving(true)
    setToast('')
    try {
      const markers = markersText
        .split(/[\n,，]+/)
        .map((s) => s.trim())
        .filter(Boolean)
      const extraDirs = extraDirsText
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean)
      const archivePasswords = archivePasswordsText
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean)
      const peachExtSources = peachExtSourcesText
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean)
      const peachMounts: Record<string, string> = {}
      for (const rawLine of peachMountsText.split(/\r?\n/)) {
        const line = rawLine.trim()
        if (!line) continue
        const eq = line.indexOf('=')
        if (eq > 0) {
          const k = line.slice(0, eq).trim()
          const v = line.slice(eq + 1).trim()
          if (k && v) peachMounts[k] = v
        }
      }
      const res = await api.saveSettings({
        general: settings.general,
        organize: { ...settings.organize, source_markers: markers, extra_scan_dirs: extraDirs },
        notify: {
          ...settings.notify,
          ...(tgBotTokenInput.trim() ? { telegram_bot_token: tgBotTokenInput.trim() } : {}),
        },
        media_server: {
          ...settings.media_server,
          ...(embyKeyInput.trim() ? { emby_api_key: embyKeyInput.trim() } : {}),
          ...(jellyfinKeyInput.trim() ? { jellyfin_api_key: jellyfinKeyInput.trim() } : {}),
          ...(navidromePassInput.trim() ? { navidrome_password: navidromePassInput.trim() } : {}),
        },
        metube: settings.metube,
        disk_guard: settings.disk_guard,
        archive: { ...settings.archive, passwords: archivePasswords },
        ...(settings.peach
          ? { peach: { ...settings.peach, external_sources: peachExtSources, mounts: peachMounts } }
          : {}),
        ...(settings.x_likes ? { x_likes: settings.x_likes } : {}),
      })
      const nextMarkers = (res.settings.organize.source_markers || []).join('\n')
      const nextExtraDirs = (res.settings.organize.extra_scan_dirs || []).join('\n')
      const nextPasswords = (res.settings.archive?.passwords || []).join('\n')
      const nextPeachExt = (res.settings.peach?.external_sources || []).join('\n')
      const nextPeachMounts = Object.entries(res.settings.peach?.mounts || {})
        .map(([k, v]) => `${k}=${v}`)
        .join('\n')
      setSettings(res.settings)
      setMarkersText(nextMarkers)
      setExtraDirsText(nextExtraDirs)
      setArchivePasswordsText(nextPasswords)
      setPeachExtSourcesText(nextPeachExt)
      setPeachMountsText(nextPeachMounts)
      setTgBotTokenInput('')
      setEmbyKeyInput('')
      setJellyfinKeyInput('')
      setNavidromePassInput('')
      setSavedSnapshot(JSON.stringify({
        settings: res.settings,
        markersText: nextMarkers,
        extraDirsText: nextExtraDirs,
        archivePasswordsText: nextPasswords,
        peachExtSourcesText: nextPeachExt,
        peachMountsText: nextPeachMounts,
        tgBotTokenInput: '',
        embyKeyInput: '',
        jellyfinKeyInput: '',
        navidromePassInput: '',
      }))
      if (draftRef) draftRef.current = null
      onDirtyChange?.(false)
      setToast(res.message)
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setToast('保存设置失败，请查看日志')
    } finally {
      setSaving(false)
    }
  }

  return (
    <>
      <div className="topbar">
        <div className="topbar__title">
          <h1>系统设置</h1>
          <p>切换页签保留已修改内容，统一点击右侧保存生效</p>
        </div>
        <div className="topbar__spacer" />
        {privacyMode && (
          <button
            type="button"
            className="btn btn--sm"
            onClick={() => setRevealSensitive((v) => !v)}
          >
            <Icon name={revealSensitive ? 'eye-off' : 'eye'} size={14} />
            {revealSensitive ? '隐藏路径与密码' : '显示路径与密码'}
          </button>
        )}
        {isDirty && (
          <span className="badge badge--retrying" role="status">
            <i className="dot" /> 有未保存修改
          </span>
        )}
        <button className="btn btn--primary" type="submit" form="settings-form" disabled={saving || !settings}>
          <Icon name="check-circle" size={15} /> {saving ? '保存中…' : '保存并生效'}
        </button>
      </div>

      {toast && (
        <div className="settings-toast" role="status">
          <span>{toast}</span>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            style={{ height: 24, padding: '0 6px', color: 'var(--primary-on)' }}
            aria-label="关闭提示"
            onClick={() => setToast('')}
          >
            <Icon name="x" size={14} />
          </button>
        </div>
      )}

      <nav className="subnav" role="tablist" aria-label="系统设置分类" style={{ flexWrap: 'wrap' }}>
        {SETTINGS_TABS.map((item) => {
          const active = tab === item.key
          return (
            <button
              key={item.key}
              id={`settings-tab-${item.key}`}
              type="button"
              role="tab"
              aria-selected={active}
              aria-controls={`settings-panel-${item.key}`}
              className={active ? 'subnav__btn is-active' : 'subnav__btn'}
              onClick={() => selectTab(item.key)}
            >
              <Icon name={item.icon} size={15} />
              {item.label}
            </button>
          )
        })}
      </nav>

      <form id="settings-form" onSubmit={handleSave}>
        {!settings ? (
          <div className="card empty">正在读取配置…</div>
        ) : (
          <>
            {/* Tab 1: 基础与下载 */}
            {tab === 'general' && (
              <div id="settings-panel-general" role="tabpanel" aria-labelledby="settings-tab-general">
                <TelegramAuthCard onAuthRequired={onAuthRequired} />

                <div className="settings-grid">
                  <div className="settings-col">
                    <section className="card settings-card">
                      <div className="settings-card__head">
                        <h3 className="display settings-card__title">下载与重试</h3>
                      </div>

                      <div className="form-two">
                        <div className="form-row">
                          <label>最大并发数（重启生效）</label>
                          <input
                            type="number"
                            min={1}
                            max={64}
                            className="field mono"
                            value={settings.general.max_download_task}
                            onChange={(e) => patchGen('max_download_task', Number(e.target.value) || 1)}
                          />
                        </div>
                        <div className="form-row">
                          <label>失败重试次数</label>
                          <input
                            type="number"
                            min={0}
                            max={20}
                            className="field mono"
                            value={settings.general.failed_download_retry_count}
                            onChange={(e) => patchGen('failed_download_retry_count', Math.max(0, Number(e.target.value) || 0))}
                          />
                        </div>
                      </div>

                      <div className="form-two">
                        <div className="form-row">
                          <label>重试间隔（秒）</label>
                          <input
                            type="number"
                            min={1}
                            max={3600}
                            className="field mono"
                            value={settings.general.failed_download_retry_interval}
                            onChange={(e) => patchGen('failed_download_retry_interval', Math.max(1, Number(e.target.value) || 1))}
                          />
                        </div>
                        <div className="form-row">
                          <label>单文件超时（秒）</label>
                          <input
                            type="number"
                            min={0}
                            max={86400}
                            className="field mono"
                            value={settings.general.download_media_timeout}
                            onChange={(e) => patchGen('download_media_timeout', Math.max(0, Number(e.target.value) || 0))}
                          />
                        </div>
                      </div>

                      <div className="settings-check-stack" style={{ paddingTop: 4 }}>
                        <label className="check-line">
                          <input
                            type="checkbox"
                            className="rowcheck"
                            checked={settings.general.enable_global_dedup}
                            onChange={(e) => patchGen('enable_global_dedup', e.target.checked)}
                          />
                          全局跨频道去重（下载前按 Telegram file_unique_id 拦截重复转发）
                        </label>

                        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', paddingTop: 8, borderTop: '1px solid var(--line-soft)' }}>
                          <label className="check-line">
                            <input
                              type="checkbox"
                              className="rowcheck"
                              checked={Boolean(settings.general.auto_sync_enable)}
                              onChange={(e) => patchGen('auto_sync_enable', e.target.checked)}
                            />
                            启用频道定时自动追更（7×24 无人值守增量扫描）
                          </label>
                          <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                            <span className="mono muted" style={{ fontSize: 11 }}>周期(分钟)</span>
                            <input
                              type="number"
                              min={5}
                              max={1440}
                              className="field mono"
                              style={{ width: 84, height: 30, padding: '0 8px' }}
                              value={settings.general.auto_sync_interval_minutes}
                              onChange={(e) => patchGen('auto_sync_interval_minutes', Math.max(5, Number(e.target.value) || 60))}
                            />
                          </div>
                        </div>
                      </div>
                    </section>

                    <section className="card settings-card">
                      <div className="settings-card__head">
                        <h3 className="display settings-card__title">运行信息</h3>
                        <span className="badge badge--done"><i className="dot" />v{settings.version}</span>
                      </div>
                      <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                        <tbody>
                          <tr style={{ borderBottom: '1px solid var(--line-soft)' }}>
                            <td className="mono muted" style={{ padding: '10px 0', width: 132, fontSize: 12 }}>SAVE_PATH</td>
                            <td className="mono" style={{ fontSize: 12, wordBreak: 'break-all' }}>
                              {privacyMode && !revealSensitive ? MASK_TEXT : (settings.general.save_path || '—')}
                            </td>
                          </tr>
                          <tr style={{ borderBottom: '1px solid var(--line-soft)' }}>
                            <td className="mono muted" style={{ padding: '10px 0', fontSize: 12 }}>PROXY</td>
                            <td className="mono" style={{ fontSize: 12, color: settings.proxy.enabled ? 'var(--accent)' : 'var(--text-faint)' }}>
                              {settings.proxy.enabled
                                ? (privacyMode && !revealSensitive ? MASK_TEXT : `${settings.proxy.scheme}://${settings.proxy.hostname}:${settings.proxy.port}`)
                                : '未配置'}
                            </td>
                          </tr>
                          <tr style={{ borderBottom: '1px solid var(--line-soft)' }}>
                            <td className="mono muted" style={{ padding: '10px 0', fontSize: 12 }}>CLOUD_DRIVE</td>
                            <td className="mono" style={{ fontSize: 12, color: settings.cloud_drive.enable_upload_file ? 'var(--success)' : 'var(--text-faint)' }}>
                              {settings.cloud_drive.enable_upload_file
                                ? (privacyMode && !revealSensitive ? MASK_TEXT : `${settings.cloud_drive.upload_adapter.toUpperCase()} → ${settings.cloud_drive.remote_dir}`)
                                : '未启用'}
                            </td>
                          </tr>
                          <tr>
                            <td className="mono muted" style={{ padding: '10px 0', fontSize: 12 }}>RULES.FILE</td>
                            <td className="mono muted" style={{ fontSize: 12 }}>log/organize_rules.json</td>
                          </tr>
                        </tbody>
                      </table>
                    </section>
                  </div>

                  <div className="settings-col">
                    <section className="card settings-card">
                      <div className="settings-card__head">
                        <h3 className="display settings-card__title">磁盘水位保护</h3>
                        <div className="settings-card__actions">
                          {settings.disk_guard.status?.ok && (
                            <span className={`badge ${settings.disk_guard.status.low ? 'badge--failed' : 'badge--done'}`}>
                              <i className="dot" /> 剩余 {settings.disk_guard.status.free_gb.toFixed(1)} GB / {settings.disk_guard.status.total_gb.toFixed(1)} GB
                            </span>
                          )}
                          <label className="check-line" style={{ fontSize: 12 }}>
                            <input
                              type="checkbox"
                              className="rowcheck"
                              checked={settings.disk_guard.enable}
                              onChange={(e) => patchDiskGuard('enable', e.target.checked)}
                            />
                            启用保护
                          </label>
                        </div>
                      </div>
                      <div className="form-two">
                        <div className="form-row">
                          <label>低空间暂停阈值（GB）</label>
                          <input
                            type="number"
                            min={0.5}
                            max={500}
                            step={0.5}
                            className="field mono"
                            value={settings.disk_guard.min_free_gb}
                            onChange={(e) => patchDiskGuard('min_free_gb', Math.max(0.5, Number(e.target.value) || 5))}
                          />
                        </div>
                        <div className="form-row">
                          <label>空间恢复阈值（GB）</label>
                          <input
                            type="number"
                            min={0.5}
                            max={1000}
                            step={0.5}
                            className="field mono"
                            value={settings.disk_guard.resume_free_gb}
                            onChange={(e) => patchDiskGuard('resume_free_gb', Math.max(settings.disk_guard.min_free_gb, Number(e.target.value) || 8))}
                          />
                        </div>
                      </div>
                      <div className="settings-check-stack">
                        <label className="check-line" style={{ fontSize: 12 }}>
                          <input type="checkbox" className="rowcheck" checked={settings.disk_guard.auto_pause} onChange={(e) => patchDiskGuard('auto_pause', e.target.checked)} />
                          低于阈值自动暂停下载队列并推送告警
                        </label>
                        <label className="check-line" style={{ fontSize: 12 }}>
                          <input type="checkbox" className="rowcheck" checked={settings.disk_guard.auto_resume} onChange={(e) => patchDiskGuard('auto_resume', e.target.checked)} />
                          空间释放至恢复阈值后自动继续下载
                        </label>
                      </div>
                    </section>

                    <section className="card settings-card">
                      <div className="settings-card__head">
                        <h3 className="display settings-card__title">压缩包自动解压</h3>
                        <div className="settings-card__actions">
                          <span className={`badge ${settings.archive.seven_z_available ? 'badge--done' : 'badge--retrying'}`}>
                            <i className="dot" /> {settings.archive.seven_z_available ? '7Z READY' : 'ZIP/TAR ONLY'}
                          </span>
                          <label className="check-line" style={{ fontSize: 12 }}>
                            <input
                              type="checkbox"
                              className="rowcheck"
                              checked={settings.archive.enable}
                              onChange={(e) => patchArchive('enable', e.target.checked)}
                            />
                            启用自动解压
                          </label>
                          <button
                            type="button"
                            className="btn btn--sm"
                            disabled={extractingArchives}
                            onClick={handleExtractArchivesNow}
                          >
                            <Icon name="folder-plus" size={13} /> {extractingArchives ? '解压中…' : '立即扫描解压'}
                          </button>
                        </div>
                      </div>
                      <div className="form-row">
                        <label>常用解压密码本（每行一个，按顺序自动尝试）</label>
                        {privacyMode && !revealSensitive ? (
                          <div className="field mono muted" style={{ height: 'auto', padding: '10px 12px', fontSize: 12 }}>
                            {MASK_TEXT}（已隐藏{archivePasswordsText.trim() ? '已保存的解压密码' : '输入内容'}，点击顶部「显示路径与密码」查看或编辑）
                          </div>
                        ) : (
                          <textarea
                            rows={3}
                            className="field mono"
                            style={{ height: 'auto', padding: '8px 12px', resize: 'vertical' }}
                            value={archivePasswordsText}
                            onChange={(e) => setArchivePasswordsText(e.target.value)}
                            placeholder="留空仅尝试无密码解压；每行填一个常见密码"
                          />
                        )}
                      </div>
                      <div className="settings-check-stack">
                        <label className="check-line" style={{ fontSize: 12 }}>
                          <input type="checkbox" className="rowcheck" checked={settings.archive.enqueue_to_organizer} onChange={(e) => patchArchive('enqueue_to_organizer', e.target.checked)} />
                          解压出的音视频自动入队整理计划（保留原频道与正文）
                        </label>
                        <label className="check-line" style={{ fontSize: 12 }}>
                          <input type="checkbox" className="rowcheck" checked={settings.archive.delete_after_extract} onChange={(e) => patchArchive('delete_after_extract', e.target.checked)} />
                          解压成功并产出媒体后删除原压缩包
                        </label>
                      </div>
                    </section>
                  </div>
                </div>
              </div>
            )}

            {/* Tab 2: 整理与归档 */}
            {tab === 'organize' && (
              <div id="settings-panel-organize" role="tabpanel" aria-labelledby="settings-tab-organize" className="settings-grid">
                <div className="settings-col">
                  <section className="card settings-card">
                    <div className="settings-card__head">
                      <h3 className="display settings-card__title">整理基础配置</h3>
                      <label className="check-line">
                        <input
                          type="checkbox"
                          className="rowcheck"
                          checked={settings.organize.enable}
                          onChange={(e) => patchOrg('enable', e.target.checked)}
                        />
                        启用整理
                      </label>
                    </div>

                    <div className="form-row">
                      <label>同步库根目录</label>
                      <input
                        className="field mono"
                        value={settings.organize.sync_root}
                        onChange={(e) => patchOrg('sync_root', e.target.value)}
                        placeholder="例如 E:\ASMR"
                      />
                    </div>

                    <div className="form-row">
                      <label>下载扫描目录（留空使用 save_path）</label>
                      <input
                        className="field mono"
                        type={privacyMode && !revealSensitive ? 'password' : 'text'}
                        autoComplete="off"
                        value={settings.organize.download_root}
                        onChange={(e) => patchOrg('download_root', e.target.value)}
                        placeholder="留空自动使用下载目录"
                      />
                    </div>

                    <div className="form-row">
                      <label>额外扫描目录（如 MeTube 下载目录，每行一个）</label>
                      {privacyMode && !revealSensitive ? (
                        <div className="field mono muted" style={{ height: 'auto', padding: '10px 12px', fontSize: 12 }}>
                          {MASK_TEXT}（隐私模式已隐藏目录列表）
                        </div>
                      ) : (
                        <textarea
                          className="field mono"
                          rows={2}
                          style={{ height: 'auto', padding: '8px 12px', resize: 'vertical' }}
                          value={extraDirsText}
                          onChange={(e) => setExtraDirsText(e.target.value)}
                          placeholder="例如 /app/downloads/metube"
                        />
                      )}
                    </div>

                    <div className="form-two">
                      <div className="form-row">
                        <label>音频目录</label>
                        <input className="field mono" type={privacyMode && !revealSensitive ? 'password' : 'text'} autoComplete="off" value={settings.organize.audio_dir} onChange={(e) => patchOrg('audio_dir', e.target.value)} />
                      </div>
                      <div className="form-row">
                        <label>视频目录</label>
                        <input className="field mono" type={privacyMode && !revealSensitive ? 'password' : 'text'} autoComplete="off" value={settings.organize.video_dir} onChange={(e) => patchOrg('video_dir', e.target.value)} />
                      </div>
                    </div>

                    <div className="form-two">
                      <div className="form-row">
                        <label>未整理目录</label>
                        <input className="field mono" value={settings.organize.pending_dir} onChange={(e) => patchOrg('pending_dir', e.target.value)} />
                      </div>
                      <div className="form-row">
                        <label>默认冲突策略</label>
                        <select
                          className="field"
                          value={settings.organize.conflict_policy}
                          onChange={(e) => patchOrg('conflict_policy', e.target.value as ConflictPolicy)}
                        >
                          <option value="skip">跳过（默认）</option>
                          <option value="rename">重命名保留 / 重复去重</option>
                          <option value="dedupe">仅清理完全重复</option>
                        </select>
                      </div>
                    </div>

                    <div className="settings-check-stack" style={{ margin: '8px 0 16px' }}>
                      <label className="check-line">
                        <input type="checkbox" className="rowcheck" checked={settings.organize.write_audio_tags} onChange={(e) => patchOrg('write_audio_tags', e.target.checked)} />
                        自动写入音频标签（artist / albumartist / album）
                      </label>
                      <label className="check-line">
                        <input type="checkbox" className="rowcheck" checked={settings.organize.fallback_move_on_tag_error} onChange={(e) => patchOrg('fallback_move_on_tag_error', e.target.checked)} />
                        标签写入失败时降级仅移动（先恢复备份）
                      </label>
                      <label className="check-line">
                        <input type="checkbox" className="rowcheck" checked={settings.organize.auto_learn_aliases} onChange={(e) => patchOrg('auto_learn_aliases', e.target.checked)} />
                        从已有作者目录自动学习别名
                      </label>
                      <label className="check-line">
                        <input type="checkbox" className="rowcheck" checked={settings.organize.scan_download_root} onChange={(e) => patchOrg('scan_download_root', e.target.checked)} />
                        启动时扫描下载目录待整理文件
                      </label>
                      <label className="check-line">
                        <input type="checkbox" className="rowcheck" checked={settings.organize.cleanup_sidecar_info_json} onChange={(e) => patchOrg('cleanup_sidecar_info_json', e.target.checked)} />
                        归档完成后自动清理 yt-dlp / MeTube 伴生 .info.json
                      </label>
                    </div>

                    <div className="form-row">
                      <label>来源水印清理列表（每行一个）</label>
                      <textarea
                        className="field mono"
                        rows={4}
                        style={{ height: 'auto', padding: '8px 12px', resize: 'vertical' }}
                        value={markersText}
                        onChange={(e) => setMarkersText(e.target.value)}
                      />
                    </div>
                  </section>
                </div>

                <div className="settings-col">
                  <section className="card settings-card">
                    <div className="settings-card__head">
                      <h3 className="display settings-card__title">CD2 / 远程挂载盘适配</h3>
                      <div className="settings-card__actions">
                        {settings.organize.mount_health?.checked && (
                          <span className={`badge ${settings.organize.mount_health.ok ? 'badge--done' : 'badge--failed'}`}>
                            <i className="dot" />
                            {settings.organize.mount_health.ok ? '挂载正常' : '挂载异常'}
                          </span>
                        )}
                        <label className="check-line" style={{ fontSize: 12 }}>
                          <input
                            type="checkbox"
                            className="rowcheck"
                            checked={settings.organize.remote_mount_mode}
                            onChange={(e) => {
                              const on = e.target.checked
                              patchOrg('remote_mount_mode', on)
                              if (on) patchOrg('verify_target_mode', 'size')
                            }}
                          />
                          零回源校验模式
                        </label>
                      </div>
                    </div>

                    {settings.organize.mount_health && !settings.organize.mount_health.ok && (
                      <div className="mono settings-inline-alert is-err">
                        [BLOCKED] {settings.organize.mount_health.error}
                      </div>
                    )}
                    {settings.organize.mount_health?.warnings?.map((w, idx) => (
                      <div key={idx} className="mono" style={{ fontSize: 11, color: 'var(--warning)', marginBottom: 10 }}>
                        [WARN] {w}
                      </div>
                    ))}

                    <div className="form-two">
                      <div className="form-row">
                        <label>备份目录（CD2 建议填 NAS 本地绝对路径）</label>
                        <input
                          className="field mono"
                          value={settings.organize.backup_dir}
                          onChange={(e) => patchOrg('backup_dir', e.target.value)}
                          placeholder="如 /volume1/downloads/.organize_backup"
                        />
                      </div>
                      <div className="form-row">
                        <label>移动后校验方式</label>
                        <select
                          className="field"
                          value={settings.organize.verify_target_mode}
                          onChange={(e) => patchOrg('verify_target_mode', e.target.value as VerifyTargetMode)}
                        >
                          <option value="size">字节大小校验（CD2/网盘推荐，不回源）</option>
                          <option value="sha256">SHA-256 完整校验（本地硬盘推荐）</option>
                        </select>
                      </div>
                    </div>

                    <div className="form-row">
                      <label>挂载哨兵文件或目录（可选，防 CD2 掉挂载写穿本地盘）</label>
                      <input
                        className="field mono"
                        value={settings.organize.mount_sentinel}
                        onChange={(e) => patchOrg('mount_sentinel', e.target.value)}
                        placeholder="例如 .cd2_ready 或 mp3（位于 sync_root 下）"
                      />
                    </div>
                  </section>

                  <section className="card settings-card">
                    <div className="settings-card__head">
                      <h3 className="display settings-card__title">高置信自动整理与备份清理</h3>
                      <div className="settings-card__actions">
                        <label className="check-line" style={{ fontSize: 12 }}>
                          <input
                            type="checkbox"
                            className="rowcheck"
                            checked={settings.organize.auto_organize_enable}
                            onChange={(e) => patchOrg('auto_organize_enable', e.target.checked)}
                          />
                          启用调度
                        </label>
                        <button
                          type="button"
                          className="btn btn--sm"
                          disabled={runningAuto || !settings.organize.enable}
                          onClick={handleRunAutoOrganizeNow}
                        >
                          <Icon name="play" size={12} /> {runningAuto ? '执行中…' : '立即执行一次'}
                        </button>
                      </div>
                    </div>

                    <div className="form-two">
                      <div className="form-row">
                        <label>轮询间隔（分钟）</label>
                        <input
                          type="number"
                          min={5}
                          max={1440}
                          className="field mono"
                          value={settings.organize.auto_organize_interval_minutes}
                          onChange={(e) => patchOrg('auto_organize_interval_minutes', Math.max(5, Number(e.target.value) || 60))}
                        />
                      </div>
                      <div className="form-row">
                        <label>最低置信度阈值</label>
                        <select
                          className="field mono"
                          value={String(settings.organize.auto_organize_min_confidence)}
                          onChange={(e) => patchOrg('auto_organize_min_confidence', Number(e.target.value) || 0.95)}
                        >
                          <option value="1">1.00（仅精确命中或手动指定）</option>
                          <option value="0.95">0.95（推荐：已有作者/别名精确命中）</option>
                          <option value="0.9">0.90（含频道默认作者与明确标签）</option>
                          <option value="0.85">0.85（较积极，含音频文件名提取）</option>
                        </select>
                      </div>
                    </div>

                    <label className="check-line" style={{ marginBottom: 14 }}>
                      <input
                        type="checkbox"
                        className="rowcheck"
                        checked={settings.organize.auto_organize_existing_only}
                        onChange={(e) => patchOrg('auto_organize_existing_only', e.target.checked)}
                      />
                      保守模式：仅归档到已有作者目录或已保存规则（防止未标注 ASMR 视频误建新目录）
                    </label>

                    <div className="form-two" style={{ alignItems: 'center', paddingTop: 12, borderTop: '1px solid var(--line-soft)' }}>
                      <label className="check-line">
                        <input
                          type="checkbox"
                          className="rowcheck"
                          checked={settings.organize.auto_backup_cleanup_enable}
                          onChange={(e) => patchOrg('auto_backup_cleanup_enable', e.target.checked)}
                        />
                        自动清理过期整理备份
                      </label>
                      <div className="form-row">
                        <label>备份保留天数</label>
                        <input
                          type="number"
                          min={1}
                          max={365}
                          className="field mono"
                          value={settings.organize.auto_backup_retention_days}
                          onChange={(e) => patchOrg('auto_backup_retention_days', Math.max(1, Number(e.target.value) || 7))}
                        />
                      </div>
                    </div>

                    {settings.organize.scheduler_status && settings.organize.scheduler_status.last_run_at > 0 && (
                      <div className="mono muted" style={{ fontSize: 11, marginTop: 12 }}>
                        [LAST_RUN] {new Date(settings.organize.scheduler_status.last_run_at * 1000).toLocaleString()} ·{' '}
                        {settings.organize.scheduler_status.last_message}
                      </div>
                    )}
                  </section>
                </div>
              </div>
            )}

            {/* Tab 3: 联动服务 */}
            {tab === 'integrations' && (
              <div id="settings-panel-integrations" role="tabpanel" aria-labelledby="settings-tab-integrations" className="settings-grid">
                <div className="settings-col">
                  <section className="card settings-card">
                    <div className="settings-card__head">
                      <h3 className="display settings-card__title">Peach 媒体库联动</h3>
                      <label className="check-line" style={{ fontSize: 12 }}>
                        <input
                          type="checkbox"
                          className="rowcheck"
                          checked={Boolean(settings.peach?.enable)}
                          onChange={(e) => patchPeach('enable', e.target.checked)}
                        />
                        启用 Peach 后台维护
                      </label>
                    </div>
                    <div className="form-row">
                      <label>PeachVault 媒体库根目录（建议与下载目录同处 /data 下支持硬链接秒移）</label>
                      <input
                        className="field mono"
                        type={privacyMode && !revealSensitive ? 'password' : 'text'}
                        autoComplete="off"
                        value={settings.peach?.library_root || ''}
                        onChange={(e) => patchPeach('library_root', e.target.value)}
                        placeholder="/data/PeachVault"
                      />
                    </div>
                    <div className="form-two">
                      <div className="form-row">
                        <label>Peach config.toml 只读路径</label>
                        <input
                          className="field mono"
                          type={privacyMode && !revealSensitive ? 'password' : 'text'}
                          autoComplete="off"
                          value={settings.peach?.peach_config_path || ''}
                          onChange={(e) => patchPeach('peach_config_path', e.target.value)}
                          placeholder="/peach/config.toml"
                        />
                      </div>
                      <div className="form-row">
                        <label>Peach ledger.db 只读路径</label>
                        <input
                          className="field mono"
                          type={privacyMode && !revealSensitive ? 'password' : 'text'}
                          autoComplete="off"
                          value={settings.peach?.peach_db_path || ''}
                          onChange={(e) => patchPeach('peach_db_path', e.target.value)}
                          placeholder="/peach/database/ledger.db"
                        />
                      </div>
                    </div>
                    <div className="form-two">
                      <div className="form-row">
                        <label>Peach 访问地址（留空默认当前主机 8900 端口）</label>
                        <input
                          className="field mono"
                          type={privacyMode && !revealSensitive ? 'password' : 'text'}
                          autoComplete="off"
                          value={settings.peach?.peach_url || ''}
                          onChange={(e) => patchPeach('peach_url', e.target.value)}
                          placeholder="http://192.168.1.10:8900"
                        />
                      </div>
                      <div className="form-row">
                        <label>可选外部存量来源根目录</label>
                        <input
                          className="field mono"
                          type={privacyMode && !revealSensitive ? 'password' : 'text'}
                          autoComplete="off"
                          value={settings.peach?.external_sources_dir || ''}
                          onChange={(e) => patchPeach('external_sources_dir', e.target.value)}
                          placeholder="/data/other"
                        />
                      </div>
                    </div>
                    <div className="form-row">
                      <label>额外外部来源目录（每行一个，优先于上方单目录）</label>
                      {privacyMode && !revealSensitive ? (
                        <div className="field mono muted" style={{ height: 'auto', padding: '10px 12px', fontSize: 12 }}>
                          {MASK_TEXT}（隐私模式已隐藏目录列表）
                        </div>
                      ) : (
                        <textarea
                          className="field mono"
                          rows={2}
                          style={{ height: 'auto', padding: '8px 10px', fontSize: 12, resize: 'vertical' }}
                          value={peachExtSourcesText}
                          onChange={(e) => setPeachExtSourcesText(e.target.value)}
                          placeholder="/data/other/x"
                        />
                      )}
                    </div>
                    <div className="form-row">
                      <label>Peach 存储根映射（每行格式：Peach容器挂载前缀=本容器路径）</label>
                      {privacyMode && !revealSensitive ? (
                        <div className="field mono muted" style={{ height: 'auto', padding: '10px 12px', fontSize: 12 }}>
                          {MASK_TEXT}（隐私模式已隐藏路径映射）
                        </div>
                      ) : (
                        <textarea
                          className="field mono"
                          rows={3}
                          style={{ height: 'auto', padding: '8px 10px', fontSize: 12, resize: 'vertical' }}
                          value={peachMountsText}
                          onChange={(e) => setPeachMountsText(e.target.value)}
                          placeholder={'/media/PeachVault=/data/PeachVault\n/media/other=/data/other\n/media/link/teacher=/data/link/teacher'}
                        />
                      )}
                    </div>
                    <div className="form-two">
                      <div className="form-row">
                        <label>点踩自动检查间隔（秒，0 关闭）</label>
                        <input
                          type="number"
                          min={0}
                          className="field mono"
                          value={settings.peach?.auto_dislike_seconds ?? 60}
                          onChange={(e) => patchPeach('auto_dislike_seconds', Math.max(0, Number(e.target.value) || 0))}
                        />
                      </div>
                      <div className="form-row">
                        <label>馆藏核对间隔（小时，0 仅手动）</label>
                        <input
                          type="number"
                          min={0}
                          className="field mono"
                          value={settings.peach?.maintenance_hours ?? 24}
                          onChange={(e) => patchPeach('maintenance_hours', Math.max(0, Number(e.target.value) || 0))}
                        />
                      </div>
                    </div>
                    <div className="form-two">
                      <div className="form-row">
                        <label>外部目录定时整理间隔（分钟，0 关闭）</label>
                        <input
                          type="number"
                          min={0}
                          className="field mono"
                          value={settings.peach?.auto_organize_minutes ?? 0}
                          onChange={(e) => patchPeach('auto_organize_minutes', Math.max(0, Number(e.target.value) || 0))}
                        />
                      </div>
                      <div className="form-row">
                        <label>定时清洗 NFO 标签间隔（分钟，0 关闭）</label>
                        <input
                          type="number"
                          min={0}
                          className="field mono"
                          value={settings.peach?.auto_clean_tags_minutes ?? 0}
                          onChange={(e) => patchPeach('auto_clean_tags_minutes', Math.max(0, Number(e.target.value) || 0))}
                        />
                      </div>
                    </div>
                  </section>
                </div>

                <div className="settings-col">
                  <section className="card settings-card">
                    <div className="settings-card__head">
                      <h3 className="display settings-card__title">MeTube / YouTube 联动</h3>
                      <div className="settings-card__actions">
                        <label className="check-line" style={{ fontSize: 12 }}>
                          <input
                            type="checkbox"
                            className="rowcheck"
                            checked={settings.metube.enable}
                            onChange={(e) => patchMeTube('enable', e.target.checked)}
                          />
                          启用联动
                        </label>
                        <button
                          type="button"
                          className="btn btn--sm"
                          disabled={testingMeTube}
                          onClick={handleTestMeTube}
                        >
                          <Icon name="radio" size={13} /> {testingMeTube ? '测试中…' : '测试连接'}
                        </button>
                      </div>
                    </div>

                    {metubeTestResult && (
                      <div className={`settings-inline-alert ${metubeTestResult.ok ? 'is-ok' : 'is-err'}`}>
                        {metubeTestResult.message}
                      </div>
                    )}

                    <div className="form-row">
                      <label>MeTube 服务地址（填裸 IP:端口 会自动补 http://）</label>
                      <input
                        className="field mono"
                        type={privacyMode && !revealSensitive ? 'password' : 'text'}
                        autoComplete="off"
                        value={settings.metube.url}
                        onChange={(e) => {
                          patchMeTube('url', e.target.value)
                          setMetubeTestResult(null)
                        }}
                        placeholder="http://192.168.1.10:8081 或 http://metube:8081"
                      />
                    </div>

                    <div className="form-two">
                      <div className="form-row">
                        <label>默认下载格式</label>
                        <select
                          className="field"
                          value={settings.metube.default_format}
                          onChange={(e) => patchMeTube('default_format', e.target.value)}
                        >
                          <option value="any">原画视频 (any)</option>
                          <option value="mp4">视频 (MP4)</option>
                          <option value="mp3">仅音频 (MP3)</option>
                          <option value="m4a">仅音频 (M4A)</option>
                          <option value="flac">无损音频 (FLAC)</option>
                        </select>
                      </div>
                      <div className="form-row">
                        <label>默认画质</label>
                        <select
                          className="field"
                          value={settings.metube.default_quality}
                          onChange={(e) => patchMeTube('default_quality', e.target.value)}
                        >
                          <option value="best">最高画质 (best)</option>
                          <option value="2160">4K (2160p)</option>
                          <option value="1080">1080p</option>
                          <option value="720">720p</option>
                        </select>
                      </div>
                    </div>
                  </section>

                  <section className="card settings-card">
                    <div className="settings-card__head">
                      <h3 className="display settings-card__title">X 点赞自动下载</h3>
                      <label className="check-line" style={{ fontSize: 12 }}>
                        <input
                          type="checkbox"
                          className="rowcheck"
                          checked={Boolean(settings.x_likes?.enable)}
                          onChange={(e) => patchXLikes('enable', e.target.checked)}
                        />
                        启用内置下载器
                      </label>
                    </div>
                    <div className="form-row">
                      <label>下载落盘目录（建议设为 /data/downloads/x-likes 并加入整理「额外扫描目录」）</label>
                      <input
                        className="field mono"
                        type={privacyMode && !revealSensitive ? 'password' : 'text'}
                        autoComplete="off"
                        value={settings.x_likes?.download_dir || ''}
                        onChange={(e) => patchXLikes('download_dir', e.target.value)}
                        placeholder="/data/downloads/x-likes"
                      />
                    </div>
                    <div className="form-two">
                      <div className="form-row">
                        <label>去重与元数据目录</label>
                        <input
                          className="field mono"
                          type={privacyMode && !revealSensitive ? 'password' : 'text'}
                          autoComplete="off"
                          value={settings.x_likes?.data_dir || 'log/x_likes'}
                          onChange={(e) => patchXLikes('data_dir', e.target.value)}
                          placeholder="log/x_likes"
                        />
                      </div>
                      <div className="form-row">
                        <label>Cookie 文件路径（在「X 点赞同步」页管理）</label>
                        <input
                          className="field mono"
                          type={privacyMode && !revealSensitive ? 'password' : 'text'}
                          autoComplete="off"
                          value={settings.x_likes?.cookies_file || 'sessions/x_cookies.txt'}
                          onChange={(e) => patchXLikes('cookies_file', e.target.value)}
                          placeholder="sessions/x_cookies.txt"
                        />
                      </div>
                    </div>
                    <div className="settings-check-wrap" style={{ margin: '2px 0 14px', fontSize: 12 }}>
                      <label className="check-line">
                        <input
                          type="checkbox"
                          className="rowcheck"
                          checked={settings.x_likes?.video_only !== false}
                          onChange={(e) => patchXLikes('video_only', e.target.checked)}
                        />
                        仅下载视频（跳过图片）
                      </label>
                      <label className="check-line">
                        <input
                          type="checkbox"
                          className="rowcheck"
                          checked={Boolean(settings.x_likes?.auto_sync_enable)}
                          onChange={(e) => patchXLikes('auto_sync_enable', e.target.checked)}
                        />
                        开启定时增量同步
                      </label>
                      <label className="check-line">
                        <input
                          type="checkbox"
                          className="rowcheck"
                          checked={settings.x_likes?.archive_by_author !== false}
                          onChange={(e) => patchXLikes('archive_by_author', e.target.checked)}
                        />
                        默认按 @作者归档
                      </label>
                    </div>
                    <div className="form-two">
                      <div className="form-row">
                        <label>定时同步间隔（分钟）</label>
                        <input
                          type="number"
                          min={5}
                          max={1440}
                          className="field mono"
                          value={settings.x_likes?.auto_sync_interval_minutes ?? 120}
                          onChange={(e) => patchXLikes('auto_sync_interval_minutes', Math.max(5, Number(e.target.value) || 120))}
                        />
                      </div>
                      <div className="form-row">
                        <label>每次最多拉取点赞条数（0 = 全部）</label>
                        <input
                          type="number"
                          min={0}
                          max={10000}
                          className="field mono"
                          value={settings.x_likes?.auto_sync_max_posts ?? 80}
                          onChange={(e) => patchXLikes('auto_sync_max_posts', Math.max(0, Number(e.target.value) || 0))}
                        />
                      </div>
                    </div>
                  </section>
                </div>
              </div>
            )}

            {/* Tab 4: 通知与刷新 */}
            {tab === 'notify' && (
              <div id="settings-panel-notify" role="tabpanel" aria-labelledby="settings-tab-notify" className="settings-grid">
                <section className="card settings-card">
                  <div className="settings-card__head">
                    <h3 className="display settings-card__title">通知与告警</h3>
                    <div className="settings-card__actions">
                      <label className="check-line" style={{ fontSize: 12 }}>
                        <input
                          type="checkbox"
                          className="rowcheck"
                          checked={settings.notify.enable}
                          onChange={(e) => patchNotify('enable', e.target.checked)}
                        />
                        启用推送
                      </label>
                      <button
                        type="button"
                        className="btn btn--sm"
                        disabled={testingNotify}
                        onClick={handleTestNotify}
                      >
                        <Icon name="send" size={13} /> {testingNotify ? '发送中…' : '发送测试'}
                      </button>
                    </div>
                  </div>

                  <div className="form-row">
                    <label>Bark 推送地址（如 https://api.day.app/你的Key）</label>
                    <input
                      className="field mono"
                      value={settings.notify.bark_url}
                      onChange={(e) => patchNotify('bark_url', e.target.value)}
                      placeholder="https://api.day.app/xxxxxxxx"
                    />
                  </div>
                  <div className="form-row">
                    <label>飞书机器人 Webhook</label>
                    <input
                      className="field mono"
                      value={settings.notify.feishu_webhook}
                      onChange={(e) => patchNotify('feishu_webhook', e.target.value)}
                      placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."
                    />
                  </div>
                  <div className="form-row">
                    <label>通用 JSON Webhook</label>
                    <input
                      className="field mono"
                      value={settings.notify.webhook_url}
                      onChange={(e) => patchNotify('webhook_url', e.target.value)}
                      placeholder="https://your-server/webhook"
                    />
                  </div>
                  <div className="form-two">
                    <div className="form-row">
                      <label>TG_BOT_TOKEN {settings.notify.has_telegram_bot_token ? '（已配置，留空不修改）' : '（可选）'}</label>
                      <input
                        type="password"
                        className="field mono"
                        value={tgBotTokenInput}
                        onChange={(e) => setTgBotTokenInput(e.target.value)}
                        placeholder={settings.notify.has_telegram_bot_token ? '••••••••（留空保持不变）' : '123456:ABC...'}
                      />
                    </div>
                    <div className="form-row">
                      <label>接收推送的 Chat ID</label>
                      <input
                        className="field mono"
                        value={settings.notify.telegram_chat_id}
                        onChange={(e) => patchNotify('telegram_chat_id', e.target.value)}
                        placeholder="如 123456789"
                      />
                    </div>
                  </div>
                  <div className="settings-check-wrap" style={{ paddingTop: 10, borderTop: '1px solid var(--line-soft)' }}>
                    <label className="check-line" style={{ fontSize: 12 }}>
                      <input type="checkbox" className="rowcheck" checked={settings.notify.on_mount_blocked} onChange={(e) => patchNotify('on_mount_blocked', e.target.checked)} />
                      CD2 掉挂载阻断告警
                    </label>
                    <label className="check-line" style={{ fontSize: 12 }}>
                      <input type="checkbox" className="rowcheck" checked={settings.notify.on_organize_complete} onChange={(e) => patchNotify('on_organize_complete', e.target.checked)} />
                      整理完成通知
                    </label>
                    <label className="check-line" style={{ fontSize: 12 }}>
                      <input type="checkbox" className="rowcheck" checked={settings.notify.on_download_complete} onChange={(e) => patchNotify('on_download_complete', e.target.checked)} />
                      下载任务通知
                    </label>
                    <label className="check-line" style={{ fontSize: 12 }}>
                      <input type="checkbox" className="rowcheck" checked={settings.notify.on_download_failed} onChange={(e) => patchNotify('on_download_failed', e.target.checked)} />
                      下载失败告警
                    </label>
                    <label className="check-line" style={{ fontSize: 12 }}>
                      <input type="checkbox" className="rowcheck" checked={settings.notify.on_disk_low} onChange={(e) => patchNotify('on_disk_low', e.target.checked)} />
                      磁盘空间不足告警
                    </label>
                  </div>
                </section>

                <section className="card settings-card">
                  <div className="settings-card__head">
                    <h3 className="display settings-card__title">媒体库刷新</h3>
                    <div className="settings-card__actions">
                      <label className="check-line" style={{ fontSize: 12 }}>
                        <input
                          type="checkbox"
                          className="rowcheck"
                          checked={settings.media_server.enable}
                          onChange={(e) => patchMediaServer('enable', e.target.checked)}
                        />
                        启用刷新
                      </label>
                      <button
                        type="button"
                        className="btn btn--sm"
                        disabled={testingMedia}
                        onClick={handleTestMediaServer}
                      >
                        <Icon name="server" size={13} /> {testingMedia ? '扫描中…' : '测试并刷新'}
                      </button>
                    </div>
                  </div>

                  <label className="check-line" style={{ marginBottom: 14, fontSize: 12 }}>
                    <input
                      type="checkbox"
                      className="rowcheck"
                      checked={settings.media_server.refresh_after_organize}
                      onChange={(e) => patchMediaServer('refresh_after_organize', e.target.checked)}
                    />
                    媒体整理完成后自动通知 Emby / Jellyfin / Navidrome 扫描入库
                  </label>

                  <div className="form-two">
                    <div className="form-row">
                      <label>Emby 服务地址</label>
                      <input
                        className="field mono"
                        type={privacyMode && !revealSensitive ? 'password' : 'text'}
                        autoComplete="off"
                        value={settings.media_server.emby_url}
                        onChange={(e) => patchMediaServer('emby_url', e.target.value)}
                        placeholder="http://192.168.1.10:8096"
                      />
                    </div>
                    <div className="form-row">
                      <label>EMBY_API_KEY {settings.media_server.has_emby_api_key ? '（已配置）' : ''}</label>
                      <input
                        type="password"
                        className="field mono"
                        value={embyKeyInput}
                        onChange={(e) => setEmbyKeyInput(e.target.value)}
                        placeholder={settings.media_server.has_emby_api_key ? '••••••••（留空保持不变）' : 'Emby API Key'}
                      />
                    </div>
                  </div>

                  <div className="form-two">
                    <div className="form-row">
                      <label>Jellyfin 服务地址</label>
                      <input
                        className="field mono"
                        type={privacyMode && !revealSensitive ? 'password' : 'text'}
                        autoComplete="off"
                        value={settings.media_server.jellyfin_url}
                        onChange={(e) => patchMediaServer('jellyfin_url', e.target.value)}
                        placeholder="http://192.168.1.10:8096"
                      />
                    </div>
                    <div className="form-row">
                      <label>JELLYFIN_API_KEY {settings.media_server.has_jellyfin_api_key ? '（已配置）' : ''}</label>
                      <input
                        type="password"
                        className="field mono"
                        value={jellyfinKeyInput}
                        onChange={(e) => setJellyfinKeyInput(e.target.value)}
                        placeholder={settings.media_server.has_jellyfin_api_key ? '••••••••（留空保持不变）' : 'Jellyfin API Key'}
                      />
                    </div>
                  </div>

                  <div className="form-row">
                    <label>Navidrome / Subsonic 地址</label>
                    <input
                      className="field mono"
                      type={privacyMode && !revealSensitive ? 'password' : 'text'}
                      autoComplete="off"
                      value={settings.media_server.navidrome_url}
                      onChange={(e) => patchMediaServer('navidrome_url', e.target.value)}
                      placeholder="http://192.168.1.10:4533"
                    />
                  </div>
                  <div className="form-two">
                    <div className="form-row">
                      <label>用户名</label>
                      <input
                        className="field mono"
                        type={privacyMode && !revealSensitive ? 'password' : 'text'}
                        autoComplete="off"
                        value={settings.media_server.navidrome_username}
                        onChange={(e) => patchMediaServer('navidrome_username', e.target.value)}
                        placeholder="admin"
                      />
                    </div>
                    <div className="form-row">
                      <label>NAVIDROME_PASS {settings.media_server.has_navidrome_password ? '（已配置）' : ''}</label>
                      <input
                        type="password"
                        className="field mono"
                        value={navidromePassInput}
                        onChange={(e) => setNavidromePassInput(e.target.value)}
                        placeholder={settings.media_server.has_navidrome_password ? '••••••••（留空保持不变）' : '密码（Subsonic MD5+Salt 鉴权）'}
                      />
                    </div>
                  </div>
                </section>
              </div>
            )}
          </>
        )}
      </form>
    </>
  )
}
