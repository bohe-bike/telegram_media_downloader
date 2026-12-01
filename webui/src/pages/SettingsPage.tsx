import { useEffect, useState } from 'react'
import { api } from '../api/client'

export function SettingsPage() {
  const [version, setVersion] = useState('—')

  useEffect(() => {
    api.getVersion().then((v) => setVersion(v.trim() || '—')).catch(() => setVersion('—'))
  }, [])

  return (
    <>
      <div className="topbar">
        <div className="topbar__title">
          <span className="hud-kicker">SYS // 04 · NODE CONFIG</span>
          <h1>系统设置</h1>
          <p>RUNTIME PARAMETERS &amp; CONFIGURATION</p>
        </div>
      </div>

      <div className="card" style={{ padding: '22px 26px', maxWidth: 680 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', paddingBottom: 14, marginBottom: 12, borderBottom: '1px solid var(--line-soft)' }}>
          <h3 className="display" style={{ margin: 0, fontSize: 16, letterSpacing: '0.06em' }}>NODE.PARAMETERS // 运行信息</h3>
          <span className="badge badge--done"><i className="dot" />ONLINE</span>
        </div>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <tbody>
            <tr style={{ borderBottom: '1px solid var(--line-soft)' }}>
              <td className="mono muted" style={{ padding: '12px 0', width: 170, fontSize: 12 }}>NODE.VERSION</td>
              <td className="mono" style={{ color: 'var(--accent)' }}>v{version}</td>
            </tr>
            <tr style={{ borderBottom: '1px solid var(--line-soft)' }}>
              <td className="mono muted" style={{ padding: '12px 0', fontSize: 12 }}>ORGANIZE.ENGINE</td>
              <td className="muted" style={{ fontSize: 'var(--fs-sm)' }}>
                在 <code className="mono" style={{ color: 'var(--text)' }}>config.yaml</code> 的 <code className="mono" style={{ color: 'var(--accent)' }}>organize</code> 段调整默认策略后重启生效
              </td>
            </tr>
            <tr style={{ borderBottom: '1px solid var(--line-soft)' }}>
              <td className="mono muted" style={{ padding: '12px 0', fontSize: 12 }}>RULES.STORAGE</td>
              <td className="muted" style={{ fontSize: 'var(--fs-sm)' }}>
                页面保存的作者别名与频道默认规则持久化在 <code className="mono" style={{ color: 'var(--text)' }}>log/organize_rules.json</code>
              </td>
            </tr>
            <tr>
              <td className="mono muted" style={{ padding: '12px 0', fontSize: 12 }}>TELEGRAM.API</td>
              <td className="muted" style={{ fontSize: 'var(--fs-sm)' }}>
                在 <code className="mono" style={{ color: 'var(--text)' }}>config.yaml</code> 中维护 <code className="mono" style={{ color: 'var(--accent)' }}>api_id</code> / <code className="mono" style={{ color: 'var(--accent)' }}>api_hash</code>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </>
  )
}
