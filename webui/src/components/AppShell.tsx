import type { ReactNode } from 'react'
import { NavLink } from 'react-router-dom'
import { Icon } from './Icon'
import type { Theme } from '../lib/useTheme'

interface ShellProps {
  theme: Theme
  setTheme: (t: Theme) => void
  counts: { active: number; results: number; organize: number }
  systemStatus: { paused: boolean; downloading: number; queued: number; completed: number }
  onLogout?: () => void
  children: ReactNode
}

export function AppShell({ theme, setTheme, counts, systemStatus, onLogout, children }: ShellProps) {
  const statusLabel = systemStatus.paused
    ? '已暂停'
    : systemStatus.downloading > 0
      ? '正在下载'
      : '运行中'
  const statusColor = systemStatus.paused
    ? 'var(--warning)'
    : systemStatus.downloading > 0
      ? 'var(--success)'
      : 'var(--info)'

  return (
    <div className="app">
      <aside className="side">
        <div className="brand">
          <span className="brand__mark"><Icon name="send" size={20} /></span>
          <span className="brand__txt">
            <b>Media Fetch</b>
            <span>TELEGRAM DOWNLOADER</span>
          </span>
        </div>

        <nav className="nav">
          <span className="nav__label">监控</span>
          <NavLink to="/" end className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <Icon name="activity" /> 进行中 <span className="count">{counts.active}</span>
          </NavLink>
          <NavLink to="/results" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <Icon name="check-circle" /> 任务结果 <span className="count">{counts.results}</span>
          </NavLink>
          <NavLink to="/organize" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <Icon name="folder-plus" /> 整理计划 <span className="count">{counts.organize}</span>
          </NavLink>
          <span className="nav__label" style={{ marginTop: 14 }}>系统</span>
          <NavLink to="/settings" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <Icon name="settings" /> 设置
          </NavLink>
        </nav>

        <div className="side__foot">
          <div className="sysstat">
            <div className="sysstat__row">
              <span>运行状态</span>
              <b style={{ color: statusColor }}>
                ● {statusLabel}
              </b>
            </div>
            <div className="sysstat__row"><span>活跃 / 排队</span><b>{systemStatus.downloading} / {systemStatus.queued}</b></div>
            <div className="sysstat__row"><span>本次完成</span><b>{systemStatus.completed}</b></div>
          </div>
          <div className="theme-toggle" role="group" aria-label="主题">
            <button className={theme === 'dark' ? 'is-on' : ''} onClick={() => setTheme('dark')} aria-pressed={theme === 'dark'}>
              <Icon name="moon" size={14} /> 深色
            </button>
            <button className={theme === 'light' ? 'is-on' : ''} onClick={() => setTheme('light')} aria-pressed={theme === 'light'}>
              <Icon name="sun" size={14} /> 浅色
            </button>
          </div>
          {onLogout && (
            <button className="btn btn--ghost btn--sm" style={{ justifyContent: 'center' }} onClick={onLogout}>
              <Icon name="log-out" size={14} /> 退出登录
            </button>
          )}
        </div>
      </aside>

      <main className="main">{children}</main>
    </div>
  )
}
