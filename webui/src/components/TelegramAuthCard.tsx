import { useCallback, useEffect, useState } from 'react'
import { api, AuthRequiredError } from '../api/client'
import type { TgAuthStatus } from '../api/types'
import { Icon } from './Icon'

interface Props {
  onAuthRequired: () => void
}

export function TelegramAuthCard({ onAuthRequired }: Props) {
  const [status, setStatus] = useState<TgAuthStatus | null>(null)
  const [phone, setPhone] = useState('')
  const [code, setCode] = useState('')
  const [cloudPwd, setCloudPwd] = useState('')
  const [showPwd, setShowPwd] = useState(false)
  const [showReloginForm, setShowReloginForm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null)

  const refreshStatus = useCallback(async () => {
    try {
      const data = await api.getTgAuthStatus()
      setStatus(data)
      if (data.auth_required || data.step !== 'idle') {
        setShowReloginForm(true)
      }
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
    }
  }, [onAuthRequired])

  useEffect(() => {
    refreshStatus()
  }, [refreshStatus])

  async function handleSendCode() {
    if (!phone.trim()) {
      setNotice({ ok: false, text: '请输入手机号（含国家区号，如 +8613800138000）' })
      return
    }
    setBusy(true)
    setNotice(null)
    try {
      const res = await api.tgAuthSendCode(phone.trim())
      setStatus(res.status)
      setNotice({ ok: res.ok, text: res.message })
      if (res.ok) setCode('')
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setNotice({ ok: false, text: '发送验证码请求失败，请检查网络连接或查看日志' })
    } finally {
      setBusy(false)
    }
  }

  async function handleSignIn() {
    if (!code.trim()) {
      setNotice({ ok: false, text: '请输入收到的验证码' })
      return
    }
    setBusy(true)
    setNotice(null)
    try {
      const res = await api.tgAuthSignIn(code.trim())
      setStatus(res.status)
      setNotice({ ok: res.ok || Boolean(res.need_password), text: res.message })
      if (res.ok) {
        setPhone('')
        setCode('')
        setCloudPwd('')
        setShowReloginForm(false)
      } else if (res.need_password) {
        setCode('')
      }
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setNotice({ ok: false, text: '验证码提交失败，请重试' })
    } finally {
      setBusy(false)
    }
  }

  async function handleSubmitPassword() {
    if (!cloudPwd) {
      setNotice({ ok: false, text: '请输入两步验证密码' })
      return
    }
    setBusy(true)
    setNotice(null)
    try {
      const res = await api.tgAuthPassword(cloudPwd)
      setStatus(res.status)
      setNotice({ ok: res.ok, text: res.message })
      if (res.ok) {
        setPhone('')
        setCode('')
        setCloudPwd('')
        setShowReloginForm(false)
      }
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setNotice({ ok: false, text: '两步验证提交失败，请重试' })
    } finally {
      setBusy(false)
    }
  }

  async function handleCancel() {
    setBusy(true)
    setNotice(null)
    try {
      const res = await api.tgAuthCancel()
      setStatus(res.status)
      setCode('')
      setCloudPwd('')
      setNotice({ ok: true, text: res.message })
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired()
      else setNotice({ ok: false, text: '取消失败' })
    } finally {
      setBusy(false)
    }
  }

  const badgeClass = status?.connected
    ? 'badge badge--success'
    : status?.auth_required
      ? 'badge badge--failed'
      : 'badge badge--queued'
  const badgeLabel = !status
    ? '检测中…'
    : status.connected
      ? '已连接'
      : status.auth_required
        ? '会话已失效（需重新登录）'
        : '未连接'

  const borderColor = status?.auth_required ? 'var(--warning)' : undefined

  return (
    <div id="tg-auth" className="card" style={{ padding: '20px 22px', marginBottom: 18, borderColor }}>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          paddingBottom: 12,
          marginBottom: 14,
          borderBottom: '1px solid var(--line-soft)',
          gap: 10,
          flexWrap: 'wrap',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <h3 className="display" style={{ margin: 0, fontSize: 15, letterSpacing: '0.06em' }}>
            TELEGRAM.SESSION // 账号会话管理
          </h3>
          <span className={badgeClass}>
            <i className="dot" />
            {badgeLabel}
          </span>
        </div>
        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
          {status?.connected && !showReloginForm && (
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              onClick={() => setShowReloginForm(true)}
            >
              <Icon name="refresh" size={13} /> 切换 / 重新登录
            </button>
          )}
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={refreshStatus}
            disabled={busy}
          >
            <Icon name="refresh" size={13} /> 刷新状态
          </button>
        </div>
      </div>

      {status?.connected && (
        <div className="mono muted" style={{ fontSize: 12, marginBottom: showReloginForm ? 12 : 0 }}>
          当前账号：{status.user_name || '已授权账号'}
          {status.user_id ? ` · ID ${status.user_id}` : ''}
        </div>
      )}

      {status?.auth_required && (
        <div
          className="mono"
          style={{
            padding: '10px 12px',
            marginBottom: 12,
            border: '1px solid var(--warning)',
            background: 'rgba(255, 196, 0, 0.08)',
            color: 'var(--warning)',
            fontSize: 12,
          }}
        >
          Telegram 登录会话已失效，当前处于降级模式（Web、整理计划、MeTube 均正常工作）。
          在下方重新验证手机号即可原地恢复 Telegram 下载，无需重启容器或登录 SSH。
        </div>
      )}

      {notice && (
        <div
          className="mono"
          style={{
            padding: '9px 12px',
            marginBottom: 12,
            border: `1px solid ${notice.ok ? 'var(--success)' : 'var(--danger)'}`,
            background: notice.ok ? 'rgba(34, 197, 94, 0.09)' : 'rgba(255, 72, 108, 0.09)',
            color: notice.ok ? 'var(--success)' : 'var(--danger)',
            fontSize: 12,
          }}
        >
          {notice.text}
        </div>
      )}

      {status && !status.can_login && (
        <div className="muted" style={{ fontSize: 12 }}>
          当前环境未检测到完整的 api_id / api_hash 或事件循环，暂无法通过网页发起登录。
        </div>
      )}

      {status?.can_login && showReloginForm && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {status.step === 'idle' && (
            <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
              <div className="form-row" style={{ marginBottom: 0, flex: 1, minWidth: 220 }}>
                <label>PHONE_NUMBER // 手机号（含国家区号，如 +8613800138000）</label>
                <input
                  className="field mono"
                  value={phone}
                  onChange={(e) => setPhone(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault()
                      handleSendCode()
                    }
                  }}
                  placeholder="+8613800138000"
                  disabled={busy}
                />
              </div>
              <button
                type="button"
                className="btn btn--primary"
                disabled={busy}
                onClick={handleSendCode}
              >
                <Icon name="send" size={14} /> {busy ? '发送中…' : '发送验证码'}
              </button>
              {status.connected && (
                <button
                  type="button"
                  className="btn btn--ghost"
                  disabled={busy}
                  onClick={() => setShowReloginForm(false)}
                >
                  取消
                </button>
              )}
            </div>
          )}

          {status.step === 'code_sent' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <span className="muted mono" style={{ fontSize: 12 }}>
                已通过「{status.code_type || 'Telegram 验证码'}」发送至 {status.phone_masked}
              </span>
              <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                <div className="form-row" style={{ marginBottom: 0, flex: 1, minWidth: 180 }}>
                  <label>VERIFY_CODE // 验证码</label>
                  <input
                    className="field mono"
                    value={code}
                    onChange={(e) => setCode(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault()
                        handleSignIn()
                      }
                    }}
                    placeholder="输入 5 位验证码"
                    disabled={busy}
                    autoFocus
                  />
                </div>
                <button
                  type="button"
                  className="btn btn--primary"
                  disabled={busy}
                  onClick={handleSignIn}
                >
                  <Icon name="check-circle" size={14} /> {busy ? '验证中…' : '确认登录'}
                </button>
                <button
                  type="button"
                  className="btn btn--ghost"
                  disabled={busy}
                  onClick={handleCancel}
                >
                  取消 / 重发
                </button>
              </div>
            </div>
          )}

          {status.step === 'password_required' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <span className="muted mono" style={{ fontSize: 12 }}>
                账号 {status.phone_masked} 已开启两步验证，请输入云端密码（不会保存到日志）
              </span>
              <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                <div className="form-row" style={{ marginBottom: 0, flex: 1, minWidth: 220 }}>
                  <label>2FA_PASSWORD // 两步验证密码</label>
                  <div style={{ position: 'relative' }}>
                    <input
                      className="field mono"
                      type={showPwd ? 'text' : 'password'}
                      value={cloudPwd}
                      onChange={(e) => setCloudPwd(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                          e.preventDefault()
                          handleSubmitPassword()
                        }
                      }}
                      placeholder="输入两步验证密码"
                      style={{ paddingRight: 40 }}
                      disabled={busy}
                      autoFocus
                    />
                    <button
                      type="button"
                      onClick={() => setShowPwd((v) => !v)}
                      aria-label={showPwd ? '隐藏密码' : '显示密码'}
                      style={{
                        position: 'absolute',
                        right: 10,
                        top: '50%',
                        transform: 'translateY(-50%)',
                        background: 'none',
                        border: 'none',
                        color: 'var(--text-faint)',
                        cursor: 'pointer',
                        padding: 0,
                      }}
                    >
                      <Icon name={showPwd ? 'eye-off' : 'eye'} size={15} />
                    </button>
                  </div>
                </div>
                <button
                  type="button"
                  className="btn btn--primary"
                  disabled={busy}
                  onClick={handleSubmitPassword}
                >
                  <Icon name="check-circle" size={14} /> {busy ? '验证中…' : '提交并恢复下载'}
                </button>
                <button
                  type="button"
                  className="btn btn--ghost"
                  disabled={busy}
                  onClick={handleCancel}
                >
                  取消
                </button>
              </div>
            </div>
          )}

          <div className="faint" style={{ fontSize: 11 }}>
            登录成功前不会删除现有 session 文件；成功后会自动备份旧会话、切换为新会话并原地重启 Telegram 下载与 Bot 服务。
          </div>
        </div>
      )}
    </div>
  )
}
