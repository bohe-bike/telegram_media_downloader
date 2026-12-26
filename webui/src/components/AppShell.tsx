import type { ReactNode } from 'react'
import { Link, NavLink } from 'react-router-dom'
import { Icon } from './Icon'
import type { Theme } from '../lib/useTheme'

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
  children: ReactNode
}

export function AppShell({ theme, setTheme, counts, systemStatus, onLogout, children }: ShellProps) {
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

  return (
    <div className="app">
      <aside className="side">
        <div className="brand">
          <span className="brand__mark"><Icon name="send" size={18} /></span>
          <span className="brand__txt">
            <b>TG 媒体助手</b>
            <span>下载与自动整理</span>
          </span>
        </div>

        <nav className="nav">
          <span className="nav__label">工作台</span>
          <NavLink to="/" end className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <Icon name="activity" /> 进行中 <span className="count">{counts.active}</span>
          </NavLink>
          <NavLink to="/results" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <Icon name="check-circle" /> 任务结果 <span className="count">{counts.results}</span>
          </NavLink>
          <NavLink to="/organize" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <Icon name="folder-plus" /> 整理计划 <span className="count">{counts.organize}</span>
          </NavLink>
          <NavLink to="/peach" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <Icon name="disk" /> Peach 媒体库
          </NavLink>
          <NavLink to="/x-likes" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <Icon name="heart" /> X 点赞同步
          </NavLink>
          <NavLink to="/channels" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <Icon name="radio" /> 频道订阅 <span className="count">{counts.channels}</span>
          </NavLink>
          <span className="nav__label" style={{ marginTop: 14 }}>系统</span>
          <NavLink to="/logs" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <Icon name="terminal" /> 实时日志
          </NavLink>
          <NavLink to="/settings" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <Icon name="settings" /> 系统设置
          </NavLink>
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
            <span>
              Telegram 登录会话已失效，当前仍可正常整理文件与使用 MeTube。
            </span>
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
  )
}
