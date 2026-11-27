/** 后端 API 类型定义 */

export type DownloadState = 'queued' | 'retrying' | 'downloading' | 'success' | 'failed' | 'skipped'

export interface DownloadItem {
  chat: string
  chat_title: string
  id: string
  filename: string
  total_size: string
  download_progress: string
  download_speed: string
  save_path: string
  status: DownloadState
  reason: string
  attempt: number
  retry_count: number
  task_id: number
  updated_at: number
}

export interface DownloadSummary {
  total: number
  queued: number
  retrying: number
  downloading: number
  success: number
  failed: number
  skipped: number
}

export interface DownloadStatus {
  download_speed: string
  upload_speed: string
  download_state?: 'pause' | 'continue'
  is_paused?: boolean
}

export interface AuthStatus {
  login_required: boolean
  authenticated: boolean
}

export type OrganizeStatus = 'planned' | 'done' | 'failed' | 'skipped'
export type ConflictPolicy = 'skip' | 'rename' | 'dedupe'

export interface OrganizeEntry {
  id: string
  source: string
  filename: string
  kind: 'audio' | 'video'
  author: string
  confidence: number
  target: string
  action: string
  status: OrganizeStatus
  reason: string
  conflict: boolean
  duplicate?: boolean
  tag_changes: Record<string, string>
  chat_title: string
  channel_folder: string
  backup: string
  message: string
}

export interface OrganizeSummary {
  total: number
  move: number
  conflict: number
  pending: number
  done: number
  failed: number
}

export interface OrganizePlan {
  enabled: boolean
  sync_root: string
  generated_at: number
  warning: string
  summary: OrganizeSummary
  options?: {
    conflict_policy: ConflictPolicy
    fallback_move_on_tag_error: boolean
  }
  known_authors?: string[]
  entries: OrganizeEntry[]
}

export interface ExecuteResult {
  ok: boolean
  message: string
  results: OrganizeEntry[]
  plan: OrganizePlan
}

export interface OrganizeExecuteJob {
  running: boolean
  total: number
  completed: number
  done: number
  failed: number
  skipped: number
  current_file: string
  started_at: number
  finished_at: number
  ok: boolean
  message: string
}

export interface StartExecutePayload {
  entry_ids?: string[]
  conflict_policy?: ConflictPolicy
  fallback_move_on_tag_error?: boolean
  async?: boolean
}

export interface StartExecuteResult {
  ok: boolean
  started: boolean
  message: string
  job: OrganizeExecuteJob
  plan: OrganizePlan
}

export interface ExecuteStatusResponse {
  job: OrganizeExecuteJob
  plan: OrganizePlan
}

export interface UpdateOrganizeEntryPayload {
  entry_id: string
  author: string
  save_alias?: string
  save_channel_rule?: boolean
}

export interface UpdateOrganizeEntryResult {
  ok: boolean
  message: string
  entry: OrganizeEntry | null
  plan: OrganizePlan
}
