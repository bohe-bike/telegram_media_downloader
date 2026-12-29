import { useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { Icon } from './Icon'
import type { Theme } from '../lib/useTheme'
import { usePrivacy } from '../lib/usePrivacy'

interface ShellProps {
  theme: Theme
  setTheme: (t: Theme) => void
  counts: { active: number; results: number; organize: number; channels: number }
  systemStatus: {
    paused: boolean
    downloading: number
    queued: number
    completed: number
    tgAuthRequired?: boolean
  }
  onLogout?: () => void
  confirmLeaveSettings?: () => boolean
  children: ReactNode
}

interface NavEntry {
  to: string
  label: string
  icon: Parameters<typeof Icon>[0]['name']
  badge?: number
  match: (pathname: string, tab: string | null) => boolean
}

function pageTitleForLocation(pathname: string, tab: string | null): string {
  if (pathname === '/') return '下载任务'
  if (pathname === '/results') return '任务结果'
  if (pathname === '/channels') return '频道订阅'
  if (pathname === '/x-likes') return 'X 点赞同步'
  if (pathname === '/organize') return '下载后入库'
  if (pathname === '/logs') return '运行日志'
  if (pathname === '/settings') return '系统设置'
  if (pathname === '/peach') {
    if (tab === 'inbox') return '待整理'
    if (tab === 'library') return '库内整理'
    if (tab === 'organize') return '归档复核'
    if (tab === 'cleanup') return '媒体清理'
    if (tab === 'tags') return '标签清洗'
    if (tab === 'maintenance') return '馆藏核对'
    if (tab === 'undo') return '操作记录'
    return '媒体库概览'
  }
  return '媒体助手'
}

export function AppShell({ theme, setTheme, counts, systemStatus, onLogout, confirmLeaveSettings, children }: ShellProps) {
  const { privacyMode, togglePrivacy } = usePrivacy()
  const location = useLocation()
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false)
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({
    maintenance: false,
    system: true,
  })

  const currentTab = useMemo(() => new URLSearchParams(location.search).get('tab'), [location.search])
  const currentPageTitle = useMemo(
    () => pageTitleForLocation(location.pathname, currentTab),
    [currentTab, location.pathname],
  )

  const groups: Array<{ key: string; label: string; collapsible?: boolean; items: NavEntry[] }> = useMemo(() => [
    {
      key: 'download',
      label: '下载',
      items: [
        { to: '/', label: '下载任务', icon: 'download', badge: counts.active, match: (p) => p === '/' },
        { to: '/results', label: '任务结果', icon: 'check-circle', badge: counts.results, match: (p) => p === '/results' },
        { to: '/channels', label: '频道订阅', icon: 'radio', badge: counts.channels, match: (p) => p === '/channels' },
        { to: '/x-likes', label: 'X 点赞同步', icon: 'heart', match: (p) => p === '/x-likes' },
      ],
    },
    {
      key: 'organize',
      label: '整理',
      items: [
        { to: '/organize', label: '下载后入库', icon: 'folder-plus', badge: counts.organize, match: (p) => p === '/organize' },
        { to: '/peach?tab=inbox', label: '待整理', icon: 'inbox', match: (p, t) => p === '/peach' && t === 'inbox' },
        { to: '/peach?tab=library', label: '库内整理', icon: 'grid', match: (p, t) => p === '/peach' && t === 'library' },
        { to: '/peach?tab=organize', label: '归档复核', icon: 'folder', match: (p, t) => p === '/peach' && t === 'organize' },
      ],
    },
    {
      key: 'maintenance',
      label: '维护',
      collapsible: true,
      items: [
        { to: '/peach', label: '媒体库概览', icon: 'disk', match: (p, t) => p === '/peach' && (!t || t === 'workbench') },
        { to: '/peach?tab=cleanup', label: '媒体清理', icon: 'trash', match: (p, t) => p === '/peach' && t === 'cleanup' },
        { to: '/peach?tab=tags', label: '标签清洗', icon: 'tag', match: (p, t) => p === '/peach' && t === 'tags' },
        { to: '/peach?tab=maintenance', label: '馆藏核对', icon: 'shield', match: (p, t) => p === '/peach' && t === 'maintenance' },
        { to: '/peach?tab=undo', label: '操作记录', icon: 'history', match: (p, t) => p === '/peach' && t === 'undo' },
      ],
    },
    {
      key: 'system',
      label: '系统',
      collapsible: true,
      items: [
        { to: '/settings', label: '系统设置', icon: 'settings', match: (p) => p === '/settings' },
        { to: '/logs', label: '运行日志', icon: 'terminal', match: (p) => p === '/logs' },
      ],
    },
  ], [counts.active, counts.channels, counts.organize, counts.results])

  // 当前路由所在的可折叠分组自动展开；切换页面时收起移动端菜单
  useEffect(() => {
    setMobileMenuOpen(false)
    for (const grp of groups) {
      if (grp.collapsible && grp.items.some((it) => it.match(location.pathname, currentTab))) {
        setCollapsedGroups((prev) => (prev[grp.key] ? { ...prev, [grp.key]: false } : prev))
      }
    }
  }, [currentTab, groups, location.pathname])

  useEffect(() => {
    if (!mobileMenuOpen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMobileMenuOpen(false)
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [mobileMenuOpen])

  const statusLabel = systemStatus.tgAuthRequired
    ? '需重新登录'
    : systemStatus.paused
      ? '已暂停'
      : systemStatus.downloading > 0
        ? '下载中'
        : '待机中'
  const statusColor = systemStatus.tgAuthRequired
    ? 'var(--danger)'
    : systemStatus.paused
      ? 'var(--warning)'
      : systemStatus.downloading > 0
        ? 'var(--success)'
        : 'var(--primary-on)'

  const toggleGroup = (key: string) => {
    setCollapsedGroups((prev) => ({ ...prev, [key]: !prev[key] }))
  }

  return (
    <div className="app">
      {mobileMenuOpen && (
        <div
          className="drawer-backdrop"
          onClick={() => setMobileMenuOpen(false)}
          aria-hidden="true"
        />
      )}

      <aside className={mobileMenuOpen ? 'side is-open' : 'side'} aria-label="主导航">
        <div className="brand" style={{ justifyContent: 'space-between' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span className="brand__mark"><Icon name="send" size={18} /></span>
            <span className="brand__txt">
              <b>媒体助手</b>
              <span>下载与整理</span>
            </span>
          </div>
          {mobileMenuOpen && (
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              style={{ padding: 0, width: 34, height: 34, justifyContent: 'center' }}
              onClick={() => setMobileMenuOpen(false)}
              aria-label="收起导航"
            >
              <Icon name="x" size={16} />
            </button>
          )}
        </div>

        <nav className="nav">
          {groups.map((grp) => {
            const isCollapsed = Boolean(grp.collapsible && collapsedGroups[grp.key])
            return (
              <div key={grp.key} className="nav-group">
                {grp.collapsible ? (
                  <button
                    type="button"
                    className="nav-group__toggle"
                    onClick={() => toggleGroup(grp.key)}
                    aria-expanded={!isCollapsed}
                  >
                    <span>{grp.label}</span>
                    <Icon
                      name="chevron-down"
                      size={13}
                      style={{ transform: isCollapsed ? 'rotate(-90deg)' : undefined, transition: 'transform 150ms' }}
                    />
                  </button>
                ) : (
                  <span className="nav__label">{grp.label}</span>
                )}
                {!isCollapsed && grp.items.map((item) => {
                  const active = item.match(location.pathname, currentTab)
                  return (
                    <Link
                      key={item.to}
                      to={item.to}
                      className={active ? 'is-active' : ''}
                      aria-current={active ? 'page' : undefined}
                      onClick={(e) => {
                        if (
                          location.pathname === '/settings'
                          && !item.to.startsWith('/settings')
                          && confirmLeaveSettings
                          && !confirmLeaveSettings()
                        ) {
                          e.preventDefault()
                          return
                        }
                        setMobileMenuOpen(false)
                      }}
                    >
                      <Icon name={item.icon} size={16} />
                      <span>{item.label}</span>
                      {item.badge !== undefined && item.badge > 0 && (
                        <span className="count">{item.badge}</span>
                      )}
                    </Link>
                  )
                })}
              </div>
            )
          })}
        </nav>

        <div className="side__foot">
          <div className="sysstat">
            <div className="sysstat__row">
              <span>Telegram</span>
              <b style={{ color: statusColor }}>{statusLabel}</b>
            </div>
            <div className="sysstat__row">
              <span>下载 / 排队</span>
              <b>{systemStatus.downloading} / {systemStatus.queued}</b>
            </div>
            <div className="sysstat__row">
              <span>本次完成</span>
              <b>{systemStatus.completed}</b>
            </div>
          </div>
          <div className="theme-toggle" role="group" aria-label="主题">
            <button type="button" className={theme === 'light' ? 'is-on' : ''} onClick={() => setTheme('light')} aria-pressed={theme === 'light'}>
              <Icon name="sun" size={13} /> 浅色
            </button>
            <button type="button" className={theme === 'dark' ? 'is-on' : ''} onClick={() => setTheme('dark')} aria-pressed={theme === 'dark'}>
              <Icon name="moon" size={13} /> 深色
            </button>
          </div>
          {onLogout && (
            <button type="button" className="btn btn--ghost btn--sm" style={{ justifyContent: 'center' }} onClick={onLogout}>
              <Icon name="log-out" size={14} /> 退出登录
            </button>
          )}
        </div>
      </aside>

      <div className="app__content">
        <header className="shell-topbar">
          <div className="shell-topbar__left">
            <button
              type="button"
              className="btn btn--ghost shell-topbar__menu"
              onClick={() => setMobileMenuOpen(true)}
              aria-label="打开导航菜单"
              aria-expanded={mobileMenuOpen}
            >
              <Icon name="menu" size={18} />
            </button>
            <span className="shell-topbar__crumb">
              媒体助手 / <b>{currentPageTitle}</b>
            </span>
          </div>
          <div className="shell-topbar__actions">
            <button
              type="button"
              className={privacyMode ? 'btn btn--primary btn--sm' : 'btn btn--ghost btn--sm'}
              aria-pressed={privacyMode}
              onClick={togglePrivacy}
              title={privacyMode ? '关闭全局隐私遮罩' : '开启全局隐私遮罩'}
            >
              <Icon name={privacyMode ? 'eye-off' : 'eye'} size={15} />
              <span>{privacyMode ? '隐私已开' : '隐私模式'}</span>
            </button>
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              style={{ width: 34, padding: 0, justifyContent: 'center' }}
              onClick={() => setTheme(theme === 'light' ? 'dark' : 'light')}
              aria-label={theme === 'light' ? '切换深色主题' : '切换浅色主题'}
              title={theme === 'light' ? '切换深色主题' : '切换浅色主题'}
            >
              <Icon name={theme === 'light' ? 'moon' : 'sun'} size={15} />
            </button>
          </div>
        </header>

        <main className="main">
          {systemStatus.tgAuthRequired && (
            <div
              className="card"
              style={{
                padding: '10px 16px',
                marginBottom: 16,
                borderColor: 'var(--warning-border)',
                background: 'var(--warning-soft)',
                color: 'var(--warning)',
                fontSize: 13,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 12,
                flexWrap: 'wrap',
              }}
            >
              <span>Telegram 登录会话已失效，当前仍可正常整理文件与使用 MeTube。</span>
              <Link
                to="/settings"
                className="btn btn--sm"
                style={{ borderColor: 'var(--warning-border)', color: 'var(--warning)', background: 'var(--surface)' }}
              >
                前往重新登录 →
              </Link>
            </div>
          )}
          {children}
        </main>
      </div>
    </div>
  )
}
