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
  const [error, setError] = useState(false)
  const [loading, setLoading] = useState(false)
  const [version, setVersion] = useState('')

  useEffect(() => {
    api.getVersion().then((v) => setVersion(v.trim())).catch(() => setVersion(''))
  }, [])

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    if (!password) {
      setError(true)
      return
    }
    setLoading(true)
    setError(false)
    try {
      const body = new URLSearchParams()
      body.set('password', encrypt(password))
      const res = await fetch('/login', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: body.toString(),
      })
      const data = await res.json()
      if (data.code === '1') {
        onSuccess()
      } else {
        setError(true)
        setPassword('')
      }
    } catch {
      setError(true)
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="login-root">
      <style>{loginCss}</style>
      <section className="brandside">
        <div className="brand-lg">
          <span className="mark"><Icon name="send" size={26} /></span>
          <span><b>Media Fetch</b><span>TELEGRAM DOWNLOADER</span></span>
        </div>
        <div className="hero">
          <h2>把 Telegram 的媒体<br /><span className="hl">优雅地</span>收进你的媒体库</h2>
          <p>批量下载、自动分类、备份校验，一站式管理你的音频与视频收藏。</p>
        </div>
        <div className="stats">
          <div className="stat"><b>实时监控</b><span>进度与速度秒级刷新</span></div>
          <div className="stat"><b>自动归类</b><span>按频道与作者整理媒体</span></div>
          <div className="stat"><b>备份校验</b><span>执行前自动备份防丢失</span></div>
        </div>
      </section>

      <section className="formside">
        <div className="mini-theme">
          <div className="theme-toggle" role="group">
            <button className={theme === 'dark' ? 'is-on' : ''} onClick={() => setTheme('dark')} aria-pressed={theme === 'dark'}>
              <Icon name="moon" size={14} />
            </button>
            <button className={theme === 'light' ? 'is-on' : ''} onClick={() => setTheme('light')} aria-pressed={theme === 'light'}>
              <Icon name="sun" size={14} />
            </button>
          </div>
        </div>

        <form className="formcard" onSubmit={submit}>
          <h1>欢迎回来</h1>
          <p className="sub">请输入访问密码以进入下载面板。</p>

          <div className="field-group">
            <label htmlFor="pw">访问密码</label>
            <div className="pw-wrap">
              <input
                id="pw"
                className="field"
                type={show ? 'text' : 'password'}
                placeholder="请输入密码"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                style={{ paddingRight: 44 }}
              />
              <button type="button" className="toggle-vis" aria-label={show ? '隐藏密码' : '显示密码'} onClick={() => setShow((s) => !s)}>
                <Icon name={show ? 'eye-off' : 'eye'} size={17} />
              </button>
            </div>
          </div>

          <button className="btn btn--primary btn-block" type="submit" disabled={loading}>
            {loading ? '登录中…' : '进入面板'}
          </button>

          {error && (
            <div className="err show">
              <Icon name="inbox" size={16} /> 密码错误，请重试
            </div>
          )}

          <div className="formfoot">
            Telegram Media Downloader{version ? <> · <span className="ver">v{version}</span></> : null}
          </div>
        </form>
      </section>
    </div>
  )
}

const loginCss = `
.login-root { min-height: 100vh; display: grid; grid-template-columns: 1.05fr .95fr; background: var(--bg); }
.brandside { position: relative; overflow: hidden; padding: 56px; display: flex; flex-direction: column; justify-content: space-between; border-right: 1px solid var(--line);
  background: radial-gradient(900px 520px at 20% 0%, var(--primary-soft), transparent 60%), radial-gradient(700px 520px at 90% 100%, var(--accent-soft), transparent 60%), var(--bg-elevated); }
.brandside::before { content: ""; position: absolute; inset: 0; pointer-events: none;
  background-image: linear-gradient(var(--grid-line) 1px, transparent 1px), linear-gradient(90deg, var(--grid-line) 1px, transparent 1px);
  background-size: 40px 40px; mask-image: radial-gradient(circle at 30% 30%, #000, transparent 78%); }
.brandside > * { position: relative; z-index: 1; }
.brand-lg { display: flex; align-items: center; gap: 14px; }
.brand-lg .mark { width: 48px; height: 48px; border-radius: 12px; display: grid; place-items: center; background: linear-gradient(140deg, var(--primary), var(--accent)); color: #fff; box-shadow: var(--glow); }
.brand-lg b { font-size: var(--fs-lg); font-weight: 700; }
.brand-lg span span { display: block; font-size: var(--fs-xs); color: var(--text-muted); letter-spacing: .16em; }
.hero h2 { font-size: var(--fs-3xl); line-height: 1.15; letter-spacing: -.03em; margin: 0 0 18px; font-weight: 700; max-width: 12em; }
.hero h2 .hl { color: var(--primary); }
.hero p { font-size: var(--fs-md); color: var(--text-muted); line-height: 1.7; max-width: 26em; margin: 0; }
.stats { display: flex; gap: 32px; }
.stat b { font-size: var(--fs-lg); font-weight: 700; display: block; letter-spacing: -.01em; margin-bottom: 4px; }
.stat span { font-size: var(--fs-xs); color: var(--text-muted); }
.formside { display: grid; place-items: center; padding: 40px; position: relative; }
.formcard { width: 100%; max-width: 384px; }
.formcard h1 { font-size: var(--fs-xl); font-weight: 700; margin: 0 0 6px; letter-spacing: -.02em; }
.formcard .sub { color: var(--text-muted); font-size: var(--fs-sm); margin: 0 0 32px; }
.field-group { margin-bottom: 18px; }
.field-group label { display: block; font-size: var(--fs-xs); font-weight: 600; color: var(--text-muted); margin-bottom: 8px; }
.pw-wrap { position: relative; line-height: 0; }
.pw-wrap .toggle-vis { position: absolute; right: 5px; top: 50%; transform: translateY(-50%); width: 34px; height: 34px; border: none; background: none; cursor: pointer; color: var(--text-faint); display: grid; place-items: center; border-radius: 6px; }
.pw-wrap .toggle-vis:hover { color: var(--text); background: var(--surface-hover); }
.btn-block { width: 100%; height: 46px; justify-content: center; font-size: var(--fs-md); margin-top: 8px; }
.err { display: none; align-items: center; gap: 8px; margin-top: 14px; padding: 10px 12px; border-radius: var(--radius); background: var(--danger-soft); color: var(--danger); font-size: var(--fs-sm); }
.err.show { display: flex; }
.formfoot { margin-top: 26px; text-align: center; font-size: var(--fs-xs); color: var(--text-muted); }
.formfoot .ver { font-family: var(--font-mono); }
.mini-theme { position: absolute; top: 24px; right: 24px; }
.mini-theme .theme-toggle { width: auto; }
.mini-theme .theme-toggle button { flex: 0 0 auto; min-width: 34px; min-height: 30px; }
@media (max-width: 860px) { .login-root { grid-template-columns: 1fr; } .brandside { display: none; } }
`
