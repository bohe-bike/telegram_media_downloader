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

      <section className="cyber-stage">
        <div className="cyber-stage__beam" aria-hidden="true" />

        <div className="stage-top">
          <div className="brand-lg">
            <span className="mark"><Icon name="send" size={24} /></span>
            <span>
              <b className="glitch-hover">MEDIA.FETCH</b>
              <span>NETDECK // TELEGRAM ARCHIVE NODE</span>
            </span>
          </div>
          <span className="coord mono">SEC.GATE // 09-HUD</span>
        </div>

        <div className="stage-hero">
          <span className="hud-kicker">UPLINK READY // ENCRYPTED CHANNEL</span>
          <h2>
            将 Telegram 媒体流
            <br />
            <span className="hl">精准归档</span>至本地终端
          </h2>
          <p>
            面向高并发下载与自动化整理的赛博终端控制台：秒级遥测、多维作者识别、备份校验一步到位。
          </p>

          <div className="bootlog mono">
            <div><span className="ok">[OK]</span> LIVE.TELEMETRY <b>实时进度与带宽监控</b></div>
            <div><span className="ok">[OK]</span> RULE.ENGINE <b>标签 · 文件名 · 正文多级识别</b></div>
            <div><span className="ok">[OK]</span> INTEGRITY.CHK <b>执行前自动备份与 SHA-256 校验</b></div>
          </div>
        </div>

        <div className="stage-foot mono">
          <span>CIPHER // AES-128-CBC</span>
          <span>MODE // LOCAL NETDECK</span>
          <span>{version ? `BUILD // v${version}` : 'BUILD // ACTIVE'}</span>
        </div>
      </section>

      <section className="formside">
        <div className="mini-theme">
          <div className="theme-toggle" role="group" aria-label="主题">
            <button type="button" className={theme === 'dark' ? 'is-on' : ''} onClick={() => setTheme('dark')} aria-pressed={theme === 'dark'}>
              <Icon name="moon" size={13} /> NIGHT
            </button>
            <button type="button" className={theme === 'light' ? 'is-on' : ''} onClick={() => setTheme('light')} aria-pressed={theme === 'light'}>
              <Icon name="sun" size={13} /> LAB
            </button>
          </div>
        </div>

        <form className="card formcard" onSubmit={submit}>
          <span className="hud-kicker">AUTH // ACCESS TERMINAL</span>
          <h1>验证终端密钥</h1>
          <p className="sub">请输入访问密码以建立控制台会话。</p>

          <div className="field-group">
            <label htmlFor="pw" className="mono">&gt; ACCESS_KEY</label>
            <div className="pw-wrap">
              <input
                id="pw"
                className="field mono"
                type={show ? 'text' : 'password'}
                placeholder="输入访问密码..."
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                style={{ paddingRight: 44, height: 44 }}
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
            {loading ? 'AUTHENTICATING…' : '接入控制台 // JACK IN'}
          </button>

          {errorMsg && (
            <div className="err show mono">
              <Icon name="inbox" size={15} /> [DENIED] {errorMsg}
            </div>
          )}

          <div className="formfoot mono">
            TELEGRAM MEDIA DOWNLOADER{version ? <> · v{version}</> : null}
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
  grid-template-columns: 1.12fr .88fr;
  background: var(--bg);
  position: relative;
}
.login-root::after {
  content: "";
  position: fixed;
  inset: 0;
  pointer-events: none;
  z-index: 50;
  background: repeating-linear-gradient(
    0deg,
    var(--scanline) 0px,
    var(--scanline) 1px,
    transparent 1px,
    transparent 3px
  );
}

.cyber-stage {
  position: relative;
  overflow: hidden;
  padding: 44px 54px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  border-right: 1px solid var(--line);
  background:
    linear-gradient(var(--grid-line) 1px, transparent 1px),
    linear-gradient(90deg, var(--grid-line) 1px, transparent 1px),
    radial-gradient(640px 420px at 14% 12%, var(--accent-soft), transparent 64%),
    radial-gradient(520px 380px at 90% 92%, var(--magenta-soft), transparent 64%),
    var(--bg-elevated);
  background-size: 36px 36px, 36px 36px, auto, auto, auto;
}
.cyber-stage__beam {
  position: absolute;
  left: 0; right: 0; top: 0;
  height: 120px;
  background: linear-gradient(180deg, transparent, var(--accent-soft), transparent);
  opacity: 0.45;
  pointer-events: none;
  animation: scan-sweep 7s linear infinite;
}
.cyber-stage > *:not(.cyber-stage__beam) { position: relative; z-index: 1; }

.stage-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}
.coord {
  font-size: 11px;
  letter-spacing: 0.14em;
  color: var(--text-faint);
  border: 1px solid var(--line);
  padding: 5px 10px;
}

.brand-lg { display: flex; align-items: center; gap: 14px; }
.brand-lg .mark {
  width: 44px;
  height: 44px;
  display: grid;
  place-items: center;
  background: var(--primary);
  color: var(--primary-ink);
  clip-path: var(--chamfer-sm);
  box-shadow: var(--glow-primary);
}
.brand-lg b {
  font-family: var(--font-display);
  font-size: 20px;
  font-weight: 700;
  letter-spacing: 0.08em;
}
.brand-lg span span {
  display: block;
  font-family: var(--font-mono);
  font-size: 10px;
  color: var(--accent);
  letter-spacing: 0.14em;
  margin-top: 2px;
}

.stage-hero { max-width: 540px; }
.stage-hero h2 {
  font-family: var(--font-display);
  font-size: var(--fs-3xl);
  line-height: 1.14;
  letter-spacing: 0.01em;
  margin: 16px 0 18px;
  font-weight: 700;
}
.stage-hero h2 .hl {
  color: var(--primary);
  text-shadow: 0 0 24px rgba(252, 238, 10, 0.25);
}
[data-theme="light"] .stage-hero h2 .hl {
  color: var(--accent);
  text-shadow: none;
}
.stage-hero p {
  font-size: var(--fs-md);
  color: var(--text-muted);
  line-height: 1.75;
  margin: 0 0 28px;
}

.bootlog {
  border-left: 2px solid var(--accent);
  padding: 12px 16px;
  background: var(--surface);
  border-top: 1px solid var(--line-soft);
  border-right: 1px solid var(--line-soft);
  border-bottom: 1px solid var(--line-soft);
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-size: 12px;
  color: var(--text-muted);
}
.bootlog .ok { color: var(--success); margin-right: 8px; font-weight: 700; }
.bootlog b { color: var(--text); font-family: var(--font-ui); font-weight: 500; margin-left: 8px; }

.stage-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 20px;
  font-size: 11px;
  letter-spacing: 0.1em;
  color: var(--text-faint);
  padding-top: 16px;
  border-top: 1px solid var(--line-soft);
}

.formside {
  display: grid;
  place-items: center;
  padding: 40px;
  position: relative;
  background:
    linear-gradient(var(--grid-line) 1px, transparent 1px),
    linear-gradient(90deg, var(--grid-line) 1px, transparent 1px),
    var(--bg);
  background-size: 36px 36px;
}
.formcard {
  width: 100%;
  max-width: 404px;
  padding: 34px 32px 28px;
}
.formcard h1 {
  font-family: var(--font-display);
  font-size: 24px;
  font-weight: 700;
  margin: 12px 0 6px;
  letter-spacing: 0.04em;
}
.formcard .sub { color: var(--text-muted); font-size: var(--fs-sm); margin: 0 0 26px; }
.field-group { margin-bottom: 18px; }
.field-group label {
  display: block;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.12em;
  color: var(--accent);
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
  background: none;
  cursor: pointer;
  color: var(--text-faint);
  display: grid;
  place-items: center;
}
.pw-wrap .toggle-vis:hover { color: var(--accent); background: var(--accent-soft); }
.btn-block { width: 100%; height: 44px; justify-content: center; font-size: var(--fs-sm); margin-top: 6px; }
.err {
  display: none;
  align-items: center;
  gap: 8px;
  margin-top: 14px;
  padding: 10px 12px;
  border: 1px solid var(--danger);
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 12px;
}
.err.show { display: flex; }
.formfoot {
  margin-top: 24px;
  padding-top: 14px;
  border-top: 1px solid var(--line-soft);
  text-align: center;
  font-size: 11px;
  letter-spacing: 0.08em;
  color: var(--text-faint);
}

.mini-theme { position: absolute; top: 24px; right: 24px; }
.mini-theme .theme-toggle { width: 148px; }
@media (max-width: 900px) {
  .login-root { grid-template-columns: 1fr; }
  .cyber-stage { display: none; }
}
`
