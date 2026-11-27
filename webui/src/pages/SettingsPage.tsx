import { useEffect, useState } from 'react'
import { api } from '../api/client'

export function SettingsPage() {
  const [version, setVersion] = useState('—')

  useEffect(() => {
    api.getVersion().then(setVersion).catch(() => setVersion('—'))
  }, [])

  return (
    <>
      <div className="topbar">
        <div className="topbar__title">
          <h1>设置</h1>
          <p>运行信息与配置入口</p>
        </div>
      </div>

      <div className="card" style={{ padding: '22px 24px', maxWidth: 640 }}>
        <h3 style={{ margin: '0 0 16px', fontSize: 'var(--fs-lg)' }}>运行信息</h3>
        <table style={{ width: '100%' }}>
          <tbody>
            <tr>
              <td className="muted" style={{ padding: '10px 0', width: 140 }}>应用版本</td>
              <td className="mono">{version}</td>
            </tr>
            <tr>
              <td className="muted" style={{ padding: '10px 0' }}>整理配置</td>
              <td className="muted">在 config.yaml 的 organize 段修改后重启生效</td>
            </tr>
            <tr>
              <td className="muted" style={{ padding: '10px 0' }}>下载账号</td>
              <td className="muted">在 config.yaml 的 api_id / api_hash 配置</td>
            </tr>
          </tbody>
        </table>
      </div>
    </>
  )
}
