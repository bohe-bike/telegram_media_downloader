import { useCallback, useEffect, useRef, useState } from 'react'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import { AppShell } from './components/AppShell'
import { DashboardPage } from './pages/DashboardPage'
import { ResultsPage } from './pages/ResultsPage'
import { OrganizePage } from './pages/OrganizePage'
import { PeachPage } from './pages/PeachPage'
import { XLikesPage } from './pages/XLikesPage'
import { ChannelsPage } from './pages/ChannelsPage'
import { LogsPage } from './pages/LogsPage'
import { SettingsPage } from './pages/SettingsPage'
import type { SettingsDraftSnapshot } from './pages/SettingsPage'
import { LoginPage } from './pages/LoginPage'
import { api, AuthRequiredError, probeAuth } from './api/client'
import type { DiskStatus, DownloadSummary, TgAuthSummary } from './api/types'
import { useTheme } from './lib/useTheme'
import { PrivacyProvider } from './lib/usePrivacy'

type AuthState = 'checking' | 'authenticated' | 'login_required' | 'open'

const EMPTY_SUMMARY: DownloadSummary = { total: 0, queued: 0, retrying: 0, downloading: 0, success: 0, failed: 0, skipped: 0 }

function AppInner() {
  const { theme, setTheme } = useTheme()
  const [auth, setAuth] = useState<AuthState>('checking')
  const [summary, setSummary] = useState<DownloadSummary>(EMPTY_SUMMARY)
  const [speed, setSpeed] = useState('0.00 B/s')
  const [uploadSpeed, setUploadSpeed] = useState('0.00 B/s')
  const [downloadState, setDownloadState] = useState<'pause' | 'continue'>('pause')
  const [diskStatus, setDiskStatus] = useState<DiskStatus | undefined>(undefined)
  const [tgAuth, setTgAuth] = useState<TgAuthSummary | undefined>(undefined)
  const [organizeCount, setOrganizeCount] = useState(0)
  const [resultsCount, setResultsCount] = useState(0)
  const [channelsCount, setChannelsCount] = useState(0)
  const settingsDraftRef = useRef<SettingsDraftSnapshot | null>(null)

  // 浏览器后退会卸载设置页，草稿仍在当前会话内，刷新或关闭时也要提示。
  useEffect(() => {
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      if (!settingsDraftRef.current) return
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => window.removeEventListener('beforeunload', onBeforeUnload)
  }, [])

  const confirmLeaveSettings = useCallback(() => {
    if (!settingsDraftRef.current) return true
    const ok = window.confirm('系统设置还有未保存修改，确定离开并放弃当前修改吗？')
    if (ok) settingsDraftRef.current = null
    return ok
  }, [])

  const onAuthRequired = useCallback(() => {
    settingsDraftRef.current = null
    setAuth('login_required')
  }, [])

  // 初始认证探测
  useEffect(() => {
    probeAuth().then(setAuth)
  }, [])

  // 全局速度 / 暂停状态轮询（标签页隐藏时自动降频暂停）
  useEffect(() => {
    if (auth !== 'authenticated' && auth !== 'open') return
    let alive = true
    const tick = async () => {
      if (document.hidden) return
      try {
        const st = await api.getStatus()
        if (!alive) return
        setSpeed(st.download_speed)
        setUploadSpeed(st.upload_speed)
        if (st.disk) setDiskStatus(st.disk)
        if (st.tg_auth) setTgAuth(st.tg_auth)
        if (st.download_state === 'pause' || st.download_state === 'continue') {
          setDownloadState(st.download_state)
        }
      } catch (e) {
        if (alive && e instanceof AuthRequiredError) onAuthRequired()
      }
    }
    const onVisible = () => {
      if (!document.hidden) tick()
    }
    tick()
    const id = window.setInterval(tick, 1000)
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      alive = false
      window.clearInterval(id)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [auth, onAuthRequired])

  // 侧栏角标计数——调用轻量 /get_nav_counts，避免高频拉取整张列表/计划 JSON
  useEffect(() => {
    if (auth !== 'authenticated' && auth !== 'open') return
    let alive = true
    const tick = async () => {
      if (document.hidden) return
      try {
        const nav = await api.getNavCounts()
        if (!alive) return
        setResultsCount(nav.results)
        setOrganizeCount(nav.organize)
        setChannelsCount(nav.channels)
      } catch (e) {
        if (alive && e instanceof AuthRequiredError) onAuthRequired()
      }
    }
    const onVisible = () => {
      if (!document.hidden) tick()
    }
    tick()
    const id = window.setInterval(tick, 5000)
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      alive = false
      window.clearInterval(id)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [auth, onAuthRequired])

  const onSummary = useCallback((s: DownloadSummary) => {
    setSummary(s)
  }, [])

  const handleLogout = useCallback(async () => {
    if (!confirmLeaveSettings()) return
    try {
      await api.logout()
    } finally {
      onAuthRequired()
    }
  }, [confirmLeaveSettings, onAuthRequired])

  if (auth === 'checking') {
    return (
      <div
        className="mono"
        style={{
          display: 'grid',
          placeItems: 'center',
          minHeight: '100vh',
          color: 'var(--accent)',
          letterSpacing: '0.14em',
          fontSize: 12,
        }}
      >
        正在连接服务…
      </div>
    )
  }

  if (auth === 'login_required') {
    return (
      <LoginPage
        theme={theme}
        setTheme={setTheme}
        onSuccess={() => { setAuth('checking'); probeAuth().then(setAuth) }}
      />
    )
  }

  const counts = {
    active: summary.downloading + summary.queued + summary.retrying,
    results: resultsCount,
    organize: organizeCount,
    channels: channelsCount,
  }
  const systemStatus = {
    paused: downloadState === 'continue',
    downloading: summary.downloading,
    queued: summary.queued,
    completed: summary.success + summary.failed + summary.skipped,
    tgAuthRequired: Boolean(tgAuth?.auth_required),
  }

  return (
    <AppShell
      theme={theme}
      setTheme={setTheme}
      counts={counts}
      systemStatus={systemStatus}
      onLogout={auth === 'authenticated' ? handleLogout : undefined}
      confirmLeaveSettings={confirmLeaveSettings}
    >
      <Routes>
        <Route path="/" element={
          <DashboardPage
            speed={speed}
            uploadSpeed={uploadSpeed}
            diskStatus={diskStatus}
            onSummary={onSummary}
            onStateChange={setDownloadState}
            downloadState={downloadState}
            onAuthRequired={onAuthRequired}
          />
        } />
        <Route path="/results" element={<ResultsPage onAuthRequired={onAuthRequired} />} />
        <Route path="/organize" element={<OrganizePage onAuthRequired={onAuthRequired} onCount={setOrganizeCount} />} />
        <Route path="/peach" element={<PeachPage onAuthRequired={onAuthRequired} />} />
        <Route path="/x-likes" element={<XLikesPage onAuthRequired={onAuthRequired} />} />
        <Route path="/channels" element={<ChannelsPage onAuthRequired={onAuthRequired} onCount={setChannelsCount} />} />
        <Route path="/logs" element={<LogsPage onAuthRequired={onAuthRequired} />} />
        <Route
          path="/settings"
          element={
            <SettingsPage
              onAuthRequired={onAuthRequired}
              draftRef={settingsDraftRef}
            />
          }
        />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </AppShell>
  )
}

export default function App() {
  return (
    <PrivacyProvider>
      <BrowserRouter basename="/app">
        <AppInner />
      </BrowserRouter>
    </PrivacyProvider>
  )
}
