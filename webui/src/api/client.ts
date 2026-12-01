/** 与 Flask 后端通信的 API 客户端（相对路径，开发时由 Vite 代理） */
import type {
  AppSettings,
  AuthStatus,
  BackupActionResult,
  DownloadItem,
  DownloadStatus,
  DownloadSummary,
  ExecuteResult,
  ExecuteStatusResponse,
  LogsResponse,
  OrganizeBackupsResponse,
  OrganizePlan,
  OrganizeRuleMutationResult,
  OrganizeRules,
  SaveSettingsResult,
  StartExecutePayload,
  StartExecuteResult,
  TaskActionResult,
  UpdateOrganizeEntryPayload,
  UpdateOrganizeEntryResult,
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
  previewOrganizeUrl(entryId: string): string {
    return `/preview_organize_entry/${encodeURIComponent(entryId)}`
  },
  getOrganizeRules(): Promise<OrganizeRules> {
    return request<OrganizeRules>('/get_organize_rules')
  },
  saveOrganizeRule(rule_type: 'author_alias' | 'channel_author', key: string, value: string): Promise<OrganizeRuleMutationResult> {
    return request<OrganizeRuleMutationResult>('/save_organize_rule', {
      method: 'POST',
      body: JSON.stringify({ rule_type, key, value }),
    })
  },
  deleteOrganizeRule(rule_type: 'author_alias' | 'channel_author', key: string): Promise<OrganizeRuleMutationResult> {
    return request<OrganizeRuleMutationResult>('/delete_organize_rule', {
      method: 'POST',
      body: JSON.stringify({ rule_type, key }),
    })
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
