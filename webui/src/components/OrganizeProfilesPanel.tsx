import { useEffect, useMemo, useState } from 'react'
import type {
  ChannelProfile,
  MediaRule,
  MediaRuleKind,
  MediaRuleLayout,
  MediaRuleResolver,
} from '../api/types'
import { Icon } from './Icon'
import { channelColor } from '../lib/format'

interface Props {
  initialRules: MediaRule[]
  initialProfiles: ChannelProfile[]
  availableChannels: string[]
  defaultSyncRoot: string
  busy: boolean
  onSave: (mediaRules: MediaRule[], channelProfiles: ChannelProfile[]) => Promise<boolean>
}

const LAYOUT_LABELS: Record<MediaRuleLayout, string> = {
  by_author: '按作者分目录',
  by_channel: '按频道分目录',
  flat: '平铺到子目录',
  skip: '跳过不整理',
}

const RESOLVER_LABELS: Array<{ id: MediaRuleResolver; label: string }> = [
  { id: 'pattern', label: '命名正则' },
  { id: 'tag', label: '音频标签' },
  { id: 'sidecar', label: 'info.json' },
  { id: 'filename', label: '文件名识别' },
  { id: 'caption', label: '消息正文' },
  { id: 'channel_default', label: '频道默认作者' },
  { id: 'cluster', label: '同频道聚类' },
]

function makeId(prefix: string, existing: Set<string>): string {
  let idx = 1
  while (existing.has(`${prefix}_${idx}`)) idx += 1
  return `${prefix}_${idx}`
}

function emptyRule(kind: MediaRuleKind, existingIds: Set<string>): MediaRule {
  return {
    id: makeId(kind === 'audio' ? 'audio_rule' : 'video_rule', existingIds),
    name: kind === 'audio' ? '新音频规则' : '新视频规则',
    kind,
    layout: 'by_author',
    sub_dir: kind === 'audio' ? 'mp3' : 'mp4',
    resolvers: [],
    write_audio_tags: kind === 'audio' ? null : null,
    fixed_author: '',
    source_markers: [],
  }
}

function emptyProfile(existingIds: Set<string>): ChannelProfile {
  return {
    id: makeId('profile', existingIds),
    name: '',
    channels: [],
    target_root: '',
    pending_dir: '',
    audio_rule: '',
    video_rule: '',
  }
}

export function OrganizeProfilesPanel({
  initialRules,
  initialProfiles,
  availableChannels,
  defaultSyncRoot,
  busy,
  onSave,
}: Props) {
  const [mediaRules, setMediaRules] = useState<MediaRule[]>(initialRules)
  const [profiles, setProfiles] = useState<ChannelProfile[]>(initialProfiles)
  const [dirty, setDirty] = useState(false)

  // 规则表单状态
  const [editingRuleIdx, setEditingRuleIdx] = useState<number | null>(null)
  const [ruleDraft, setRuleDraft] = useState<MediaRule | null>(null)
  const [ruleMarkersText, setRuleMarkersText] = useState('')
  const [ruleSubDirInherit, setRuleSubDirInherit] = useState(false)

  // 方案表单状态
  const [editingProfileIdx, setEditingProfileIdx] = useState<number | null>(null)
  const [profileDraft, setProfileDraft] = useState<ChannelProfile | null>(null)
  const [profileChannelsText, setProfileChannelsText] = useState('')

  useEffect(() => {
    setMediaRules(initialRules)
    setProfiles(initialProfiles)
    setDirty(false)
  }, [initialRules, initialProfiles])

  const audioRules = useMemo(() => mediaRules.filter((r) => r.kind === 'audio'), [mediaRules])
  const videoRules = useMemo(() => mediaRules.filter((r) => r.kind === 'video'), [mediaRules])
  const ruleMap = useMemo(() => new Map(mediaRules.map((r) => [r.id, r])), [mediaRules])

  function startNewRule(kind: MediaRuleKind, preset?: Partial<MediaRule>) {
    const existing = new Set(mediaRules.map((r) => r.id))
    const base = { ...emptyRule(kind, existing), ...preset }
    if (preset?.id && !existing.has(preset.id)) base.id = preset.id
    setEditingRuleIdx(-1)
    setRuleDraft(base)
    setRuleSubDirInherit(base.sub_dir === null)
    setRuleMarkersText((base.source_markers || []).join(', '))
  }

  function startEditRule(idx: number) {
    const r = mediaRules[idx]
    setEditingRuleIdx(idx)
    setRuleDraft({ ...r, resolvers: [...(r.resolvers || [])], source_markers: [...(r.source_markers || [])] })
    setRuleSubDirInherit(r.sub_dir === null)
    setRuleMarkersText((r.source_markers || []).join(', '))
  }

  function commitRule(e: React.FormEvent) {
    e.preventDefault()
    if (!ruleDraft) return
    const cleanName = ruleDraft.name.trim() || ruleDraft.id.trim()
    const cleanId = ruleDraft.id.trim().replace(/\s+/g, '_') || makeId(ruleDraft.kind, new Set(mediaRules.map((r) => r.id)))
    const nextRule: MediaRule = {
      ...ruleDraft,
      id: cleanId,
      name: cleanName,
      sub_dir: ruleSubDirInherit ? null : (ruleDraft.sub_dir ?? '').trim().replace(/^[/\\]+|[/\\]+$/g, ''),
      write_audio_tags: ruleDraft.kind === 'audio' ? ruleDraft.write_audio_tags : null,
      fixed_author: ruleDraft.layout === 'by_author' ? ruleDraft.fixed_author.trim() : '',
      resolvers: ruleDraft.layout === 'by_author' ? ruleDraft.resolvers : [],
      source_markers: ruleMarkersText
        .split(/[\r\n,，]+/)
        .map((s) => s.trim())
        .filter(Boolean),
    }

    setMediaRules((prev) => {
      const copy = [...prev]
      if (editingRuleIdx === -1 || editingRuleIdx === null) {
        if (copy.some((r) => r.id === nextRule.id)) {
          nextRule.id = makeId(nextRule.id, new Set(copy.map((r) => r.id)))
        }
        copy.push(nextRule)
      } else {
        const oldId = copy[editingRuleIdx]?.id
        copy[editingRuleIdx] = nextRule
        if (oldId && oldId !== nextRule.id) {
          setProfiles((pList) =>
            pList.map((p) => ({
              ...p,
              audio_rule: p.audio_rule === oldId ? nextRule.id : p.audio_rule,
              video_rule: p.video_rule === oldId ? nextRule.id : p.video_rule,
            })),
          )
        }
      }
      return copy
    })
    setDirty(true)
    setEditingRuleIdx(null)
    setRuleDraft(null)
  }

  function removeRule(idx: number) {
    const target = mediaRules[idx]
    if (!target) return
    setMediaRules((prev) => prev.filter((_, i) => i !== idx))
    setProfiles((prev) =>
      prev.map((p) => ({
        ...p,
        audio_rule: p.audio_rule === target.id ? '' : p.audio_rule,
        video_rule: p.video_rule === target.id ? '' : p.video_rule,
      })),
    )
    setDirty(true)
  }

  function quickAddPreset(preset: Omit<MediaRule, 'id'> & { idHint: string }) {
    const existing = new Set(mediaRules.map((r) => r.id))
    const id = existing.has(preset.idHint) ? makeId(preset.idHint, existing) : preset.idHint
    const created: MediaRule = {
      id,
      name: preset.name,
      kind: preset.kind,
      layout: preset.layout,
      sub_dir: preset.sub_dir,
      resolvers: preset.resolvers,
      write_audio_tags: preset.write_audio_tags,
      fixed_author: preset.fixed_author,
      source_markers: preset.source_markers,
    }
    setMediaRules((prev) => [...prev, created])
    setDirty(true)
  }

  function startNewProfile() {
    const existing = new Set(profiles.map((p) => p.id))
    const draft = emptyProfile(existing)
    setEditingProfileIdx(-1)
    setProfileDraft(draft)
    setProfileChannelsText('')
  }

  function startEditProfile(idx: number) {
    const p = profiles[idx]
    setEditingProfileIdx(idx)
    setProfileDraft({ ...p, channels: [...(p.channels || [])] })
    setProfileChannelsText((p.channels || []).join('\n'))
  }

  function toggleChannelChip(ch: string) {
    const current = profileChannelsText
      .split(/[\r\n,，]+/)
      .map((s) => s.trim())
      .filter(Boolean)
    const exists = current.some((c) => c.toLowerCase() === ch.toLowerCase())
    const next = exists
      ? current.filter((c) => c.toLowerCase() !== ch.toLowerCase())
      : [...current, ch]
    setProfileChannelsText(next.join('\n'))
  }

  function commitProfile(e: React.FormEvent) {
    e.preventDefault()
    if (!profileDraft) return
    const channels = Array.from(
      new Set(
        profileChannelsText
          .split(/[\r\n,，]+/)
          .map((s) => s.trim())
          .filter(Boolean),
      ),
    )
    const cleanName = profileDraft.name.trim() || (channels[0] ? `${channels[0]} 方案` : profileDraft.id)
    const nextProfile: ChannelProfile = {
      ...profileDraft,
      name: cleanName,
      channels,
      target_root: profileDraft.target_root.trim(),
      pending_dir: profileDraft.pending_dir.trim(),
    }
    setProfiles((prev) => {
      const copy = [...prev]
      if (editingProfileIdx === -1 || editingProfileIdx === null) {
        if (copy.some((p) => p.id === nextProfile.id)) {
          nextProfile.id = makeId('profile', new Set(copy.map((p) => p.id)))
        }
        copy.push(nextProfile)
      } else {
        copy[editingProfileIdx] = nextProfile
      }
      return copy
    })
    setDirty(true)
    setEditingProfileIdx(null)
    setProfileDraft(null)
  }

  function removeProfile(idx: number) {
    setProfiles((prev) => prev.filter((_, i) => i !== idx))
    setDirty(true)
  }

  function moveProfile(idx: number, delta: -1 | 1) {
    const targetIdx = idx + delta
    if (targetIdx < 0 || targetIdx >= profiles.length) return
    setProfiles((prev) => {
      const copy = [...prev]
      const [item] = copy.splice(idx, 1)
      copy.splice(targetIdx, 0, item)
      return copy
    })
    setDirty(true)
  }

  async function handleSaveAll() {
    const ok = await onSave(mediaRules, profiles)
    if (ok) setDirty(false)
  }

  const selectedChannelSet = useMemo(() => {
    return new Set(
      profileChannelsText
        .split(/[\r\n,，]+/)
        .map((s) => s.trim().toLowerCase())
        .filter(Boolean),
    )
  }, [profileChannelsText])

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
      {/* 顶部保存条 */}
      <div className="card" style={{ padding: '14px 18px', display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
          <span className="hud-kicker">MULTI-RULE ROUTING // 分频道规则路由</span>
          <span className="muted" style={{ fontSize: 12 }}>
            先在下方定义可复用的「音频规则 / 视频规则」，再通过「频道整理方案」把不同频道映射到对应的规则组合与目标根目录。未命中的频道自动沿用全局默认设置。
          </span>
        </div>
        <span style={{ flex: 1 }} />
        {dirty && (
          <span className="badge badge--conflict">
            <i className="dot" />有未保存更改
          </span>
        )}
        <button
          type="button"
          className="btn btn--primary btn--sm"
          disabled={busy || !dirty}
          onClick={handleSaveAll}
        >
          <Icon name="check-circle" size={14} /> 保存方案与规则并刷新计划
        </button>
      </div>

      {/* ==================== SECTION 1: MEDIA RULES ==================== */}
      <div className="card" style={{ padding: '18px 20px', display: 'flex', flexDirection: 'column', gap: 14 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span className="hud-kicker">01 // 音视频规则库 ({mediaRules.length})</span>
          <span style={{ flex: 1 }} />
          <button type="button" className="btn btn--sm" disabled={busy} onClick={() => startNewRule('audio')}>
            <Icon name="plus" size={13} /> 新建音频规则
          </button>
          <button type="button" className="btn btn--sm" disabled={busy} onClick={() => startNewRule('video')}>
            <Icon name="plus" size={13} /> 新建视频规则
          </button>
        </div>

        {/* 一键预设按钮 */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <span className="mono faint" style={{ fontSize: 11 }}>快捷预设：</span>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            style={{ height: 26, fontSize: 11 }}
            onClick={() =>
              quickAddPreset({
                idHint: 'asmr_audio',
                name: 'ASMR 音频（按作者+写标签）',
                kind: 'audio',
                layout: 'by_author',
                sub_dir: 'mp3',
                resolvers: [],
                write_audio_tags: true,
                fixed_author: '',
                source_markers: [],
              })
            }
          >
            + ASMR 音频（按作者）
          </button>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            style={{ height: 26, fontSize: 11 }}
            onClick={() =>
              quickAddPreset({
                idHint: 'asmr_video',
                name: 'ASMR 视频（按作者）',
                kind: 'video',
                layout: 'by_author',
                sub_dir: 'mp4',
                resolvers: [],
                write_audio_tags: null,
                fixed_author: '',
                source_markers: [],
              })
            }
          >
            + ASMR 视频（按作者）
          </button>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            style={{ height: 26, fontSize: 11 }}
            onClick={() =>
              quickAddPreset({
                idHint: 'private_video_channel',
                name: '私密视频（按频道归档）',
                kind: 'video',
                layout: 'by_channel',
                sub_dir: '',
                resolvers: [],
                write_audio_tags: null,
                fixed_author: '',
                source_markers: [],
              })
            }
          >
            + 私密视频（按频道）
          </button>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            style={{ height: 26, fontSize: 11 }}
            onClick={() =>
              quickAddPreset({
                idHint: 'private_video_flat',
                name: '私密视频（平铺归档）',
                kind: 'video',
                layout: 'flat',
                sub_dir: '',
                resolvers: [],
                write_audio_tags: null,
                fixed_author: '',
                source_markers: [],
              })
            }
          >
            + 私密视频（平铺）
          </button>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            style={{ height: 26, fontSize: 11 }}
            onClick={() =>
              quickAddPreset({
                idHint: 'skip_audio',
                name: '跳过音频整理',
                kind: 'audio',
                layout: 'skip',
                sub_dir: null,
                resolvers: [],
                write_audio_tags: false,
                fixed_author: '',
                source_markers: [],
              })
            }
          >
            + 跳过音频
          </button>
        </div>

        {/* 规则编辑表单 */}
        {ruleDraft && (
          <form
            onSubmit={commitRule}
            style={{
              border: '1px solid var(--accent)',
              padding: '14px 16px',
              background: 'var(--bg-elevated)',
              display: 'flex',
              flexDirection: 'column',
              gap: 12,
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span className="hud-kicker">
                {editingRuleIdx === -1 ? 'CREATE RULE' : 'EDIT RULE'} // {ruleDraft.kind === 'audio' ? '音频规则' : '视频规则'}
              </span>
              <span style={{ flex: 1 }} />
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => { setRuleDraft(null); setEditingRuleIdx(null) }}>
                <Icon name="x" size={13} /> 取消
              </button>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                <span className="muted">规则名称</span>
                <input
                  className="field"
                  value={ruleDraft.name}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, name: e.target.value })}
                  placeholder="如：ASMR 音频规则"
                  required
                />
              </label>

              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                <span className="muted">规则 ID（YAML 标识）</span>
                <input
                  className="field mono"
                  value={ruleDraft.id}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, id: e.target.value })}
                  placeholder="如：audio_rule_1"
                />
              </label>

              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                <span className="muted">适用媒体类型</span>
                <select
                  className="field"
                  value={ruleDraft.kind}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, kind: e.target.value as MediaRuleKind })}
                >
                  <option value="audio">音频 (Audio)</option>
                  <option value="video">视频 (Video)</option>
                </select>
              </label>

              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                <span className="muted">归档布局</span>
                <select
                  className="field"
                  value={ruleDraft.layout}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, layout: e.target.value as MediaRuleLayout })}
                >
                  <option value="by_author">按作者分目录（子目录/作者/文件）</option>
                  <option value="by_channel">按频道分目录（子目录/频道/文件）</option>
                  <option value="flat">平铺目录（子目录/文件）</option>
                  <option value="skip">跳过不整理</option>
                </select>
              </label>
            </div>

            {ruleDraft.layout !== 'skip' && (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                  <span className="muted" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    子目录（相对目标根目录）
                    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, cursor: 'pointer', fontSize: 11 }}>
                      <input
                        type="checkbox"
                        checked={ruleSubDirInherit}
                        onChange={(e) => {
                          setRuleSubDirInherit(e.target.checked)
                          if (e.target.checked) setRuleDraft({ ...ruleDraft, sub_dir: null })
                          else setRuleDraft({ ...ruleDraft, sub_dir: '' })
                        }}
                      />
                      继承全局 ({ruleDraft.kind === 'audio' ? 'mp3' : 'mp4'})
                    </label>
                  </span>
                  <input
                    className="field mono"
                    disabled={ruleSubDirInherit}
                    value={ruleSubDirInherit ? '' : (ruleDraft.sub_dir ?? '')}
                    onChange={(e) => setRuleDraft({ ...ruleDraft, sub_dir: e.target.value })}
                    placeholder={ruleSubDirInherit ? '继承全局默认子目录' : '留空表示直接放在目标根目录下，如 private_vid'}
                  />
                </div>

                {ruleDraft.kind === 'audio' && (
                  <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                    <span className="muted">音频 ID3 标签写入</span>
                    <select
                      className="field"
                      value={ruleDraft.write_audio_tags === null ? 'inherit' : ruleDraft.write_audio_tags ? 'yes' : 'no'}
                      onChange={(e) => {
                        const v = e.target.value
                        setRuleDraft({
                          ...ruleDraft,
                          write_audio_tags: v === 'inherit' ? null : v === 'yes',
                        })
                      }}
                    >
                      <option value="inherit">继承全局设置</option>
                      <option value="yes">强制写入标签</option>
                      <option value="no">不写入标签</option>
                    </select>
                  </label>
                )}

                {ruleDraft.layout === 'by_author' && (
                  <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                    <span className="muted">固定作者（可选，填写后跳过自动识别）</span>
                    <input
                      className="field"
                      value={ruleDraft.fixed_author}
                      onChange={(e) => setRuleDraft({ ...ruleDraft, fixed_author: e.target.value })}
                      placeholder="留空则按识别链自动推断作者"
                    />
                  </label>
                )}
              </div>
            )}

            {ruleDraft.layout === 'by_author' && !ruleDraft.fixed_author.trim() && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', fontSize: 12 }}>
                  <span className="muted">作者识别链（全部不勾选 = 启用完整默认链）：</span>
                  {RESOLVER_LABELS.map((item) => {
                    if (item.id === 'tag' && ruleDraft.kind === 'video') return null
                    const active = ruleDraft.resolvers.includes(item.id)
                    return (
                      <label key={item.id} style={{ display: 'inline-flex', alignItems: 'center', gap: 4, cursor: 'pointer' }}>
                        <input
                          type="checkbox"
                          checked={active}
                          onChange={(e) => {
                            const next = e.target.checked
                              ? [...ruleDraft.resolvers, item.id]
                              : ruleDraft.resolvers.filter((r) => r !== item.id)
                            setRuleDraft({ ...ruleDraft, resolvers: next })
                          }}
                        />
                        {item.label}
                      </label>
                    )
                  })}
                </div>
                <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                  <span className="muted">额外干扰词 / 来源标记（逗号分隔，会与全局 source_markers 合并）</span>
                  <input
                    className="field mono"
                    value={ruleMarkersText}
                    onChange={(e) => setRuleMarkersText(e.target.value)}
                    placeholder="如：@某个搬运号, 独家水印"
                  />
                </label>
              </div>
            )}

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="submit" className="btn btn--primary btn--sm">
                <Icon name="check-circle" size={13} /> 确认规则
              </button>
            </div>
          </form>
        )}

        <div className="tablecard">
          <table className="tbl">
            <thead>
              <tr>
                <th style={{ width: 82 }}>KIND</th>
                <th>RULE // 规则名称与 ID</th>
                <th style={{ width: 130 }}>LAYOUT</th>
                <th style={{ width: 140 }}>SUB DIR</th>
                <th>OPTIONS // 细节</th>
                <th style={{ width: 110 }}>OP</th>
              </tr>
            </thead>
            <tbody>
              {mediaRules.length === 0 && (
                <tr>
                  <td colSpan={6} className="empty">
                    [ EMPTY // 暂无自定义音视频规则，可点击上方快捷预设或「新建规则」开始 ]
                  </td>
                </tr>
              )}
              {mediaRules.map((rule, idx) => (
                <tr key={rule.id}>
                  <td>
                    <span className={`fname__ic ${rule.kind === 'audio' ? 'aud' : 'vid'}`}>
                      {rule.kind === 'audio' ? 'AUD' : 'VID'}
                    </span>
                  </td>
                  <td>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                      <b>{rule.name}</b>
                      <span className="mono faint" style={{ fontSize: 11 }}>{rule.id}</span>
                    </div>
                  </td>
                  <td>
                    <span className="mono" style={{ fontSize: 12, color: rule.layout === 'skip' ? 'var(--text-faint)' : 'var(--accent)' }}>
                      {LAYOUT_LABELS[rule.layout] ?? rule.layout}
                    </span>
                  </td>
                  <td className="mono muted" style={{ fontSize: 12 }}>
                    {rule.layout === 'skip'
                      ? '—'
                      : rule.sub_dir === null
                        ? `继承默认 (${rule.kind === 'audio' ? 'mp3' : 'mp4'})`
                        : rule.sub_dir === ''
                          ? '/ (根目录)'
                          : rule.sub_dir}
                  </td>
                  <td className="mono muted" style={{ fontSize: 11 }}>
                    {[
                      rule.fixed_author ? `固定作者:${rule.fixed_author}` : '',
                      rule.kind === 'audio' && rule.write_audio_tags !== null
                        ? (rule.write_audio_tags ? '写标签:开' : '写标签:关')
                        : '',
                      rule.resolvers?.length ? `识别链:${rule.resolvers.join('>')}` : '',
                      rule.source_markers?.length ? `干扰词+${rule.source_markers.length}` : '',
                    ]
                      .filter(Boolean)
                      .join(' · ') || '默认参数'}
                  </td>
                  <td>
                    <div style={{ display: 'inline-flex', gap: 4 }}>
                      <button
                        type="button"
                        className="btn btn--ghost btn--sm"
                        style={{ height: 26, padding: '0 8px' }}
                        onClick={() => startEditRule(idx)}
                      >
                        <Icon name="edit" size={12} />
                      </button>
                      <button
                        type="button"
                        className="btn btn--ghost btn--sm"
                        style={{ height: 26, padding: '0 8px', color: 'var(--danger)' }}
                        onClick={() => removeRule(idx)}
                      >
                        <Icon name="trash" size={12} />
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* ==================== SECTION 2: CHANNEL PROFILES ==================== */}
      <div className="card" style={{ padding: '18px 20px', display: 'flex', flexDirection: 'column', gap: 14 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span className="hud-kicker">02 // 频道整理方案 ({profiles.length})</span>
          <span className="muted" style={{ fontSize: 12 }}>
            精确频道名优先于通配符（如 <code className="mono">*私密*</code> 或 <code className="mono">*</code> 兜底）
          </span>
          <span style={{ flex: 1 }} />
          <button type="button" className="btn btn--primary btn--sm" disabled={busy} onClick={startNewProfile}>
            <Icon name="plus" size={13} /> 新建频道方案
          </button>
        </div>

        {/* 方案编辑表单 */}
        {profileDraft && (
          <form
            onSubmit={commitProfile}
            style={{
              border: '1px solid var(--accent)',
              padding: '14px 16px',
              background: 'var(--bg-elevated)',
              display: 'flex',
              flexDirection: 'column',
              gap: 12,
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span className="hud-kicker">
                {editingProfileIdx === -1 ? 'CREATE PROFILE' : 'EDIT PROFILE'} // 频道绑定与目标库
              </span>
              <span style={{ flex: 1 }} />
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => { setProfileDraft(null); setEditingProfileIdx(null) }}>
                <Icon name="x" size={13} /> 取消
              </button>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                <span className="muted">方案名称</span>
                <input
                  className="field"
                  value={profileDraft.name}
                  onChange={(e) => setProfileDraft({ ...profileDraft, name: e.target.value })}
                  placeholder="如：ASMR 精选 / 私密收藏视频"
                  required
                />
              </label>

              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                <span className="muted">目标同步根目录 (target_root)</span>
                <input
                  className="field mono"
                  value={profileDraft.target_root}
                  onChange={(e) => setProfileDraft({ ...profileDraft, target_root: e.target.value })}
                  placeholder={defaultSyncRoot ? `留空则继承全局：${defaultSyncRoot}` : '如：/sync/folder1'}
                />
              </label>

              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                <span className="muted">音频规则 (audio_rule)</span>
                <select
                  className="field"
                  value={profileDraft.audio_rule}
                  onChange={(e) => setProfileDraft({ ...profileDraft, audio_rule: e.target.value })}
                >
                  <option value="">默认规则（按作者 · 全局 mp3）</option>
                  {audioRules.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.name} [{LAYOUT_LABELS[r.layout]}]
                    </option>
                  ))}
                </select>
              </label>

              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                <span className="muted">视频规则 (video_rule)</span>
                <select
                  className="field"
                  value={profileDraft.video_rule}
                  onChange={(e) => setProfileDraft({ ...profileDraft, video_rule: e.target.value })}
                >
                  <option value="">默认规则（按作者 · 全局 mp4）</option>
                  {videoRules.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.name} [{LAYOUT_LABELS[r.layout]}]
                    </option>
                  ))}
                </select>
              </label>
            </div>

            {availableChannels.length > 0 && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                <span className="muted" style={{ fontSize: 12 }}>快速点选已发现的频道文件夹：</span>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                  {availableChannels.map((ch) => {
                    const active = selectedChannelSet.has(ch.toLowerCase())
                    return (
                      <button
                        key={ch}
                        type="button"
                        className={`btn btn--sm ${active ? 'btn--primary' : 'btn--ghost'}`}
                        style={{ height: 26, fontSize: 11, padding: '0 8px' }}
                        onClick={() => toggleChannelChip(ch)}
                      >
                        <i
                          style={{
                            width: 6,
                            height: 6,
                            borderRadius: '50%',
                            background: active ? '#000' : channelColor(ch),
                            display: 'inline-block',
                          }}
                        />
                        {ch}
                      </button>
                    )
                  })}
                </div>
              </div>
            )}

            <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr', gap: 10 }}>
              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                <span className="muted">绑定频道列表（每行一个或逗号分隔；支持通配符如 *ASMR* 或 * 兜底）</span>
                <textarea
                  className="field mono"
                  rows={3}
                  style={{ height: 'auto', padding: '8px 10px', fontSize: 12 }}
                  value={profileChannelsText}
                  onChange={(e) => setProfileChannelsText(e.target.value)}
                  placeholder={'频道1\n频道2\n*私密*'}
                />
              </label>

              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                <span className="muted">未整理子目录（可选）</span>
                <input
                  className="field mono"
                  value={profileDraft.pending_dir}
                  onChange={(e) => setProfileDraft({ ...profileDraft, pending_dir: e.target.value })}
                  placeholder="留空继承全局（未整理）"
                />
              </label>
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="submit" className="btn btn--primary btn--sm">
                <Icon name="check-circle" size={13} /> 确认方案
              </button>
            </div>
          </form>
        )}

        <div className="tablecard">
          <table className="tbl">
            <thead>
              <tr>
                <th style={{ width: '16%' }}>PROFILE // 方案</th>
                <th style={{ width: '24%' }}>CHANNELS // 绑定频道</th>
                <th>TARGET ROOT // 目标根目录</th>
                <th style={{ width: '17%' }}>AUDIO RULE</th>
                <th style={{ width: '17%' }}>VIDEO RULE</th>
                <th style={{ width: 136 }}>OP</th>
              </tr>
            </thead>
            <tbody>
              {profiles.length === 0 && (
                <tr>
                  <td colSpan={6} className="empty">
                    [ DEFAULT // 尚未配置分频道方案，所有频道将沿用全局默认设置（sync_root / mp3 / mp4） ]
                  </td>
                </tr>
              )}
              {profiles.map((p, idx) => {
                const aRule = p.audio_rule ? ruleMap.get(p.audio_rule) : undefined
                const vRule = p.video_rule ? ruleMap.get(p.video_rule) : undefined
                return (
                  <tr key={p.id}>
                    <td>
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                        <b>{p.name}</b>
                        <span className="mono faint" style={{ fontSize: 10 }}>#{idx + 1} · {p.id}</span>
                      </div>
                    </td>
                    <td>
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                        {p.channels.length === 0 ? (
                          <span className="faint mono" style={{ fontSize: 11 }}>未绑定频道</span>
                        ) : (
                          p.channels.map((ch) => (
                            <span
                              key={ch}
                              className="mono"
                              style={{
                                fontSize: 11,
                                padding: '1px 6px',
                                border: '1px solid var(--line)',
                                background: 'var(--bg-elevated)',
                              }}
                            >
                              {ch}
                            </span>
                          ))
                        )}
                      </div>
                    </td>
                    <td className="mono" style={{ fontSize: 12, color: p.target_root ? 'var(--accent)' : 'var(--text-muted)' }}>
                      {p.target_root || `继承全局 (${defaultSyncRoot || '未设置'})`}
                    </td>
                    <td style={{ fontSize: 12 }}>
                      {aRule ? (
                        <span>
                          {aRule.name}{' '}
                          <span className="mono faint" style={{ fontSize: 10 }}>[{LAYOUT_LABELS[aRule.layout]}]</span>
                        </span>
                      ) : (
                        <span className="faint">默认（按作者）</span>
                      )}
                    </td>
                    <td style={{ fontSize: 12 }}>
                      {vRule ? (
                        <span>
                          {vRule.name}{' '}
                          <span className="mono faint" style={{ fontSize: 10 }}>[{LAYOUT_LABELS[vRule.layout]}]</span>
                        </span>
                      ) : (
                        <span className="faint">默认（按作者）</span>
                      )}
                    </td>
                    <td>
                      <div style={{ display: 'inline-flex', gap: 4 }}>
                        <button
                          type="button"
                          className="btn btn--ghost btn--sm"
                          style={{ height: 26, padding: '0 6px' }}
                          disabled={idx === 0}
                          title="上移优先级"
                          onClick={() => moveProfile(idx, -1)}
                        >
                          ↑
                        </button>
                        <button
                          type="button"
                          className="btn btn--ghost btn--sm"
                          style={{ height: 26, padding: '0 6px' }}
                          disabled={idx === profiles.length - 1}
                          title="下移优先级"
                          onClick={() => moveProfile(idx, 1)}
                        >
                          ↓
                        </button>
                        <button
                          type="button"
                          className="btn btn--ghost btn--sm"
                          style={{ height: 26, padding: '0 7px' }}
                          onClick={() => startEditProfile(idx)}
                        >
                          <Icon name="edit" size={12} />
                        </button>
                        <button
                          type="button"
                          className="btn btn--ghost btn--sm"
                          style={{ height: 26, padding: '0 7px', color: 'var(--danger)' }}
                          onClick={() => removeProfile(idx)}
                        >
                          <Icon name="trash" size={12} />
                        </button>
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
