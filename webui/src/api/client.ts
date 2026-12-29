/** 与 Flask 后端通信的 API 客户端（相对路径，开发时由 Vite 代理） */
import type {
  AnalyticsResponse,
  AppSettings,
  ArchiveExtractResult,
  AuthStatus,
  AutoOrganizeRunResult,
  BackupActionResult,
  BulkUpdateOrganizeEntriesPayload,
  BulkUpdateOrganizeEntriesResult,
  ChannelMutationResult,
  ChannelsResponse,
  CreateDownloadTaskPayload,
  CreateDownloadTaskResult,
  DownloadHistoryResponse,
  DownloadItem,
  DownloadStatus,
  DownloadSummary,
  ExecuteResult,
  ExecuteStatusResponse,
  FingerprintsResponse,
  LogsResponse,
  MediaServerTestResult,
  MeTubeAddPayload,
  MeTubeAddResult,
  MeTubeTestResult,
  NavCounts,
  NotifyTestResult,
  OrganizeBackupsResponse,
  OrganizeHistoryResponse,
  OrganizePlan,
  OrganizeRuleMutationResult,
  OrganizeRules,
  OrganizeRuleType,
  PeachCategory,
  PeachInboxConflictPolicy,
  PeachInboxDraft,
  PeachInboxDraftPayload,
  PeachInboxExecuteResponse,
  PeachInboxGroupsResponse,
  PeachInboxItemsResponse,
  PeachInboxPreviewItemsResponse,
  PeachInboxPreviewResponse,
  PeachInboxView,
  PeachLibraryBatchesResponse,
  PeachLibraryDraft,
  PeachLibraryDraftPayload,
  PeachLibraryExecutePayload,
  PeachLibraryExecuteResponse,
  PeachLibraryGroupsResponse,
  PeachLibraryItemsResponse,
  PeachLibraryPreset,
  PeachLibraryPreviewItemsResponse,
  PeachLibraryPreviewPayload,
  PeachLibraryPreviewStatusFilter,
  PeachLibraryPreviewSummary,
  PeachLibraryReviewStatus,
  PeachLibraryView,
  PeachMaintenancePayload,
  PeachPreviewItemsResponse,
  PeachStatusPayload,
  PeachStorageProbe,
  PeachTaskSnapshot,
  PeachTaskStarted,
  PeachTrashPayload,
  PeachUndoBatchStatus,
  PeachUndoBlockedDetail,
  PeachUndoResult,
  PeachWorkbench,
  SaveOrganizeProfilesPayload,
  SaveOrganizeProfilesResult,
  SaveSettingsResult,
  StartExecutePayload,
  StartExecuteResult,
  SyncAllChannelsResult,
  TaskActionResult,
  TgAuthActionResult,
  TgAuthStatus,
  UpdateOrganizeEntryPayload,
  UpdateOrganizeEntryResult,
  XLikesActionResult,
  XLikesSyncStatus,
  XLikesTweetsResponse,
} from './types'

/** 统一请求，非 2xx 抛错；遇到登录重定向（HTML）时标记 */
async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    credentials: 'same-origin',
    headers: { Accept: 'application/json', ...(init?.body ? { 'Content-Type': 'application/json' } : {}) },
    ...init,
  })
  const contentType = res.headers.get('content-type') || ''
  if (contentType.includes('text/html')) {
    // 被 @login_required 重定向到了登录页
    throw new AuthRequiredError()
  }
  if (!res.ok) {
    throw new Error(`请求失败 ${res.status}: ${url}`)
  }
  return (await res.json()) as T
}

export class AuthRequiredError extends Error {
  constructor() {
    super('AUTH_REQUIRED')
    this.name = 'AuthRequiredError'
  }
}

export const api = {
  getAuthStatus(): Promise<AuthStatus> {
    return request<AuthStatus>('/auth_status')
  },
  async logout(): Promise<void> {
    await fetch('/logout', { method: 'POST', credentials: 'same-origin' })
  },
  getDownloadList(alreadyDown: boolean): Promise<DownloadItem[]> {
    return request<DownloadItem[]>(`/get_download_list?already_down=${alreadyDown ? 'true' : 'false'}`)
  },
  getSummary(): Promise<DownloadSummary> {
    return request<DownloadSummary>('/get_download_summary')
  },
  getStatus(): Promise<DownloadStatus> {
    return request<DownloadStatus>('/get_download_status')
  },
  getNavCounts(): Promise<NavCounts> {
    return request<NavCounts>('/get_nav_counts')
  },
  getVersion(): Promise<string> {
    return fetch('/get_app_version', { credentials: 'same-origin' }).then((r) => {
      if (!r.ok) throw new Error(`请求失败 ${r.status}`)
      return r.text()
    })
  },
  async setDownloadState(state: 'pause' | 'continue'): Promise<string> {
    const res = await fetch(`/set_download_state?state=${state}`, {
      method: 'POST',
      credentials: 'same-origin',
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) {
      throw new AuthRequiredError()
    }
    if (!res.ok) {
      throw new Error(`请求失败 ${res.status}: /set_download_state`)
    }
    return (await res.text()).trim()
  },
  getOrganizePlan(): Promise<OrganizePlan> {
    return request<OrganizePlan>('/get_organize_plan')
  },
  refreshOrganizePlan(): Promise<OrganizePlan> {
    return request<OrganizePlan>('/refresh_organize_plan', { method: 'POST' })
  },
  executeOrganizePlan(entryIds?: string[]): Promise<ExecuteResult> {
    return request<ExecuteResult>('/execute_organize_plan', {
      method: 'POST',
      body: JSON.stringify(entryIds && entryIds.length ? { entry_ids: entryIds } : {}),
    })
  },
  startExecuteOrganizePlan(payload: StartExecutePayload): Promise<StartExecuteResult> {
    return request<StartExecuteResult>('/execute_organize_plan', {
      method: 'POST',
      body: JSON.stringify({ ...payload, async: true }),
    })
  },
  getOrganizeExecuteStatus(): Promise<ExecuteStatusResponse> {
    return request<ExecuteStatusResponse>('/get_organize_execute_status')
  },
  updateOrganizeEntry(payload: UpdateOrganizeEntryPayload): Promise<UpdateOrganizeEntryResult> {
    return request<UpdateOrganizeEntryResult>('/update_organize_entry', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },
  bulkUpdateOrganizeEntries(payload: BulkUpdateOrganizeEntriesPayload): Promise<BulkUpdateOrganizeEntriesResult> {
    return request<BulkUpdateOrganizeEntriesResult>('/bulk_update_organize_entries', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },
  previewOrganizeUrl(entryId: string): string {
    return `/preview_organize_entry/${encodeURIComponent(entryId)}`
  },
  organizeThumbUrl(entryId: string, slot = 0): string {
    return `/thumbnail_organize_entry/${encodeURIComponent(entryId)}?slot=${slot}`
  },
  getOrganizeRules(): Promise<OrganizeRules> {
    return request<OrganizeRules>('/get_organize_rules')
  },
  saveOrganizeRule(rule_type: OrganizeRuleType, key: string, value: string): Promise<OrganizeRuleMutationResult> {
    return request<OrganizeRuleMutationResult>('/save_organize_rule', {
      method: 'POST',
      body: JSON.stringify({ rule_type, key, value }),
    })
  },
  deleteOrganizeRule(rule_type: OrganizeRuleType, key: string): Promise<OrganizeRuleMutationResult> {
    return request<OrganizeRuleMutationResult>('/delete_organize_rule', {
      method: 'POST',
      body: JSON.stringify({ rule_type, key }),
    })
  },
  async saveOrganizeProfiles(payload: SaveOrganizeProfilesPayload): Promise<SaveOrganizeProfilesResult> {
    const res = await fetch('/save_organize_profiles', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as SaveOrganizeProfilesResult
  },
  getOrganizeBackups(): Promise<OrganizeBackupsResponse> {
    return request<OrganizeBackupsResponse>('/get_organize_backups')
  },
  rollbackOrganizeBackup(batch_id: string): Promise<BackupActionResult> {
    return request<BackupActionResult>('/rollback_organize_backup', {
      method: 'POST',
      body: JSON.stringify({ batch_id }),
    })
  },
  cleanupOrganizeBackups(payload: { batch_id?: string; older_than_days?: number }): Promise<BackupActionResult> {
    return request<BackupActionResult>('/cleanup_organize_backups', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },
  getLogs(params?: { limit?: number; level?: string; q?: string; after_seq?: number }): Promise<LogsResponse> {
    const qs = new URLSearchParams()
    if (params?.limit) qs.set('limit', String(params.limit))
    if (params?.level) qs.set('level', params.level)
    if (params?.q) qs.set('q', params.q)
    if (params?.after_seq) qs.set('after_seq', String(params.after_seq))
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return request<LogsResponse>(`/get_logs${suffix}`)
  },
  clearLogs(): Promise<{ ok: boolean }> {
    return request<{ ok: boolean }>('/clear_logs', { method: 'POST' })
  },
  cancelDownloadTask(chat: string, id: string): Promise<TaskActionResult> {
    return request<TaskActionResult>('/cancel_download_task', {
      method: 'POST',
      body: JSON.stringify({ chat, id }),
    })
  },
  retryDownloadTasks(items: Array<{ chat: string; id: string }>): Promise<TaskActionResult> {
    return request<TaskActionResult>('/retry_download_task', {
      method: 'POST',
      body: JSON.stringify({ items }),
    })
  },
  getSettings(): Promise<AppSettings> {
    return request<AppSettings>('/get_settings')
  },
  saveSettings(payload: Partial<AppSettings>): Promise<SaveSettingsResult> {
    return request<SaveSettingsResult>('/save_settings', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },
  getAnalytics(days = 7): Promise<AnalyticsResponse> {
    return request<AnalyticsResponse>(`/get_analytics?days=${days}`)
  },
  getDownloadHistory(params?: {
    status?: string
    chat?: string
    q?: string
    limit?: number
    offset?: number
  }): Promise<DownloadHistoryResponse> {
    const qs = new URLSearchParams({ type: 'download' })
    if (params?.status && params.status !== 'all') qs.set('status', params.status)
    if (params?.chat && params.chat !== 'all') qs.set('chat', params.chat)
    if (params?.q) qs.set('q', params.q)
    if (params?.limit) qs.set('limit', String(params.limit))
    if (params?.offset) qs.set('offset', String(params.offset))
    return request<DownloadHistoryResponse>(`/get_history?${qs.toString()}`)
  },
  getOrganizeHistory(params?: {
    status?: string
    q?: string
    limit?: number
    offset?: number
  }): Promise<OrganizeHistoryResponse> {
    const qs = new URLSearchParams({ type: 'organize' })
    if (params?.status && params.status !== 'all') qs.set('status', params.status)
    if (params?.q) qs.set('q', params.q)
    if (params?.limit) qs.set('limit', String(params.limit))
    if (params?.offset) qs.set('offset', String(params.offset))
    return request<OrganizeHistoryResponse>(`/get_history?${qs.toString()}`)
  },
  getFingerprints(q = '', limit = 100): Promise<FingerprintsResponse> {
    const qs = new URLSearchParams({ limit: String(limit) })
    if (q) qs.set('q', q)
    return request<FingerprintsResponse>(`/get_fingerprints?${qs.toString()}`)
  },
  deleteFingerprint(file_unique_id: string): Promise<{ ok: boolean; message: string }> {
    return request<{ ok: boolean; message: string }>('/delete_fingerprint', {
      method: 'POST',
      body: JSON.stringify({ file_unique_id }),
    })
  },
  async createDownloadTask(payload: CreateDownloadTaskPayload): Promise<CreateDownloadTaskResult> {
    const res = await fetch('/create_download_task', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as CreateDownloadTaskResult
  },
  async testNotification(notify?: Partial<AppSettings['notify']>): Promise<NotifyTestResult> {
    const res = await fetch('/test_notification', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(notify ? { notify } : {}),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as NotifyTestResult
  },
  async testMediaServer(media_server?: Partial<AppSettings['media_server']>): Promise<MediaServerTestResult> {
    const res = await fetch('/test_media_server', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(media_server ? { media_server } : {}),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as MediaServerTestResult
  },
  async testMeTube(metube?: Partial<AppSettings['metube']>): Promise<MeTubeTestResult> {
    const res = await fetch('/test_metube', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(metube ? { metube } : {}),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as MeTubeTestResult
  },
  async addMeTubeDownload(payload: MeTubeAddPayload): Promise<MeTubeAddResult> {
    const res = await fetch('/metube_add', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as MeTubeAddResult
  },
  async runAutoOrganizeNow(include_cleanup = false): Promise<AutoOrganizeRunResult> {
    const res = await fetch('/run_auto_organize_now', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ include_cleanup }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as AutoOrganizeRunResult
  },
  getChannels(): Promise<ChannelsResponse> {
    return request<ChannelsResponse>('/get_channels')
  },
  async saveChannel(payload: {
    chat_id: string
    original_chat_id?: string
    last_read_message_id: number
    download_filter?: string
    upload_telegram_chat_id?: string
    auto_sync?: boolean
  }): Promise<ChannelMutationResult> {
    const res = await fetch('/save_channel', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as ChannelMutationResult
  },
  async deleteChannel(chat_id: string | number): Promise<ChannelMutationResult> {
    const res = await fetch('/delete_channel', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ chat_id }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as ChannelMutationResult
  },
  async syncChannel(payload: {
    chat_id: string | number
    start_id?: number
    end_id?: number
    download_filter?: string
  }): Promise<CreateDownloadTaskResult> {
    const res = await fetch('/sync_channel', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as CreateDownloadTaskResult
  },
  async syncAllChannels(): Promise<SyncAllChannelsResult> {
    const res = await fetch('/sync_all_channels', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as SyncAllChannelsResult
  },
  async extractArchivesNow(): Promise<ArchiveExtractResult> {
    const res = await fetch('/extract_archives_now', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as ArchiveExtractResult
  },
  getTgAuthStatus(): Promise<TgAuthStatus> {
    return request<TgAuthStatus>('/tg_auth_status')
  },
  async tgAuthSendCode(phone_number: string): Promise<TgAuthActionResult> {
    const res = await fetch('/tg_auth_send_code', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ phone_number }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as TgAuthActionResult
  },
  async tgAuthSignIn(code: string): Promise<TgAuthActionResult> {
    const res = await fetch('/tg_auth_sign_in', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ code }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as TgAuthActionResult
  },
  async tgAuthPassword(password: string): Promise<TgAuthActionResult> {
    const res = await fetch('/tg_auth_password', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ password }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as TgAuthActionResult
  },
  async tgAuthCancel(): Promise<TgAuthActionResult> {
    const res = await fetch('/tg_auth_cancel', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as TgAuthActionResult
  },
  updateOrganizeEntryCategory(entry_id: string, category: PeachCategory): Promise<UpdateOrganizeEntryResult> {
    return request<UpdateOrganizeEntryResult>('/update_organize_entry_category', {
      method: 'POST',
      body: JSON.stringify({ entry_id, category }),
    })
  },
  // ---- Peach 媒体库维护中心 ----
  getPeachWorkbench(): Promise<PeachWorkbench> {
    return request<PeachWorkbench>('/api/peach/workbench')
  },
  markPeachWorkbenchStep(step: 'peach_scrape' | 'peach_refresh'): Promise<{ ok: boolean; external_steps: Record<string, number> }> {
    return request('/api/peach/workbench/step', {
      method: 'POST',
      body: JSON.stringify({ step }),
    })
  },
  getPeachStatus(): Promise<PeachStatusPayload> {
    return request<PeachStatusPayload>('/api/peach/status')
  },
  probePeachStorage(): Promise<PeachStorageProbe> {
    return request<PeachStorageProbe>('/api/peach/storage/probe')
  },
  getPeachTasks(): Promise<{
    active: PeachTaskSnapshot | null
    recent: PeachTaskSnapshot[]
    previews: Record<string, any>
    index: { indexed_files: number; hashed_files: number; cached_nfos: number; roots: Array<Record<string, any>> }
  }> {
    return request('/api/peach/tasks')
  },
  getPeachTask(taskId: string): Promise<PeachTaskSnapshot> {
    return request<PeachTaskSnapshot>(`/api/peach/tasks/${encodeURIComponent(taskId)}`)
  },
  cancelPeachTask(taskId: string): Promise<{ ok: boolean; id: string; status: string }> {
    return request(`/api/peach/tasks/${encodeURIComponent(taskId)}/cancel`, {
      method: 'POST',
      body: JSON.stringify({}),
    })
  },
  getPeachPreviewItems(slot: string, offset = 0, limit = 100, category = ''): Promise<PeachPreviewItemsResponse> {
    const qs = new URLSearchParams({ offset: String(offset), limit: String(limit) })
    if (category) qs.set('category', category)
    return request<PeachPreviewItemsResponse>(`/api/peach/previews/${encodeURIComponent(slot)}/items?${qs.toString()}`)
  },
  getPeachPreviewVideos(category = ''): Promise<{ slot: string; preview_id: string; category: string; stale: boolean; total: number; videos: string[] }> {
    const qs = new URLSearchParams()
    if (category) qs.set('category', category)
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return request(`/api/peach/previews/organize/videos${suffix}`)
  },
  getPeachLatestOrganize(): Promise<{ task_id?: string; result?: Record<string, any> | null }> {
    return request('/api/peach/organize/latest')
  },
  async startPeachAction(
    endpoint: 'organize' | 'cleanup' | 'clean-tags' | 'maintenance',
    payload: Record<string, any>,
  ): Promise<PeachTaskStarted> {
    const res = await fetch(`/api/peach/${endpoint}`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...payload, background: true }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    const data = await res.json()
    if (!res.ok) {
      throw new Error(data?.error || `请求失败 ${res.status}`)
    }
    return data as PeachTaskStarted
  },
  getPeachMaintenance(): Promise<PeachMaintenancePayload> {
    return request<PeachMaintenancePayload>('/api/peach/maintenance')
  },
  getPeachTrash(): Promise<PeachTrashPayload> {
    return request<PeachTrashPayload>('/api/peach/trash')
  },
  async restorePeachTrash(id: string): Promise<{ ok: boolean }> {
    const res = await fetch('/api/peach/restore', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ id }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    const data = await res.json()
    if (!res.ok) throw new Error(data?.error || '恢复失败')
    return data
  },
  getPeachUndoLogs(): Promise<{ logs: string[]; statuses?: Record<string, PeachUndoBatchStatus> }> {
    return request<{ logs: string[]; statuses?: Record<string, PeachUndoBatchStatus> }>('/api/peach/undo-logs')
  },
  async undoPeachLog(log_name: string): Promise<PeachUndoResult> {
    const res = await fetch('/api/peach/undo', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ log_name }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      const fallbackMsg = Array.isArray(data?.errors) && data.errors.length > 0
        ? String(data.errors[0])
        : (data?.error || '回滚失败')
      const err = new Error(fallbackMsg) as Error & {
        status?: number
        blocked_by?: string[]
        blocked_by_details?: PeachUndoBlockedDetail[]
        errors?: string[]
      }
      err.status = res.status
      if (Array.isArray(data?.blocked_by)) err.blocked_by = data.blocked_by
      if (Array.isArray(data?.blocked_by_details)) err.blocked_by_details = data.blocked_by_details
      if (Array.isArray(data?.errors)) err.errors = data.errors
      throw err
    }
    return data as PeachUndoResult
  },
  getPeachRules(): Promise<Record<string, any>> {
    return request<Record<string, any>>('/api/peach/rules')
  },
  async savePeachRules(rules: Record<string, any>): Promise<{ ok: boolean }> {
    const res = await fetch('/api/peach/rules', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(rules),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    const data = await res.json()
    if (!res.ok) throw new Error(data?.error || '保存规则失败')
    return data
  },
  // ---- Peach 待整理工作台（P0-B 手动批量整理） ----
  async scanPeachInbox(force_recheck = false): Promise<PeachTaskStarted> {
    const res = await fetch('/api/peach/inbox/scan', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ background: true, force_recheck }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    const data = await res.json()
    if (!res.ok) throw new Error(data?.error || '启动待整理分组扫描失败')
    return data as PeachTaskStarted
  },
  getPeachInboxGroups(params: {
    view: PeachInboxView
    dir?: string
    status?: string
    sample_seed?: number
  }): Promise<PeachInboxGroupsResponse> {
    const qs = new URLSearchParams({ view: params.view })
    if (params.dir) qs.set('dir', params.dir)
    if (params.status) qs.set('status', params.status)
    if (params.sample_seed) qs.set('sample_seed', String(params.sample_seed))
    return request<PeachInboxGroupsResponse>(`/api/peach/inbox/groups?${qs.toString()}`)
  },
  getPeachInboxItems(params: {
    view: PeachInboxView
    dir?: string
    group_key?: string
    status?: string
    offset?: number
    limit?: number
  }): Promise<PeachInboxItemsResponse> {
    const qs = new URLSearchParams({ view: params.view })
    if (params.dir) qs.set('dir', params.dir)
    if (params.group_key) qs.set('group_key', params.group_key)
    if (params.status) qs.set('status', params.status)
    qs.set('offset', String(params.offset ?? 0))
    qs.set('limit', String(params.limit ?? 50))
    return request<PeachInboxItemsResponse>(`/api/peach/inbox/items?${qs.toString()}`)
  },
  async savePeachInboxDraft(payload: PeachInboxDraftPayload): Promise<{ ok: boolean; undone?: boolean; draft: PeachInboxDraft }> {
    const res = await fetch('/api/peach/inbox/draft', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    const data = await res.json()
    if (!res.ok) {
      const err = new Error(data?.error || '保存草稿失败') as Error & { status?: number }
      err.status = res.status
      throw err
    }
    return data
  },
  async previewPeachInbox(
    view: PeachInboxView,
    conflict_policy: PeachInboxConflictPolicy = 'skip',
    allow_conflicts = false,
  ): Promise<PeachInboxPreviewResponse> {
    const res = await fetch('/api/peach/inbox/preview', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ view, conflict_policy, allow_conflicts }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    const data = await res.json()
    if (!res.ok) throw new Error(data?.error || '生成移动预览失败')
    return data as PeachInboxPreviewResponse
  },
  getPeachInboxPreviewItems(params: {
    preview_id: string
    offset?: number
    limit?: number
    status?: string
  }): Promise<PeachInboxPreviewItemsResponse> {
    const qs = new URLSearchParams()
    qs.set('offset', String(params.offset ?? 0))
    qs.set('limit', String(params.limit ?? 100))
    if (params.status) qs.set('status', params.status)
    return request<PeachInboxPreviewItemsResponse>(
      `/api/peach/inbox/previews/${encodeURIComponent(params.preview_id)}/items?${qs.toString()}`,
    )
  },
  async executePeachInbox(preview_id: string): Promise<PeachInboxExecuteResponse> {
    const res = await fetch('/api/peach/inbox/execute', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ preview_id, background: true, execute: true }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    const data = await res.json()
    if (!res.ok) throw new Error(data?.error || '启动待整理执行失败')
    return data as PeachInboxExecuteResponse
  },
  peachInboxThumbnailUrl(itemId: string, slot = 0): string {
    return `/api/peach/inbox/items/${encodeURIComponent(itemId)}/thumbnail?slot=${slot}`
  },
  peachInboxPreviewUrl(itemId: string): string {
    return `/api/peach/inbox/items/${encodeURIComponent(itemId)}/preview`
  },
  // ---- Peach 库内整理工作台（P0-A 只读复查） ----
  async scanPeachLibrary(force_full = false): Promise<PeachTaskStarted> {
    const res = await fetch('/api/peach/library/scan', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ background: true, force_full }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    const data = await res.json()
    if (!res.ok) throw new Error(data?.error || '启动库内清单扫描失败')
    return data as PeachTaskStarted
  },
  getPeachLibraryBatches(): Promise<PeachLibraryBatchesResponse> {
    return request<PeachLibraryBatchesResponse>('/api/peach/library/batches')
  },
  getPeachLibraryGroups(params: {
    view: PeachLibraryView
    category?: string
    dir?: string
    batch?: string
    review_status?: PeachLibraryReviewStatus
    code_status?: string
    manual?: string
    preset?: PeachLibraryPreset
    sample_seed?: number
    offset?: number
    limit?: number
  }): Promise<PeachLibraryGroupsResponse> {
    const qs = new URLSearchParams({ view: params.view })
    if (params.category) qs.set('category', params.category)
    if (params.dir) qs.set('dir', params.dir)
    if (params.batch) qs.set('batch', params.batch)
    if (params.review_status) qs.set('review_status', params.review_status)
    if (params.code_status) qs.set('code_status', params.code_status)
    if (params.manual) qs.set('manual', params.manual)
    if (params.preset) qs.set('preset', params.preset)
    if (params.sample_seed) qs.set('sample_seed', String(params.sample_seed))
    if (params.offset !== undefined) qs.set('offset', String(params.offset))
    if (params.limit !== undefined) qs.set('limit', String(params.limit))
    return request<PeachLibraryGroupsResponse>(`/api/peach/library/groups?${qs.toString()}`)
  },
  getPeachLibraryItems(params: {
    view?: PeachLibraryView
    category?: string
    dir?: string
    batch?: string
    group_key?: string
    review_status?: PeachLibraryReviewStatus
    code_status?: string
    manual?: string
    preset?: PeachLibraryPreset
    offset?: number
    limit?: number
  }): Promise<PeachLibraryItemsResponse> {
    const qs = new URLSearchParams()
    if (params.view) qs.set('view', params.view)
    if (params.category) qs.set('category', params.category)
    if (params.dir) qs.set('dir', params.dir)
    if (params.batch) qs.set('batch', params.batch)
    if (params.group_key) qs.set('group_key', params.group_key)
    if (params.review_status) qs.set('review_status', params.review_status)
    if (params.code_status) qs.set('code_status', params.code_status)
    if (params.manual) qs.set('manual', params.manual)
    if (params.preset) qs.set('preset', params.preset)
    qs.set('offset', String(params.offset ?? 0))
    qs.set('limit', String(params.limit ?? 50))
    return request<PeachLibraryItemsResponse>(`/api/peach/library/items?${qs.toString()}`)
  },
  async savePeachLibraryDraft(payload: PeachLibraryDraftPayload): Promise<{ ok: boolean; undone?: boolean; draft: PeachLibraryDraft }> {
    const res = await fetch('/api/peach/library/draft', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    const data = await res.json()
    if (!res.ok) {
      const err = new Error(data?.error || '保存库内整理草稿失败') as Error & { status?: number }
      err.status = res.status
      throw err
    }
    return data
  },
  async previewPeachLibrary(payload: PeachLibraryPreviewPayload = {}): Promise<PeachLibraryPreviewSummary> {
    const res = await fetch('/api/peach/library/preview', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      const err = new Error(data?.error || '生成库内移动预览失败') as Error & { status?: number }
      err.status = res.status
      throw err
    }
    return data as PeachLibraryPreviewSummary
  },
  getPeachLibraryPreviewItems(
    previewId: string,
    params?: { offset?: number; limit?: number; status?: PeachLibraryPreviewStatusFilter | string },
  ): Promise<PeachLibraryPreviewItemsResponse> {
    const qs = new URLSearchParams()
    qs.set('offset', String(params?.offset ?? 0))
    qs.set('limit', String(params?.limit ?? 100))
    if (params?.status) qs.set('status', params.status)
    return request<PeachLibraryPreviewItemsResponse>(
      `/api/peach/library/previews/${encodeURIComponent(previewId)}/items?${qs.toString()}`,
    )
  },
  async executePeachLibrary(payload: PeachLibraryExecutePayload): Promise<PeachLibraryExecuteResponse> {
    const res = await fetch('/api/peach/library/execute', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ background: true, ...payload }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      const err = new Error(data?.error || '启动库内整理执行失败') as Error & { status?: number }
      err.status = res.status
      throw err
    }
    return data as PeachLibraryExecuteResponse
  },
  peachLibraryThumbnailUrl(itemId: string, slot = 0): string {
    return `/api/peach/library/items/${encodeURIComponent(itemId)}/thumbnail?slot=${slot}`
  },
  peachLibraryPreviewUrl(itemId: string): string {
    return `/api/peach/library/items/${encodeURIComponent(itemId)}/preview`
  },
  // ---- X 点赞自动下载 ----
  getXLikesStatus(): Promise<XLikesSyncStatus> {
    return request<XLikesSyncStatus>('/api/x_likes/status')
  },
  async startXLikesSync(options: {
    since?: string
    until?: string
    skip_posts?: number
    max_posts?: number
    video_only?: boolean
    fast_stop?: boolean
    scan_first?: boolean
  }): Promise<XLikesActionResult> {
    const res = await fetch('/api/x_likes/sync', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(options),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as XLikesActionResult
  },
  async stopXLikesSync(): Promise<XLikesActionResult> {
    const res = await fetch('/api/x_likes/stop', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as XLikesActionResult
  },
  async saveXLikesCookiesTokens(auth_token: string, ct0: string): Promise<XLikesActionResult> {
    const res = await fetch('/api/x_likes/cookies', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'tokens', auth_token, ct0 }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as XLikesActionResult
  },
  async saveXLikesCookiesTxt(content: string): Promise<XLikesActionResult> {
    const res = await fetch('/api/x_likes/cookies', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'txt', content }),
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as XLikesActionResult
  },
  async clearXLikesCookies(): Promise<XLikesActionResult> {
    const res = await fetch('/api/x_likes/cookies/clear', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as XLikesActionResult
  },
  async testXLikesCookies(): Promise<XLikesActionResult> {
    const res = await fetch('/api/x_likes/cookies/test', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as XLikesActionResult
  },
  async importXLikesArchive(file: File): Promise<XLikesActionResult> {
    const form = new FormData()
    form.append('file', file)
    const res = await fetch('/api/x_likes/archive/import', {
      method: 'POST',
      credentials: 'same-origin',
      body: form,
    })
    const contentType = res.headers.get('content-type') || ''
    if (contentType.includes('text/html')) throw new AuthRequiredError()
    return (await res.json()) as XLikesActionResult
  },
  getXLikesTweets(limit = 50, offset = 0, q = ''): Promise<XLikesTweetsResponse> {
    const qs = new URLSearchParams({ limit: String(limit), offset: String(offset) })
    if (q) qs.set('q', q)
    return request<XLikesTweetsResponse>(`/api/x_likes/tweets?${qs.toString()}`)
  },
  exportXLikesCsvUrl(): string {
    return '/api/x_likes/tweets/export'
  },
}

/** 认证状态探测：优先调用 /auth_status，失败时回退到受保护接口探测 */
export async function probeAuth(): Promise<'authenticated' | 'login_required' | 'open'> {
  try {
    const st = await api.getAuthStatus()
    if (!st.login_required) return 'open'
    return st.authenticated ? 'authenticated' : 'login_required'
  } catch {
    try {
      await request<DownloadSummary>('/get_download_summary')
      return 'authenticated'
    } catch (e) {
      if (e instanceof AuthRequiredError) return 'login_required'
      return 'open'
    }
  }
}
