import { useEffect, useState } from 'react'
import CryptoJS from 'crypto-js'
import { api } from '../api/client'
import { Icon } from '../components/Icon'
import type { Theme } from '../lib/useTheme'

interface Props {
  theme: Theme
  setTheme: (t: Theme) => void
  onSuccess: () => void
  loginDisabled?: boolean
}

// 与后端 AesBase64 默认密钥保持一致（可用 env 覆盖后在此同步）
const AES_KEY = '1234123412ABCDEF'
const AES_IV = 'ABCDEF1234123412'

function encrypt(word: string): string {
  const key = CryptoJS.enc.Utf8.parse(AES_KEY)
  const iv = CryptoJS.enc.Utf8.parse(AES_IV)
  const srcs = CryptoJS.enc.Utf8.parse(word)
  const encrypted = CryptoJS.AES.encrypt(srcs, key, {
    iv,
    mode: CryptoJS.mode.CBC,
    padding: CryptoJS.pad.Pkcs7,
  })
  const hexStr = encrypted.ciphertext.toString()
  return CryptoJS.enc.Base64.stringify(CryptoJS.enc.Hex.parse(hexStr))
}

export function LoginPage({ theme, setTheme, onSuccess }: Props) {
  const [password, setPassword] = useState('')
  const [show, setShow] = useState(false)
  const [errorMsg, setErrorMsg] = useState('')
  const [loading, setLoading] = useState(false)
  const [version, setVersion] = useState('')

  useEffect(() => {
    api.getVersion().then((v) => setVersion(v.trim())).catch(() => setVersion(''))
  }, [])

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    if (!password) {
      setErrorMsg('请输入访问密码')
      return
    }
    setLoading(true)
    setErrorMsg('')
    try {
      const body = new URLSearchParams()
      body.set('password', encrypt(password))
      const res = await fetch('/login', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: body.toString(),
      })
      let data: { code?: string; message?: string } = {}
      try {
        data = await res.json()
      } catch {
        data = {}
      }
      if (res.ok && data.code === '1') {
        onSuccess()
      } else if (res.status === 429) {
        setErrorMsg(data.message || '登录尝试过于频繁，请稍后再试')
      } else if (!res.ok) {
        setErrorMsg(data.message || `服务异常 (HTTP ${res.status})，请查看容器日志`)
      } else {
        setErrorMsg(data.message || '密码校验失败，请重试')
        setPassword('')
      }
    } catch {
      setErrorMsg('无法连接后端服务（可能正在重启或网络异常），请稍后重试')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="login-root">
      <style>{loginCss}</style>

      <section className="login-intro">
        <div className="brand-lg">
          <span className="mark"><Icon name="send" size={22} /></span>
          <div>
            <b>TG 媒体助手</b>
            <span>下载与自动整理控制台</span>
          </div>
        </div>

        <div className="intro-hero">
          <h2>
            让 Telegram 媒体下载与整理
            <br />
            变得<span className="hl">简单、清晰、安心</span>
          </h2>
          <p>
            在一个清爽易读的界面里管理频道订阅、实时下载、智能分类与重复文件清理，长时间浏览也轻松不累眼。
          </p>

          <div className="intro-features">
            <div><span className="dot" />实时下载进度、速率与磁盘空间监控</div>
            <div><span className="dot" />按频道规则自动归类音视频与作者目录</div>
            <div><span className="dot" />执行前自动备份、去重校验与一键回滚</div>
          </div>
        </div>

        <div className="intro-foot">
          <span>本地安全访问 · AES-128 加密传输</span>
          {version ? <span>版本 v{version}</span> : null}
        </div>
      </section>

      <section className="formside">
        <div className="mini-theme">
          <div className="theme-toggle" role="group" aria-label="主题">
            <button type="button" className={theme === 'light' ? 'is-on' : ''} onClick={() => setTheme('light')} aria-pressed={theme === 'light'}>
              <Icon name="sun" size={13} /> 浅色
            </button>
            <button type="button" className={theme === 'dark' ? 'is-on' : ''} onClick={() => setTheme('dark')} aria-pressed={theme === 'dark'}>
              <Icon name="moon" size={13} /> 深色
            </button>
          </div>
        </div>

        <form className="card formcard" onSubmit={submit}>
          <h1>欢迎回来</h1>
          <p className="sub">请输入控制台访问密码以继续。</p>

          <div className="field-group">
            <label htmlFor="pw">访问密码</label>
            <div className="pw-wrap">
              <input
                id="pw"
                className="field"
                type={show ? 'text' : 'password'}
                placeholder="输入访问密码..."
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                style={{ paddingRight: 44, height: 42 }}
              />
              <button
                type="button"
                className="toggle-vis"
                aria-label={show ? '隐藏密码' : '显示密码'}
                onClick={() => setShow((s) => !s)}
              >
                <Icon name={show ? 'eye-off' : 'eye'} size={16} />
              </button>
            </div>
          </div>

          <button className="btn btn--primary btn-block" type="submit" disabled={loading}>
            {loading ? '正在验证…' : '登录控制台'}
          </button>

          {errorMsg && (
            <div className="err show">
              <Icon name="inbox" size={15} /> {errorMsg}
            </div>
          )}

          <div className="formfoot">
            Telegram Media Downloader{version ? <> · v{version}</> : null}
          </div>
        </form>
      </section>
    </div>
  )
}

const loginCss = `
.login-root {
  min-height: 100vh;
  display: grid;
  grid-template-columns: 1.1fr 0.9fr;
  background: var(--bg);
}

.login-intro {
  padding: 48px 56px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  background: var(--bg-elevated);
  border-right: 1px solid var(--line);
}

.brand-lg { display: flex; align-items: center; gap: 14px; }
.brand-lg .mark {
  width: 44px;
  height: 44px;
  border-radius: 12px;
  display: grid;
  place-items: center;
  background: var(--primary);
  color: var(--primary-ink);
}
.brand-lg b {
  display: block;
  font-size: 18px;
  font-weight: 700;
  color: var(--text);
}
.brand-lg span {
  display: block;
  font-size: 13px;
  color: var(--text-muted);
  margin-top: 2px;
}

.intro-hero { max-width: 500px; }
.intro-hero h2 {
  font-size: 34px;
  line-height: 1.3;
  margin: 0 0 16px;
  font-weight: 700;
  color: var(--text);
}
.intro-hero h2 .hl { color: var(--primary); }
.intro-hero p {
  font-size: 15px;
  color: var(--text-muted);
  line-height: 1.75;
  margin: 0 0 28px;
}

.intro-features {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 18px 20px;
  border-radius: 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  font-size: 14px;
  color: var(--text);
}
.intro-features > div { display: flex; align-items: center; gap: 10px; }
.intro-features .dot {
  width: 8px;
  height: 8px;
  border-radius: 9999px;
  background: var(--primary);
  flex: 0 0 auto;
}

.intro-foot {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 16px;
  font-size: 12px;
  color: var(--text-faint);
  padding-top: 16px;
  border-top: 1px solid var(--line);
}

.formside {
  display: grid;
  place-items: center;
  padding: 40px;
  position: relative;
}
.mini-theme {
  position: absolute;
  top: 22px;
  right: 24px;
  width: 148px;
}
.formcard {
  width: 100%;
  max-width: 396px;
  padding: 36px 32px 28px;
  border-radius: 14px;
  box-shadow: var(--shadow-md);
}
.formcard h1 {
  font-size: 24px;
  font-weight: 700;
  margin: 0 0 6px;
  color: var(--text);
}
.formcard .sub {
  color: var(--text-muted);
  font-size: 14px;
  margin: 0 0 26px;
}
.field-group { margin-bottom: 18px; }
.field-group label {
  display: block;
  font-size: 13px;
  font-weight: 500;
  color: var(--text-muted);
  margin-bottom: 8px;
}
.pw-wrap { position: relative; line-height: 0; }
.pw-wrap .toggle-vis {
  position: absolute;
  right: 5px;
  top: 50%;
  transform: translateY(-50%);
  width: 34px;
  height: 34px;
  border: none;
  border-radius: 7px;
  background: none;
  cursor: pointer;
  color: var(--text-faint);
  display: grid;
  place-items: center;
}
.pw-wrap .toggle-vis:hover { color: var(--text); background: var(--surface-2); }
.btn-block { width: 100%; height: 42px; justify-content: center; font-size: 14px; margin-top: 4px; }
.err {
  display: none;
  align-items: center;
  gap: 8px;
  margin-top: 14px;
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid var(--danger);
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 13px;
}
.err.show { display: flex; }
.formfoot {
  margin-top: 24px;
  padding-top: 14px;
  border-top: 1px solid var(--line-soft);
  text-align: center;
  font-size: 12px;
  color: var(--text-faint);
}

@media (max-width: 900px) {
  .login-root { grid-template-columns: 1fr; }
  .login-intro { display: none; }
  .formside { padding: 24px 16px; min-height: 100vh; }
}
`
