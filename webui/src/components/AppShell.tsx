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
    ? 'AUTH_REQ // 需重登'
    : systemStatus.paused
      ? 'PAUSED // 已暂停'
      : systemStatus.downloading > 0
        ? 'ACTIVE // 下载中'
        : 'ONLINE // 待机'
  const statusColor = systemStatus.tgAuthRequired
    ? 'var(--danger)'
    : systemStatus.paused
      ? 'var(--warning)'
      : systemStatus.downloading > 0
        ? 'var(--success)'
        : 'var(--accent)'

  return (
    <div className="app">
      <aside className="side">
        <div className="brand">
          <span className="brand__mark"><Icon name="send" size={19} /></span>
          <span className="brand__txt">
            <b className="glitch-hover">MEDIA.FETCH</b>
            <span>NETDECK // TG-DL</span>
          </span>
        </div>

        <nav className="nav">
          <span className="nav__label">OPS // 监控</span>
          <NavLink to="/" end className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <span className="nav__idx">01</span>
            <Icon name="activity" /> 进行中 <span className="count">[{counts.active}]</span>
          </NavLink>
          <NavLink to="/results" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <span className="nav__idx">02</span>
            <Icon name="check-circle" /> 任务结果 <span className="count">[{counts.results}]</span>
          </NavLink>
          <NavLink to="/organize" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <span className="nav__idx">03</span>
            <Icon name="folder-plus" /> 整理计划 <span className="count">[{counts.organize}]</span>
          </NavLink>
          <NavLink to="/channels" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <span className="nav__idx">04</span>
            <Icon name="radio" /> 频道订阅 <span className="count">[{counts.channels}]</span>
          </NavLink>
          <span className="nav__label" style={{ marginTop: 14 }}>SYS // 系统</span>
          <NavLink to="/logs" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <span className="nav__idx">05</span>
            <Icon name="terminal" /> 实时日志
          </NavLink>
          <NavLink to="/settings" className={({ isActive }) => (isActive ? 'is-active' : '')}>
            <span className="nav__idx">06</span>
            <Icon name="settings" /> 系统设置
          </NavLink>
        </nav>

        <div className="side__foot">
          <div className="sysstat">
            <div className="sysstat__row">
              <span>LINK</span>
              <b style={{ color: statusColor }}>
                ■ {statusLabel}
              </b>
            </div>
            <div className="sysstat__row"><span>活跃 / 排队</span><b>{systemStatus.downloading} / {systemStatus.queued}</b></div>
            <div className="sysstat__row"><span>本次完成</span><b>{systemStatus.completed}</b></div>
          </div>
          <div className="theme-toggle" role="group" aria-label="主题">
            <button className={theme === 'dark' ? 'is-on' : ''} onClick={() => setTheme('dark')} aria-pressed={theme === 'dark'}>
              <Icon name="moon" size={13} /> NIGHT
            </button>
            <button className={theme === 'light' ? 'is-on' : ''} onClick={() => setTheme('light')} aria-pressed={theme === 'light'}>
              <Icon name="sun" size={13} /> LAB
            </button>
          </div>
          {onLogout && (
            <button className="btn btn--ghost btn--sm" style={{ justifyContent: 'center' }} onClick={onLogout}>
              <Icon name="log-out" size={14} /> 断开会话
            </button>
          )}
        </div>
      </aside>

      <main className="main">
        {systemStatus.tgAuthRequired && (
          <div
            className="card mono"
            style={{
              padding: '10px 14px',
              marginBottom: 14,
              borderColor: 'var(--warning)',
              background: 'rgba(255, 196, 0, 0.08)',
              color: 'var(--warning)',
              fontSize: 12,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 12,
              flexWrap: 'wrap',
            }}
          >
            <span>
              [TG.AUTH] Telegram 登录会话已失效，当前为降级模式（Web / 整理 / MeTube 正常）
            </span>
            <Link
              to="/settings"
              className="btn btn--sm"
              style={{ borderColor: 'var(--warning)', color: 'var(--warning)', height: 26 }}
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
