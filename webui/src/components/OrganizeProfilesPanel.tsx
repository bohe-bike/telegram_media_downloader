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
  flat: '平铺到目录',
  peach_vault: 'Peach 智能分流',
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
    channels: [],
    target_root: '',
    pending_dir: '',
  }
}

function parseChannelLines(text: string): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const raw of text.split(/[\r\n,，]+/)) {
    const clean = raw.trim()
    if (!clean) continue
    const key = clean.toLowerCase()
    if (!seen.has(key)) {
      seen.add(key)
      out.push(clean)
    }
  }
  return out
}

interface RuleConflict {
  kind: MediaRuleKind
  channel: string
  ruleA: string
  ruleB: string
}

function detectConflicts(rules: MediaRule[]): RuleConflict[] {
  const seen = new Map<string, MediaRule>()
  const conflicts: RuleConflict[] = []
  for (const rule of rules) {
    for (const ch of rule.channels || []) {
      const norm = ch.trim().toLowerCase()
      if (!norm) continue
      const slot = `${rule.kind}:${norm}`
      const prev = seen.get(slot)
      if (prev && prev.id !== rule.id) {
        conflicts.push({
          kind: rule.kind,
          channel: ch,
          ruleA: prev.name || prev.id,
          ruleB: rule.name || rule.id,
        })
      } else {
        seen.set(slot, rule)
      }
    }
  }
  return conflicts
}

function formatRuleTarget(rule: MediaRule, defaultSyncRoot: string): string {
  if (rule.layout === 'skip') return '不整理（跳过）'
  if (rule.layout === 'peach_vault') {
    const root = (rule.target_root || '').trim() || '(Peach 库根目录)'
    const tag = (rule.peach_source_tag || '').trim() || '自动'
    return `${root}/01~04 & 99 [来源:${tag}]`
  }
  const root = (rule.target_root || '').trim() || defaultSyncRoot || '(全局同步库)'
  const sub =
    rule.sub_dir === null
      ? rule.kind === 'audio'
        ? 'mp3'
        : 'mp4'
      : rule.sub_dir
  const base = sub ? `${root}/${sub}` : root
  if (rule.layout === 'by_author') return `${base}/<作者>/`
  if (rule.layout === 'by_channel') return `${base}/<频道>/`
  return `${base}/`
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
  const [ruleChannelsText, setRuleChannelsText] = useState('')
  const [ruleSubDirInherit, setRuleSubDirInherit] = useState(false)

  useEffect(() => {
    setMediaRules(initialRules)
    setProfiles(initialProfiles)
    setDirty(false)
  }, [initialRules, initialProfiles])

  const audioRules = useMemo(() => mediaRules.filter((r) => r.kind === 'audio'), [mediaRules])
  const videoRules = useMemo(() => mediaRules.filter((r) => r.kind === 'video'), [mediaRules])
  const conflicts = useMemo(() => detectConflicts(mediaRules), [mediaRules])

  // 所有已发现频道（含已绑定到规则里的精确频道名）
  const allKnownChannels = useMemo(() => {
    const map = new Map<string, string>()
    for (const ch of availableChannels) {
      const c = ch.trim()
      if (c && !/[*?[]/.test(c)) map.set(c.toLowerCase(), c)
    }
    for (const r of mediaRules) {
      for (const ch of r.channels || []) {
        const c = ch.trim()
        if (c && !/[*?[]/.test(c)) map.set(c.toLowerCase(), c)
      }
    }
    return Array.from(map.values()).sort((a, b) => a.localeCompare(b, 'zh-CN'))
  }, [availableChannels, mediaRules])

  // 每个频道当前归属的音频规则 ID / 视频规则 ID
  const channelAssignment = useMemo(() => {
    const map = new Map<string, { audio?: MediaRule; video?: MediaRule }>()
    for (const rule of mediaRules) {
      for (const ch of rule.channels || []) {
        const key = ch.trim().toLowerCase()
        if (!key) continue
        const cur = map.get(key) || {}
        if (rule.kind === 'audio' && !cur.audio) cur.audio = rule
        if (rule.kind === 'video' && !cur.video) cur.video = rule
        map.set(key, cur)
      }
    }
    return map
  }, [mediaRules])

  const draftSelectedChannels = useMemo(
    () => new Set(parseChannelLines(ruleChannelsText).map((c) => c.toLowerCase())),
    [ruleChannelsText],
  )

  function assignChannelToRule(channel: string, kind: MediaRuleKind, targetRuleId: string) {
    const chKey = channel.trim().toLowerCase()
    setMediaRules((prev) =>
      prev.map((rule) => {
        if (rule.kind !== kind) return rule
        const filtered = (rule.channels || []).filter((c) => c.trim().toLowerCase() !== chKey)
        if (rule.id === targetRuleId) {
          return { ...rule, channels: [...filtered, channel] }
        }
        return filtered.length === (rule.channels || []).length ? rule : { ...rule, channels: filtered }
      }),
    )
    setDirty(true)
  }

  function removeChannelFromRule(ruleId: string, channel: string) {
    const chKey = channel.trim().toLowerCase()
    setMediaRules((prev) =>
      prev.map((rule) => {
        if (rule.id !== ruleId) return rule
        return {
          ...rule,
          channels: (rule.channels || []).filter((c) => c.trim().toLowerCase() !== chKey),
        }
      }),
    )
    setDirty(true)
  }

  function startNewRule(kind: MediaRuleKind, preset?: Partial<MediaRule>) {
    const existing = new Set(mediaRules.map((r) => r.id))
    const base = { ...emptyRule(kind, existing), ...preset }
    if (preset?.id && !existing.has(preset.id)) base.id = preset.id
    setEditingRuleIdx(-1)
    setRuleDraft(base)
    setRuleSubDirInherit(base.sub_dir === null)
    setRuleMarkersText((base.source_markers || []).join(', '))
    setRuleChannelsText((base.channels || []).join('\n'))
  }

  function startEditRule(idx: number) {
    const r = mediaRules[idx]
    setEditingRuleIdx(idx)
    setRuleDraft({
      ...r,
      resolvers: [...(r.resolvers || [])],
      source_markers: [...(r.source_markers || [])],
      channels: [...(r.channels || [])],
      target_root: r.target_root || '',
      pending_dir: r.pending_dir || '',
    })
    setRuleSubDirInherit(r.sub_dir === null)
    setRuleMarkersText((r.source_markers || []).join(', '))
    setRuleChannelsText((r.channels || []).join('\n'))
  }

  function toggleDraftChannelChip(ch: string) {
    const current = parseChannelLines(ruleChannelsText)
    const exists = current.some((c) => c.toLowerCase() === ch.toLowerCase())
    const next = exists
      ? current.filter((c) => c.toLowerCase() !== ch.toLowerCase())
      : [...current, ch]
    setRuleChannelsText(next.join('\n'))
  }

  function commitRule(e: React.FormEvent) {
    e.preventDefault()
    if (!ruleDraft) return
    const cleanName = ruleDraft.name.trim() || ruleDraft.id.trim()
    const cleanId =
      ruleDraft.id.trim().replace(/\s+/g, '_') ||
      makeId(ruleDraft.kind, new Set(mediaRules.map((r) => r.id)))
    const nextChannels = parseChannelLines(ruleChannelsText)
    const nextChannelKeys = new Set(nextChannels.map((c) => c.toLowerCase()))

    const nextRule: MediaRule = {
      ...ruleDraft,
      id: cleanId,
      name: cleanName,
      sub_dir: ruleSubDirInherit
        ? null
        : (ruleDraft.sub_dir ?? '').trim().replace(/^[/\\]+|[/\\]+$/g, ''),
      write_audio_tags: ruleDraft.kind === 'audio' ? ruleDraft.write_audio_tags : null,
      fixed_author: ruleDraft.layout === 'by_author' ? ruleDraft.fixed_author.trim() : '',
      resolvers: ruleDraft.layout === 'by_author' ? ruleDraft.resolvers : [],
      source_markers: ruleMarkersText
        .split(/[\r\n,，]+/)
        .map((s) => s.trim())
        .filter(Boolean),
      channels: nextChannels,
      target_root: (ruleDraft.target_root || '').trim(),
      pending_dir: (ruleDraft.pending_dir || '').trim(),
      peach_source_tag: ruleDraft.layout === 'peach_vault' ? (ruleDraft.peach_source_tag || '').trim() : '',
      peach_clean_names: ruleDraft.layout === 'peach_vault' ? ruleDraft.peach_clean_names !== false : true,
      peach_include_images: ruleDraft.layout === 'peach_vault' ? ruleDraft.peach_include_images !== false : true,
      peach_by_author: ruleDraft.layout === 'peach_vault' ? ruleDraft.peach_by_author !== false : true,
    }

    setMediaRules((prev) => {
      let copy = [...prev]
      let targetIdx = editingRuleIdx
      if (targetIdx === -1 || targetIdx === null) {
        if (copy.some((r) => r.id === nextRule.id)) {
          nextRule.id = makeId(nextRule.id, new Set(copy.map((r) => r.id)))
        }
        copy.push(nextRule)
        targetIdx = copy.length - 1
      } else {
        const oldId = copy[targetIdx]?.id
        copy[targetIdx] = nextRule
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
      // 自动从同类型的其他规则中移除刚移入本规则的频道，避免冲突
      copy = copy.map((r, i) => {
        if (i === targetIdx || r.kind !== nextRule.kind) return r
        const kept = (r.channels || []).filter((c) => !nextChannelKeys.has(c.trim().toLowerCase()))
        return kept.length === (r.channels || []).length ? r : { ...r, channels: kept }
      })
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
      channels: preset.channels || [],
      target_root: preset.target_root || '',
      pending_dir: preset.pending_dir || '',
      peach_source_tag: preset.peach_source_tag ?? '',
      peach_clean_names: preset.peach_clean_names ?? true,
      peach_include_images: preset.peach_include_images ?? true,
      peach_by_author: preset.peach_by_author ?? true,
    }
    setMediaRules((prev) => [...prev, created])
    setDirty(true)
  }

  function removeProfile(idx: number) {
    setProfiles((prev) => prev.filter((_, i) => i !== idx))
    setDirty(true)
  }

  async function handleSaveAll() {
    if (conflicts.length > 0) return
    const ok = await onSave(mediaRules, profiles)
    if (ok) setDirty(false)
  }

  function renderRuleCard(rule: MediaRule, idx: number) {
    const boundChannels = rule.channels || []
    return (
      <div
        key={rule.id}
        style={{
          border: '1px solid var(--line)',
          background: 'var(--bg-elevated)',
          padding: '12px 14px',
          display: 'flex',
          flexDirection: 'column',
          gap: 10,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <span className={`fname__ic ${rule.kind === 'audio' ? 'aud' : 'vid'}`}>
            {rule.kind === 'audio' ? 'AUD' : 'VID'}
          </span>
          <b style={{ fontSize: 13 }}>{rule.name}</b>
          <span
            className="mono"
            style={{
              fontSize: 11,
              padding: '1px 6px',
              border: '1px solid var(--line)',
              color: rule.layout === 'skip' ? 'var(--text-faint)' : 'var(--accent)',
            }}
          >
            {LAYOUT_LABELS[rule.layout] ?? rule.layout}
          </span>
          <span className="mono muted" style={{ fontSize: 11 }}>
            {formatRuleTarget(rule, defaultSyncRoot)}
          </span>
          <span style={{ flex: 1 }} />
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            style={{ height: 26, padding: '0 8px' }}
            onClick={() => startEditRule(idx)}
          >
            <Icon name="edit" size={12} /> 编辑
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

        {/* 规则下直接展示已绑定频道 */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
          <span className="mono faint" style={{ fontSize: 11 }}>
            归属频道 ({boundChannels.length})：
          </span>
          {boundChannels.length === 0 ? (
            <span className="faint" style={{ fontSize: 11 }}>
              暂未放入频道 — 可在上方「频道归属速览」直接下拉分配，或点击右侧编辑
            </span>
          ) : (
            boundChannels.map((ch) => (
              <span
                key={ch}
                className="mono"
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 5,
                  fontSize: 11,
                  padding: '2px 7px',
                  border: '1px solid var(--line)',
                  background: 'var(--bg)',
                }}
              >
                <i
                  style={{
                    width: 6,
                    height: 6,
                    borderRadius: '50%',
                    background: channelColor(ch),
                    display: 'inline-block',
                  }}
                />
                {ch}
                <button
                  type="button"
                  title="从此规则移除"
                  onClick={() => removeChannelFromRule(rule.id, ch)}
                  style={{
                    background: 'none',
                    border: 'none',
                    color: 'var(--text-faint)',
                    cursor: 'pointer',
                    padding: 0,
                    lineHeight: 1,
                    fontSize: 12,
                  }}
                >
                  ×
                </button>
              </span>
            ))
          )}
        </div>
      </div>
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
      {/* 顶部保存条 */}
      <div className="card" style={{ padding: '14px 18px', display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
          <span className="hud-kicker">按规则直接归类频道</span>
          <span className="muted" style={{ fontSize: 12 }}>
            只需建几条音频/视频规则，再把频道直接放进对应规则即可。同一个频道可以同时放入一条「音频规则」和一条「视频规则」，同类型规则不可重复绑定。
          </span>
        </div>
        <span style={{ flex: 1 }} />
        {conflicts.length > 0 && (
          <span className="badge badge--failed">
            <i className="dot" />存在 {conflicts.length} 处同类型冲突
          </span>
        )}
        {dirty && conflicts.length === 0 && (
          <span className="badge badge--conflict">
            <i className="dot" />有未保存更改
          </span>
        )}
        <button
          type="button"
          className="btn btn--primary btn--sm"
          disabled={busy || !dirty || conflicts.length > 0}
          onClick={handleSaveAll}
        >
          <Icon name="check-circle" size={14} /> 保存规则并刷新计划
        </button>
      </div>

      {/* 冲突提示 */}
      {conflicts.length > 0 && (
        <div className="alert alert--err">
          {conflicts.map((c, i) => (
            <div key={i}>
              冲突：频道「{c.channel}」同时配置在两条{c.kind === 'audio' ? '音频' : '视频'}规则中（{c.ruleA} / {c.ruleB}）
            </div>
          ))}
        </div>
      )}

      {/* ==================== SECTION 1: 频道归属速览（一屏搞定所有频道） ==================== */}
      {allKnownChannels.length > 0 && mediaRules.length > 0 && (
        <div className="card" style={{ padding: '16px 20px', display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <span className="hud-kicker">频道归属速览（{allKnownChannels.length}）</span>
            <span className="muted" style={{ fontSize: 12 }}>
              每个频道可分别指定一条「音频规则」和一条「视频规则」，切换自动去重无冲突
            </span>
          </div>
          <div className="tablecard">
            <table className="tbl">
              <thead>
                <tr>
                  <th>频道</th>
                  <th style={{ width: '32%' }}>音频规则</th>
                  <th style={{ width: '32%' }}>视频规则</th>
                </tr>
              </thead>
              <tbody>
                {allKnownChannels.map((ch) => {
                  const assigned = channelAssignment.get(ch.toLowerCase()) || {}
                  return (
                    <tr key={ch}>
                      <td>
                        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
                          <i
                            style={{
                              width: 7,
                              height: 7,
                              borderRadius: '50%',
                              background: channelColor(ch),
                              display: 'inline-block',
                              flexShrink: 0,
                            }}
                          />
                          <span style={{ fontWeight: 500 }}>{ch}</span>
                        </div>
                      </td>
                      <td>
                        <select
                          className="field"
                          style={{ height: 30, fontSize: 12 }}
                          value={assigned.audio?.id || ''}
                          onChange={(e) => assignChannelToRule(ch, 'audio', e.target.value)}
                        >
                          <option value="">默认（全局 sync_root / mp3）</option>
                          {audioRules.map((r) => (
                            <option key={r.id} value={r.id}>
                              {r.name} [{LAYOUT_LABELS[r.layout]}]
                            </option>
                          ))}
                        </select>
                      </td>
                      <td>
                        <select
                          className="field"
                          style={{ height: 30, fontSize: 12 }}
                          value={assigned.video?.id || ''}
                          onChange={(e) => assignChannelToRule(ch, 'video', e.target.value)}
                        >
                          <option value="">默认（全局 sync_root / mp4）</option>
                          {videoRules.map((r) => (
                            <option key={r.id} value={r.id}>
                              {r.name} [{LAYOUT_LABELS[r.layout]}]
                            </option>
                          ))}
                        </select>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* ==================== SECTION 2: 规则列表（音频 / 视频） ==================== */}
      <div className="card" style={{ padding: '18px 20px', display: 'flex', flexDirection: 'column', gap: 14 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span className="hud-kicker">
            整理规则（{mediaRules.length}）
          </span>
          <span style={{ flex: 1 }} />
          <button type="button" className="btn btn--sm" disabled={busy} onClick={() => startNewRule('audio')}>
            <Icon name="plus" size={13} /> 新建音频规则
          </button>
          <button type="button" className="btn btn--primary btn--sm" disabled={busy} onClick={() => startNewRule('video')}>
            <Icon name="plus" size={13} /> 新建视频规则
          </button>
        </div>

        {/* 一键快捷预设 */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <span className="mono faint" style={{ fontSize: 11 }}>一键添加常用规则：</span>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            style={{ height: 26, fontSize: 11 }}
            onClick={() =>
              quickAddPreset({
                idHint: 'asmr_audio',
                name: 'ASMR 音频',
                kind: 'audio',
                layout: 'by_author',
                sub_dir: 'mp3',
                resolvers: [],
                write_audio_tags: true,
                fixed_author: '',
                source_markers: [],
                channels: [],
                target_root: defaultSyncRoot || '',
                pending_dir: '',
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
                name: 'ASMR 视频',
                kind: 'video',
                layout: 'by_author',
                sub_dir: 'mp4',
                resolvers: [],
                write_audio_tags: null,
                fixed_author: '',
                source_markers: [],
                channels: [],
                target_root: defaultSyncRoot || '',
                pending_dir: '',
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
                name: '私密视频（按频道）',
                kind: 'video',
                layout: 'by_channel',
                sub_dir: '',
                resolvers: [],
                write_audio_tags: null,
                fixed_author: '',
                source_markers: [],
                channels: [],
                target_root: '',
                pending_dir: '',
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
                name: '私密视频（平铺）',
                kind: 'video',
                layout: 'flat',
                sub_dir: '',
                resolvers: [],
                write_audio_tags: null,
                fixed_author: '',
                source_markers: [],
                channels: [],
                target_root: '',
                pending_dir: '',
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
                idHint: 'private_video_author',
                name: '私密视频（按角色/作者）',
                kind: 'video',
                layout: 'by_author',
                sub_dir: '',
                resolvers: [],
                write_audio_tags: null,
                fixed_author: '',
                source_markers: [],
                channels: [],
                target_root: '',
                pending_dir: '',
              })
            }
          >
            + 私密视频（按角色/作者）
          </button>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            style={{ height: 26, fontSize: 11 }}
            onClick={() =>
              quickAddPreset({
                idHint: 'peach_tg_video',
                name: 'Peach 直通（TG 视频/图集）',
                kind: 'video',
                layout: 'peach_vault',
                sub_dir: '',
                resolvers: [],
                write_audio_tags: null,
                fixed_author: '',
                source_markers: [],
                channels: [],
                target_root: '/data/PeachVault',
                pending_dir: '',
                peach_source_tag: 'tg',
                peach_clean_names: true,
                peach_include_images: true,
                peach_by_author: true,
              })
            }
          >
            + Peach 直通（TG 智能分流）
          </button>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            style={{ height: 26, fontSize: 11 }}
            onClick={() =>
              quickAddPreset({
                idHint: 'peach_x_video',
                name: 'Peach 直通（X 点赞）',
                kind: 'video',
                layout: 'peach_vault',
                sub_dir: '',
                resolvers: [],
                write_audio_tags: null,
                fixed_author: '',
                source_markers: [],
                channels: ['x-likes'],
                target_root: '/data/PeachVault',
                pending_dir: '',
                peach_source_tag: 'x',
                peach_clean_names: true,
                peach_include_images: true,
                peach_by_author: true,
              })
            }
          >
            + Peach 直通（X 点赞）
          </button>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            style={{ height: 26, fontSize: 11 }}
            onClick={() =>
              quickAddPreset({
                idHint: 'skip_audio',
                name: '跳过音频',
                kind: 'audio',
                layout: 'skip',
                sub_dir: null,
                resolvers: [],
                write_audio_tags: false,
                fixed_author: '',
                source_markers: [],
                channels: [],
                target_root: '',
                pending_dir: '',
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
                {editingRuleIdx === -1 ? '新建' : '编辑'}{ruleDraft.kind === 'audio' ? '音频规则' : '视频规则'}
              </span>
              <span style={{ flex: 1 }} />
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                onClick={() => {
                  setRuleDraft(null)
                  setEditingRuleIdx(null)
                }}
              >
                <Icon name="x" size={13} /> 取消
              </button>
            </div>

            {/* 核心 4 项：名称、类型、目标根目录、归档布局 */}
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 10 }}>
              <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                <span className="muted">规则名称</span>
                <input
                  className="field"
                  value={ruleDraft.name}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, name: e.target.value })}
                  placeholder="如：ASMR 视频 / 私密视频"
                  required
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
                <span className="muted">归档方式</span>
                <select
                  className="field"
                  value={ruleDraft.layout}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, layout: e.target.value as MediaRuleLayout })}
                >
                  <option value="by_author">按作者分目录（子目录/作者/文件）</option>
                  <option value="by_channel">按频道分目录（子目录/频道/文件）</option>
                  <option value="flat">平铺目录（直接放进目标目录）</option>
                  <option value="peach_vault">Peach 智能分流（直通 01~04 & 99，同卷硬链接秒移）</option>
                  <option value="skip">跳过不整理</option>
                </select>
              </label>

              {ruleDraft.layout !== 'skip' && (
                <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                  <span className="muted">目标根目录</span>
                  <input
                    className="field mono"
                    value={ruleDraft.target_root || ''}
                    onChange={(e) => setRuleDraft({ ...ruleDraft, target_root: e.target.value })}
                    placeholder={
                      ruleDraft.layout === 'peach_vault'
                        ? '如：/data/PeachVault'
                        : defaultSyncRoot
                          ? `留空继承全局：${defaultSyncRoot}`
                          : '如：/data/asmr'
                    }
                  />
                </label>
              )}
            </div>

            {ruleDraft.layout === 'peach_vault' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10, padding: '10px 12px', border: '1px solid var(--line)', borderRadius: 8, background: 'var(--surface)' }}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 10 }}>
                  <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                    <span className="muted">Peach 来源标签（决定 02_素人_社媒 子目录与自动打标）</span>
                    <select
                      className="field"
                      value={ruleDraft.peach_source_tag || ''}
                      onChange={(e) => setRuleDraft({ ...ruleDraft, peach_source_tag: e.target.value })}
                    >
                      <option value="tg">TG (02_素人_社媒/tg)</option>
                      <option value="x">X / Twitter (02_素人_社媒/x)</option>
                      <option value="youtube">YouTube / MeTube (02_素人_社媒/youtube)</option>
                      <option value="">自动判断（无明确线索进 04_待整理_Inbox）</option>
                    </select>
                  </label>
                </div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 16, fontSize: 12 }}>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={ruleDraft.peach_clean_names !== false}
                      onChange={(e) => setRuleDraft({ ...ruleDraft, peach_clean_names: e.target.checked })}
                    />
                    清理广告前缀与多余空格
                  </label>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={ruleDraft.peach_include_images !== false}
                      onChange={(e) => setRuleDraft({ ...ruleDraft, peach_include_images: e.target.checked })}
                    />
                    独立图片自动剥离到 99_图片_图集（视频配套封面随视频移动）
                  </label>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={ruleDraft.peach_by_author !== false}
                      onChange={(e) => setRuleDraft({ ...ruleDraft, peach_by_author: e.target.checked })}
                    />
                    按频道 / @作者建子目录（关闭则平铺）
                  </label>
                </div>
              </div>
            )}

            {ruleDraft.layout !== 'skip' && ruleDraft.layout !== 'peach_vault' && (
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
                    placeholder={ruleSubDirInherit ? '继承全局默认子目录' : '留空表示直接放目标根目录（如私密视频）'}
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
              </div>
            )}

            {/* 放入此规则的频道 */}
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              <span className="muted" style={{ fontSize: 12 }}>
                放入此规则的频道（点击即可选入；若该频道已在同类型其他规则下，保存时会自动移入本规则）
              </span>
              {allKnownChannels.length > 0 && (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                  {allKnownChannels.map((ch) => {
                    const active = draftSelectedChannels.has(ch.toLowerCase())
                    const assigned = channelAssignment.get(ch.toLowerCase())
                    const sameKindOwner =
                      ruleDraft.kind === 'audio' ? assigned?.audio : assigned?.video
                    const otherRule =
                      sameKindOwner && sameKindOwner.id !== ruleDraft.id ? sameKindOwner : undefined
                    return (
                      <button
                        key={ch}
                        type="button"
                        className={`btn btn--sm ${active ? 'btn--primary' : 'btn--ghost'}`}
                        style={{ height: 26, fontSize: 11, padding: '0 8px' }}
                        title={otherRule ? `当前在「${otherRule.name}」，选中后将移入本规则` : ch}
                        onClick={() => toggleDraftChannelChip(ch)}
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
                        {!active && otherRule && (
                          <span className="faint" style={{ fontSize: 10 }}>
                            ({otherRule.name})
                          </span>
                        )}
                      </button>
                    )
                  })}
                </div>
              )}
              <textarea
                className="field mono"
                rows={2}
                style={{ height: 'auto', padding: '8px 10px', fontSize: 12 }}
                value={ruleChannelsText}
                onChange={(e) => setRuleChannelsText(e.target.value)}
                placeholder={'也可手动输入频道名或通配符（每行一个，如 *ASMR* 或 * 兜底）'}
              />
            </div>

            {/* 高级选项默认折叠 */}
            <details style={{ fontSize: 12 }}>
              <summary className="muted" style={{ cursor: 'pointer', userSelect: 'none' }}>
                高级选项（规则 ID、未整理目录、固定作者、识别链、干扰词）
              </summary>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginTop: 10 }}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 10 }}>
                  <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                    <span className="muted">规则 ID（YAML 标识）</span>
                    <input
                      className="field mono"
                      value={ruleDraft.id}
                      onChange={(e) => setRuleDraft({ ...ruleDraft, id: e.target.value })}
                    />
                  </label>
                  <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                    <span className="muted">未整理子目录（可选）</span>
                    <input
                      className="field mono"
                      value={ruleDraft.pending_dir || ''}
                      onChange={(e) => setRuleDraft({ ...ruleDraft, pending_dir: e.target.value })}
                      placeholder="留空继承全局（未整理）"
                    />
                  </label>
                  {ruleDraft.layout === 'by_author' && (
                    <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                      <span className="muted">固定作者（可选，填写后跳过自动识别）</span>
                      <input
                        className="field"
                        value={ruleDraft.fixed_author}
                        onChange={(e) => setRuleDraft({ ...ruleDraft, fixed_author: e.target.value })}
                        placeholder="留空则按识别链自动推断"
                      />
                    </label>
                  )}
                </div>

                {ruleDraft.layout === 'by_author' && !ruleDraft.fixed_author.trim() && (
                  <>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                      <span className="muted">作者识别链（全部不勾选 = 默认完整链）：</span>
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
                    <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                      <span className="muted">额外干扰词 / 来源标记（逗号分隔）</span>
                      <input
                        className="field mono"
                        value={ruleMarkersText}
                        onChange={(e) => setRuleMarkersText(e.target.value)}
                        placeholder="如：@某个搬运号, 独家水印"
                      />
                    </label>
                  </>
                )}
              </div>
            </details>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="submit" className="btn btn--primary btn--sm">
                <Icon name="check-circle" size={13} /> 确认规则
              </button>
            </div>
          </form>
        )}

        {/* 规则卡片列表 */}
        {mediaRules.length === 0 ? (
          <div className="empty" style={{ padding: '24px 12px', textAlign: 'center', border: '1px dashed var(--line)' }}>
            [ 暂无整理规则 — 点击上方「+ ASMR 音频 / + ASMR 视频 / + 私密视频」一键创建，然后勾选所属频道即可 ]
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            {mediaRules.map((rule, idx) => renderRuleCard(rule, idx))}
          </div>
        )}
      </div>

      {/* 兼容旧版 channel_profiles（仅当存在旧配置时展示） */}
      {profiles.length > 0 && (
        <details className="card" style={{ padding: '14px 18px' }}>
          <summary className="hud-kicker" style={{ cursor: 'pointer', userSelect: 'none' }}>
            旧版频道方案（{profiles.length}）— 已兼容保留，建议迁移到上方规则直接管理
          </summary>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 12 }}>
            {profiles.map((p, idx) => (
              <div
                key={p.id}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 10,
                  padding: '8px 10px',
                  border: '1px solid var(--line)',
                  fontSize: 12,
                }}
              >
                <b>{p.name}</b>
                <span className="mono muted">{p.channels.join(', ') || '无频道'}</span>
                <span className="mono faint">{p.target_root || defaultSyncRoot}</span>
                <span style={{ flex: 1 }} />
                <button
                  type="button"
                  className="btn btn--ghost btn--sm"
                  style={{ height: 24, color: 'var(--danger)' }}
                  onClick={() => removeProfile(idx)}
                >
                  <Icon name="trash" size={12} /> 删除
                </button>
              </div>
            ))}
          </div>
        </details>
      )}
    </div>
  )
}
