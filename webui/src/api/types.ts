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

export interface DiskStatus {
  ok: boolean
  path: string
  total_bytes: number
  used_bytes: number
  free_bytes: number
  total_gb: number
  free_gb: number
  used_pct: number
  low: boolean
  paused_by_guard: boolean
  min_free_gb: number
  resume_free_gb: number
  error?: string
  checked_at?: number
}

export interface TgAuthSummary {
  connected: boolean
  auth_required: boolean
  error: string
  user_name: string
}

export interface TgAuthStatus extends TgAuthSummary {
  step: 'idle' | 'code_sent' | 'password_required' | 'authenticated'
  phone_masked: string
  code_type: string
  user_id: string
  can_login: boolean
}

export interface TgAuthActionResult {
  ok: boolean
  need_password?: boolean
  restarted_needed?: boolean
  message: string
  status: TgAuthStatus
}

export interface DownloadStatus {
  download_speed: string
  upload_speed: string
  download_state?: 'pause' | 'continue'
  is_paused?: boolean
  disk?: DiskStatus
  tg_auth?: TgAuthSummary
}

export interface AuthStatus {
  login_required: boolean
  authenticated: boolean
}

export type OrganizeStatus = 'planned' | 'done' | 'failed' | 'skipped'
export type ConflictPolicy = 'skip' | 'rename' | 'dedupe'
export type VerifyTargetMode = 'sha256' | 'size'
export type MediaRuleKind = 'audio' | 'video'
export type MediaRuleLayout = 'by_author' | 'by_channel' | 'flat' | 'skip' | 'peach_vault'
export type PeachCategory =
  | '01_可刮削影视'
  | '02_素人_社媒'
  | '03_动漫_3D'
  | '04_待整理_Inbox'
  | '99_图片_图集'
export type MediaRuleResolver =
  | 'pattern'
  | 'tag'
  | 'sidecar'
  | 'filename'
  | 'caption'
  | 'channel_default'
  | 'cluster'

export interface MediaRule {
  id: string
  name: string
  kind: MediaRuleKind
  layout: MediaRuleLayout
  sub_dir: string | null
  resolvers: MediaRuleResolver[]
  write_audio_tags: boolean | null
  fixed_author: string
  source_markers: string[]
  channels?: string[]
  target_root?: string
  pending_dir?: string
  peach_source_tag?: string
  peach_clean_names?: boolean
  peach_include_images?: boolean
  peach_by_author?: boolean
}

export interface ChannelProfile {
  id: string
  name: string
  channels: string[]
  target_root: string
  pending_dir: string
  audio_rule: string
  video_rule: string
}

export interface SaveOrganizeProfilesPayload {
  media_rules: MediaRule[]
  channel_profiles: ChannelProfile[]
}

export interface SaveOrganizeProfilesResult {
  ok: boolean
  persisted?: boolean
  message: string
  rules: OrganizeRules
  plan: OrganizePlan
}

export interface MountHealth {
  ok: boolean
  checked: boolean
  error: string
  warnings: string[]
}

export interface OrganizeEntry {
  id: string
  source: string
  filename: string
  kind: 'audio' | 'video' | 'image'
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
  style_group?: string
  suggested_pattern?: string
  profile_id?: string
  profile_name?: string
  rule_id?: string
  rule_name?: string
  rule_layout?: MediaRuleLayout
  rule_sub_dir?: string | null
  target_root?: string
  write_audio_tags?: boolean
  peach_category?: PeachCategory
  peach_code?: string
  peach_review?: boolean
  peach_source_tag?: string
  peach_companions?: string[]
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
  target_roots?: string[]
  generated_at: number
  warning: string
  mount_health?: MountHealth
  summary: OrganizeSummary
  options?: {
    conflict_policy: ConflictPolicy
    fallback_move_on_tag_error: boolean
    remote_mount_mode?: boolean
    verify_target_mode?: VerifyTargetMode
    ffmpeg_available?: boolean
  }
  known_authors?: string[]
  media_rules?: MediaRule[]
  channel_profiles?: ChannelProfile[]
  available_channels?: string[]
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
  conflict_policy?: ConflictPolicy | 'drop_source'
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

export interface BulkUpdateOrganizeEntriesPayload {
  entry_ids: string[]
  author: string
  save_pattern?: string
  save_channel_rule?: boolean
}

export interface BulkUpdateOrganizeEntriesResult {
  ok: boolean
  message: string
  updated: number
  propagated: number
  plan: OrganizePlan
}

export type OrganizeRuleType = 'author_alias' | 'channel_author' | 'pattern_rule'

export interface OrganizeRules {
  author_aliases: Record<string, string>
  channel_authors: Record<string, string>
  pattern_rules: Record<string, string>
  config_author_aliases: Record<string, string>
  config_channel_authors: Record<string, string>
  config_pattern_rules?: Record<string, string>
  source_markers: string[]
  media_rules?: MediaRule[]
  channel_profiles?: ChannelProfile[]
  available_channels?: string[]
}

export interface OrganizeRuleMutationResult {
  ok: boolean
  message: string
  rules: OrganizeRules
}

export interface BackupManifestItem {
  filename: string
  source: string
  target: string
  backup: string
  author: string
  mode: 'move' | 'dedupe' | string
}

export interface OrganizeBackupBatch {
  batch_id: string
  created_at: number
  file_count: number
  total_bytes: number
  total_size: string
  has_manifest: boolean
  items: BackupManifestItem[]
}

export interface OrganizeBackupsResponse {
  batches: OrganizeBackupBatch[]
  total_bytes: number
  total_size: string
}

export interface BackupActionResult {
  ok: boolean
  message: string
  backups: OrganizeBackupsResponse
}

export interface LogEntry {
  seq: number
  ts: number
  time: string
  level: string
  module: string
  message: string
}

export interface LogsResponse {
  logs: LogEntry[]
  latest_seq: number
}

export interface TaskActionResult {
  ok: boolean
  message: string
  queued?: number
  failed?: number
  cancelled?: boolean
}

export interface SchedulerStatus {
  scheduler_active: boolean
  running: boolean
  last_run_at: number
  last_organize_at: number
  last_cleanup_at: number
  last_ok: boolean
  last_message: string
  last_organized: number
  last_held_for_review: number
  last_cleaned_batches: number
  last_freed_size: string
}

export interface AutoSyncStatus {
  enabled: boolean
  interval_minutes: number
  running: boolean
  last_run_at: number
  next_run_at: number
  last_queued: number
  last_channels: number
  last_message: string
}

export interface DiskGuardSettings {
  enable: boolean
  min_free_gb: number
  resume_free_gb: number
  check_interval_seconds: number
  auto_pause: boolean
  auto_resume: boolean
  status?: DiskStatus
}

export interface ArchiveSettings {
  enable: boolean
  passwords: string[]
  delete_after_extract: boolean
  enqueue_to_organizer: boolean
  max_extract_size_mb: number
  seven_z_available?: boolean
}

export interface ArchiveExtractResult {
  ok: boolean
  processed: number
  succeeded: number
  failed: number
  extracted_media_count: number
  message: string
}

export interface SyncAllChannelsResult {
  ok: boolean
  message: string
  auto_sync_status?: AutoSyncStatus
}

export interface AppSettings {
  version: string
  can_save: boolean
  general: {
    save_path: string
    max_download_task: number
    failed_download_retry_count: number
    failed_download_retry_interval: number
    download_media_timeout: number
    enable_global_dedup: boolean
    auto_sync_enable: boolean
    auto_sync_interval_minutes: number
    auto_sync_status?: AutoSyncStatus
  }
  proxy: {
    enabled: boolean
    scheme: string
    hostname: string
    port: number
  }
  organize: {
    enable: boolean
    sync_root: string
    download_root: string
    extra_scan_dirs: string[]
    cleanup_sidecar_info_json: boolean
    audio_dir: string
    video_dir: string
    pending_dir: string
    backup_dir: string
    write_audio_tags: boolean
    fallback_move_on_tag_error: boolean
    conflict_policy: ConflictPolicy
    remote_mount_mode: boolean
    verify_target_mode: VerifyTargetMode
    mount_sentinel: string
    mount_health?: MountHealth
    auto_learn_aliases: boolean
    scan_library_roots: boolean
    scan_download_root: boolean
    source_markers: string[]
    auto_organize_enable: boolean
    auto_organize_interval_minutes: number
    auto_organize_min_confidence: number
    auto_organize_existing_only: boolean
    auto_backup_cleanup_enable: boolean
    auto_backup_retention_days: number
    media_rules?: MediaRule[]
    channel_profiles?: ChannelProfile[]
    scheduler_status?: SchedulerStatus
  }
  cloud_drive: {
    enable_upload_file: boolean
    upload_adapter: string
    remote_dir: string
  }
  notify: {
    enable: boolean
    webhook_url: string
    bark_url: string
    feishu_webhook: string
    telegram_chat_id: string
    has_telegram_bot_token: boolean
    telegram_bot_token?: string
    on_organize_complete: boolean
    on_mount_blocked: boolean
    on_download_complete: boolean
    on_download_failed: boolean
    on_disk_low: boolean
  }
  media_server: {
    enable: boolean
    refresh_after_organize: boolean
    emby_url: string
    has_emby_api_key: boolean
    emby_api_key?: string
    jellyfin_url: string
    has_jellyfin_api_key: boolean
    jellyfin_api_key?: string
    navidrome_url: string
    navidrome_username: string
    has_navidrome_password: boolean
    navidrome_password?: string
  }
  metube: {
    enable: boolean
    url: string
    default_quality: string
    default_format: string
    default_folder: string
  }
  disk_guard: DiskGuardSettings
  archive: ArchiveSettings
  peach?: PeachSettings
  x_likes?: XLikesSettings
}

export interface PeachSettings {
  enable: boolean
  library_root: string
  external_sources_dir: string
  external_sources: string[]
  data_dir: string
  peach_config_path: string
  peach_db_path: string
  peach_url: string
  peach_token_file: string
  mounts: Record<string, string>
  legacy_sources_dir: string
  legacy_target_dir: string
  auto_organize_minutes: number
  auto_clean_tags_minutes: number
  auto_dislike_seconds: number
  maintenance_hours: number
}

export interface XLikesSettings {
  enable: boolean
  download_dir: string
  data_dir: string
  cookies_file: string
  cookies_from_browser: string
  video_only: boolean
  auto_sync_enable: boolean
  auto_sync_interval_minutes: number
  auto_sync_max_posts: number
  sleep_request_min: number
  sleep_request_max: number
  archive_by_author: boolean
}

export interface PeachProgress {
  stage: string
  directories: number
  files: number
  bytes_read: number
  cache_hits: number
  cancel_requested?: boolean
  planned_files?: number
  skipped_files?: number
  succeeded_files?: number
  failed_files?: number
  total_bytes?: number
  archived_bytes?: number
  copied_bytes?: number
  current_index?: number
  current_name?: string
  current_bytes?: number
  current_total?: number
  move_mode?: string
  fast_moves?: number
  copy_moves?: number
  recent_speed_bps?: number
  eta_seconds?: number | null
  stall_seconds?: number
  stall_state?: string
  speed_mbps?: number
}

export interface PeachTaskSnapshot {
  id: string
  kind?: string
  mode?: string
  execute?: boolean
  status: 'running' | 'completed' | 'failed' | 'cancelled' | 'interrupted' | string
  progress?: PeachProgress
  elapsed?: number
  result?: Record<string, any>
  error?: string
  cancelled?: boolean
  started_at?: number
  finished_at?: number
}

export interface PeachPreviewSummary {
  slot: string
  task_id: string
  preview_id: string
  scope_key: string
  options: Record<string, any>
  created_at: number
  stale: boolean
  result: Record<string, any>
}

export interface PeachSyncStatus {
  checked_at: number | null
  pending: number
  skipped: number
  ready: number
  error: boolean
}

export interface PeachWorkbench {
  active_task: PeachTaskSnapshot | null
  latest_batch: {
    preview: PeachPreviewSummary | null
    last_execute: PeachTaskSnapshot | null
    undo_count: number
    latest_undo: string | null
  }
  next_step: {
    id: string
    title: string
    detail: string
    target_page: string
    action_label: string
    external_step: string | null
  }
  external_steps: Record<string, number>
  daily: {
    sync: PeachSyncStatus
    interval: number
    configured: boolean
    trash_count: number
    earliest_expiry: number | null
    maintenance: PeachPreviewSummary | null
  }
  index: {
    indexed_files: number
    hashed_files: number
    cached_nfos: number
    roots: Array<Record<string, any>>
  }
  journal: Record<string, number>
}

export interface PeachStatusPayload {
  sources: string[]
  source_items: Array<{ name: string; path: string }>
  target: string
  auto_organize_minutes: number
  auto_clean_tags_minutes: number
  recent_logs: string[]
  active_task: PeachTaskSnapshot | null
}

export interface PeachStorageProbe {
  sources_dir: string
  target_dir: string
  same_device: boolean
  archive_fast: boolean
  archive_error: string
  undo_fast: boolean
  undo_error: string
  sources_dev?: string
  target_dev?: string
}

export interface PeachPreviewItemsResponse {
  slot: string
  preview_id?: string
  category?: string
  total: number
  offset: number
  limit: number
  stale?: boolean
  created_at?: number
  items: Array<Record<string, any>>
}

export interface PeachTrashItem {
  id: string
  original: string
  created: number
  disliked: number | boolean
}

export interface PeachTrashPayload {
  items: PeachTrashItem[]
  retention: number
  grace: number
  interval: number
  sync: PeachSyncStatus
  configured: boolean
}

export interface PeachMaintenanceSource {
  root: string
  online: boolean
  total: number
  missing: number
  personal: number
  unknown: number
}

export interface PeachMaintenancePayload {
  configured: boolean
  hours: number
  url: string
  latest: {
    created_at: number
    summary: {
      created_at: number
      sources: PeachMaintenanceSource[]
      unmapped: number
      vanished: number
      offline: number
      missing: number
      personal: number
      unknown: number
    }
  } | null
  cache: {
    status: string
    files?: number
    bytes?: number
  }
}

export interface PeachTaskStarted {
  task_id: string
  reused?: boolean
}

export type PeachUndoBatchLifecycle =
  | 'running'
  | 'ready'
  | 'undoing'
  | 'waiting_retry'
  | 'needs_review'
  | 'completed'

export interface PeachUndoBatchStatus {
  status?: PeachUndoBatchLifecycle | string
  completed?: boolean
  origin?: string
  restored?: number
  failed?: number
  restored_rows?: string[]
  missing_rows?: string[]
  needs_review_rows?: string[]
  undone_at?: number | null
}

export interface PeachUndoBlockedDetail {
  batch_name: string
  origin?: string
  count: number
  sample_paths?: string[]
}

export interface PeachUndoResult {
  restored: number
  failed: number
  status?: PeachUndoBatchLifecycle | string
  batch_running?: boolean
  already_undone?: boolean
  blocked_by?: string[]
  blocked_by_details?: PeachUndoBlockedDetail[]
  library_refreshed?: boolean
  library_needs_rescan?: boolean
  errors: string[]
}

export interface XLikesCookieStatus {
  exists: boolean
  path: string
  size: number
  updated_at: number
  has_auth_token: boolean
  has_ct0: boolean
  browser_mode: string
  source: string
  ready: boolean
}

export interface XLikesArchiveStats {
  path: string
  exists: boolean
  count: number
  size_bytes: number
}

export interface XLikesGalleryDlInfo {
  available: boolean
  version: string
  command: string[]
}

export interface XLikesSyncStatus {
  running: boolean
  phase: string
  posts_found: number
  expected: number
  done: number
  skipped: number
  failed: number
  current_file: string
  logs: string[]
  started_at: number
  finished_at: number
  ok: boolean
  message: string
  cookies: XLikesCookieStatus
  archive: XLikesArchiveStats
  gallery_dl: XLikesGalleryDlInfo
  scheduler?: Record<string, any>
}

export interface XLikesTweetItem {
  tweet_id: string
  author: string
  nick: string
  date: string
  content: string
  favorite_count: number
  retweet_count: number
  view_count: number
  url: string
  filename?: string
  file_path?: string
}

export interface XLikesTweetsResponse {
  total: number
  offset: number
  limit: number
  items: XLikesTweetItem[]
}

export interface XLikesActionResult {
  ok: boolean
  message: string
  started?: boolean
  status?: XLikesSyncStatus
  cookies?: XLikesCookieStatus
  archive?: XLikesArchiveStats
  imported?: number
  skipped?: number
  total?: number
}

export interface MeTubeTestResult {
  ok: boolean
  message: string
  queue?: number
}

export interface MeTubeAddPayload {
  urls: string[]
  quality?: string
  format?: string
  folder?: string
}

export interface MeTubeAddResult {
  ok: boolean
  queued: number
  errors: string[]
  message: string
}

export interface MediaServerTestResult {
  ok: boolean
  triggered: number
  targets: string[]
  errors: string[]
  message: string
}

export interface AutoOrganizeRunResult {
  ok: boolean
  message: string
  organized: number
  held_for_review: number
  cleaned_batches: number
  freed_size: string
  status: SchedulerStatus
}

export interface ChannelSubscription {
  chat_id: number | string
  chat_id_str: string
  last_read_message_id: number
  download_filter: string
  upload_telegram_chat_id: string
  auto_sync: boolean
  ids_to_retry_count: number
  finish_task: number
  total_task: number
}

export interface ChannelsResponse {
  channels: ChannelSubscription[]
  total: number
  can_sync: boolean
  can_sync_all: boolean
  auto_sync_status?: AutoSyncStatus
}

export interface NavCounts {
  results: number
  organize: number
  channels: number
}

export interface ChannelMutationResult extends ChannelsResponse {
  ok: boolean
  persisted?: boolean
  message: string
}

export interface CreateDownloadTaskPayload {
  mode: 'links' | 'range'
  links?: string[]
  target?: string
  start_id?: number
  end_id?: number
  limit?: number
  download_filter?: string
}

export interface CreateDownloadTaskResult {
  ok: boolean
  message: string
  meta?: Record<string, unknown>
}

export interface NotifyTestResult {
  ok: boolean
  sent: number
  errors: string[]
  message: string
}

export interface SaveSettingsResult {
  ok: boolean
  persisted?: boolean
  message: string
  settings: AppSettings
}

export interface AnalyticsDay {
  date: string
  label: string
  success: number
  failed: number
  duplicate: number
  bytes: number
  organized: number
}

export interface AnalyticsTopChannel {
  chat_id: string
  chat_title: string
  count: number
  bytes: number
  size_fmt: string
}

export interface AnalyticsResponse {
  totals: {
    total_downloads: number
    success: number
    failed: number
    skipped: number
    dedup_saved_count: number
    dedup_saved_bytes: number
    dedup_saved_fmt: string
    total_bytes: number
    total_size_fmt: string
    organized_done: number
    unique_fingerprints: number
  }
  daily: AnalyticsDay[]
  top_channels: AnalyticsTopChannel[]
}

export interface DownloadHistoryItem {
  id: number
  chat_id: string
  chat_title: string
  message_id: number
  filename: string
  save_path: string
  media_type: string
  file_size: number
  file_size_fmt: string
  file_unique_id: string
  status: string
  reason: string
  attempt: number
  retry_count: number
  created_at: number
}

export interface DownloadHistoryResponse {
  items: DownloadHistoryItem[]
  total: number
  channels: Array<{ chat_id: string; chat_title: string }>
}

export interface OrganizeHistoryItem {
  id: number
  batch_id: string
  filename: string
  kind: string
  author: string
  channel_folder: string
  source: string
  target: string
  status: string
  message: string
  file_size: number
  file_size_fmt: string
  created_at: number
}

export interface OrganizeHistoryResponse {
  items: OrganizeHistoryItem[]
  total: number
}

export interface FingerprintItem {
  file_unique_id: string
  sha256: string
  file_size: number
  file_size_fmt: string
  filename: string
  save_path: string
  chat_id: string
  chat_title: string
  message_id: number
  first_seen_at: number
}

export interface FingerprintsResponse {
  items: FingerprintItem[]
  total: number
}

export type PeachInboxView = 'dir' | 'account' | 'collection' | 'actor' | 'loose'
export type PeachInboxTargetMode = 'keep_collection' | 'split_by_account' | 'direct'

export interface PeachInboxTargetChoice {
  category: string
  mode: PeachInboxTargetMode | ''
  source: string
  subcategory: string
  folder_name: string
  confirmed?: boolean
  manual_code?: string
  confirm_no_code?: boolean
}

export interface PeachInboxDraft {
  version: number
  revision?: number
  selected_groups: string[]
  selected_items?: string[]
  excluded_items: string[]
  deferred_items: string[]
  item_overrides: Record<string, PeachInboxTargetChoice>
  target_choice: PeachInboxTargetChoice
  needs_target_confirm?: boolean
  can_undo?: boolean
  updated_at?: number
}

export interface PeachInboxDraftPayload {
  version?: number
  action?: 'undo' | 'select_group'
  group_key?: string
  selected?: boolean
  dir_filter?: string
  status_filter?: string
  view?: PeachInboxView
  selected_groups?: string[]
  selected_items?: string[]
  excluded_items?: string[]
  deferred_items?: string[]
  item_overrides?: Record<string, PeachInboxTargetChoice | null>
  target_choice?: PeachInboxTargetChoice
}

export interface PeachInboxDirNode {
  key: string
  label: string
  count: number
  is_loose: boolean
}

export interface PeachInboxGroup {
  group_key: string
  label: string
  reason: string
  video_count: number
  selectable_count?: number
  total_video_count?: number
  cross_dir_count?: number
  companion_count: number
  conflict_count: number
  deferred_count: number
  excluded_count: number
  selected_count?: number
  partial_selected?: boolean
  selected: boolean
  dirs: string[]
  nicknames: string[]
  top_tags: string[]
  suggested_category: string
  notes: string[]
  sample_ids: string[]
}

export interface PeachInboxGroupsResponse {
  version: number
  updated_at: number
  view: PeachInboxView
  dir_filter: string
  status_filter: string
  stats: Record<string, any>
  counts: {
    total: number
    pending: number
    selected: number
    conflict: number
    deferred: number
    loose: number
    excluded: number
    override: number
  }
  dir_tree: PeachInboxDirNode[]
  groups: PeachInboxGroup[]
  draft: PeachInboxDraft
  unknown_platform_dir: string
  needs_rescan?: boolean
}

export interface PeachInboxItem {
  item_id: string
  group_key: string
  group_label: string
  rel_path: string
  parent_rel: string
  filename: string
  size: number
  companions: string[]
  shared_companions: string[]
  accounts: string[]
  platform_hint: string
  account_notes: string[]
  actors: string[]
  nfo: {
    title: string
    actors: string[]
    tags: string[]
    num: string
    error: string
  }
  classifier_category: string
  classifier_reason: string
  detected_code: string
  source_hint: Record<string, any>
  conflict_reason: string
  is_conflict: boolean
  is_loose: boolean
  selected: boolean
  excluded: boolean
  deferred: boolean
  override?: PeachInboxTargetChoice | null
}

export interface PeachInboxItemsResponse {
  version: number
  total: number
  offset: number
  limit: number
  items: PeachInboxItem[]
}

export type PeachInboxConflictPolicy = 'skip' | 'rename'

export interface PeachInboxPreviewItem {
  item_id: string
  src_rel: string
  dst_rel: string
  reason: string
  companions: string[]
  shared_companions: string[]
  is_conflict: boolean
  conflict_reason: string
  move_mode: string
  status?: 'PLANNED' | 'SKIPPED' | 'REVIEW' | string
  size_bytes?: number
  total_bytes?: number
  renamed?: boolean
  override_applied?: boolean
}

export interface PeachInboxPreviewResponse {
  version: number
  draft_revision?: number
  preview_id: string
  plan_digest?: string
  view: PeachInboxView
  conflict_policy?: PeachInboxConflictPolicy
  allow_conflicts?: boolean
  video_count: number
  total_items?: number
  page_size?: number
  planned_video_count?: number
  skipped_video_count?: number
  companion_count: number
  conflict_count: number
  excluded_count: number
  deferred_count: number
  fast_videos?: number
  copy_videos?: number
  copy_files?: number
  copy_bytes?: number
  read_only: boolean
  execution_enabled: boolean
  notice: string
  items: PeachInboxPreviewItem[]
  truncated: boolean
}

export interface PeachInboxPreviewItemsResponse {
  preview_id: string
  found: boolean
  status: string
  total: number
  offset: number
  limit: number
  stale?: boolean
  created_at?: number
  items: PeachInboxPreviewItem[]
}

export interface PeachInboxExecuteResponse {
  task_id?: string
  reused?: boolean
  already_executed?: boolean
  status?: string
  result?: Record<string, any>
  error?: string
}

// ---- Peach 库内整理工作台（P0-A 只读复查与防误选） ----
export type PeachLibraryView = 'dir' | 'batch' | 'account' | 'collection' | 'actor' | 'loose'
export type PeachLibraryBatchOrigin = 'inbox' | 'library' | 'inbox_legacy' | 'code_review' | 'unknown'
export type PeachLibraryCodeStatus = 'reliable' | 'manual' | 'none' | 'conflict'
export type PeachLibraryReviewStatus =
  | ''
  | 'pending'
  | 'keep'
  | 'defer'
  | 'suspicious_01'
  | 'conflict'
  | 'selected'
  | 'excluded'
export type PeachLibraryDecision = '' | 'keep' | 'defer'
export type PeachLibraryPreset = '' | 'review_01'

export interface PeachLibraryBatch {
  batch_name: string
  origin: PeachLibraryBatchOrigin
  origin_label: string
  status: string
  created_at: number | string | null
  total_videos: number
  verified_count: number
  in_01_count: number
  in_01_no_code_manual_count: number
  reverted_count: number
  moved_later_count: number
  replaced_count: number
  missing_count: number
  incomplete_count: number
  has_later_changes: boolean
  later_batches: string[]
  csv_has_identity: boolean
}

export interface PeachLibraryBatchesResponse {
  version: number
  updated_at: number
  batches: PeachLibraryBatch[]
  total: number
  read_only: boolean
}

export interface PeachLibraryDirNode {
  key: string
  label: string
  category: string
  count: number
  is_loose: boolean
}

export interface PeachLibrarySourceBatch {
  batch_name: string
  origin: PeachLibraryBatchOrigin
  origin_label: string
  status: string
  orig_path: string
  original_rel: string
  in_04: boolean
}

export interface PeachLibraryClues {
  filename?: string | string[]
  dir?: string | string[]
  nfo?: string | string[]
  caption?: string | string[]
  history?: string | string[]
  platform_candidate?: string
}

export interface PeachLibraryDraft {
  version: number
  revision?: number
  selected_items: string[]
  excluded_items: string[]
  item_overrides: Record<string, PeachInboxTargetChoice>
  target_choice: PeachInboxTargetChoice
  needs_target_confirm?: boolean
  can_undo?: boolean
  updated_at?: number
}

export interface PeachLibraryDraftPayload {
  version?: number
  revision?: number
  action?:
    | 'undo'
    | 'select_group'
    | 'select_page'
    | 'select_filtered'
    | 'clear_selection'
    | 'clear_hidden_selection'
    | 'clear_target'
    | 'set_decision'
  group_key?: string
  selected?: boolean
  item_ids?: string[]
  decision?: PeachLibraryDecision
  note?: string
  category?: string
  dir_filter?: string
  batch_filter?: string
  review_status?: PeachLibraryReviewStatus
  code_status?: PeachLibraryCodeStatus | ''
  manual?: string
  preset?: PeachLibraryPreset
  view?: PeachLibraryView
  selected_items?: string[]
  excluded_items?: string[]
  item_overrides?: Record<string, PeachInboxTargetChoice | null>
  target_choice?: PeachInboxTargetChoice
}

export interface PeachLibraryGroup {
  group_key: string
  label: string
  reason: string
  category_counts: Record<string, number>
  video_count: number
  selectable_count: number
  total_video_count: number
  companion_count: number
  conflict_count: number
  suspicious_01_count: number
  deferred_count: number
  kept_count: number
  excluded_count: number
  selected_count: number
  partial_selected: boolean
  selected: boolean
  dirs: string[]
  top_tags: string[]
  platform_candidates: string[]
  clues_summary: string[]
  sample_ids: string[]
  notes: string[]
}

export interface PeachLibraryCounts {
  total: number
  in_01: number
  in_02: number
  in_03: number
  suspicious_01: number
  manual_other_01: number
  unverified_01: number
  conflict: number
  selected: number
  hidden_selected: number
  excluded: number
  deferred: number
  kept: number
  pending: number
}

export interface PeachLibraryGroupsResponse {
  version: number
  updated_at: number
  view: PeachLibraryView
  category: string
  dir_filter: string
  batch_filter: string
  review_status: PeachLibraryReviewStatus
  code_status: string
  manual: string
  preset: PeachLibraryPreset
  stats: Record<string, any>
  counts: PeachLibraryCounts
  dir_tree: PeachLibraryDirNode[]
  batches: PeachLibraryBatch[]
  total_groups: number
  offset: number
  limit: number
  groups: PeachLibraryGroup[]
  draft: PeachLibraryDraft
  read_only: boolean
  execution_enabled: boolean
}

export interface PeachLibraryItem {
  item_id: string
  category: string
  rel_path: string
  parent_rel: string
  filename: string
  size: number
  companions: string[]
  shared_companions: string[]
  accounts: string[]
  platform_hint: string
  account_notes: string[]
  actors: string[]
  nfo: {
    title?: string
    actors?: string[]
    tags?: string[]
    num?: string
    error?: string
  } | null
  collection: string
  is_loose: boolean
  detected_code: string
  code_status: PeachLibraryCodeStatus
  manual_override: boolean
  original_path: string
  source_tag: string
  channel_folder: string
  source_name: string
  extra_hint: string
  clues: PeachLibraryClues
  conflict_reason: string
  is_conflict: boolean
  source_batches: PeachLibrarySourceBatch[]
  from_inbox: boolean
  is_suspicious_01: boolean
  review_decision: PeachLibraryDecision
  review_note: string
  selected: boolean
  excluded: boolean
  override?: PeachInboxTargetChoice | null
}

export interface PeachLibraryItemsResponse {
  version: number
  total: number
  offset: number
  limit: number
  items: PeachLibraryItem[]
}

// ---- Peach 库内整理工作台（P0-B 预览与执行） ----
export type PeachLibraryPreviewStatusFilter =
  | ''
  | 'planned'
  | 'conflict'
  | 'renamed'
  | 'copy'
  | 'skipped'
  | 'noop'

export interface PeachLibraryPreviewSample {
  item_id: string
  src_rel: string
  dst_rel: string
  renamed: boolean
  move_mode: 'fast' | 'copy'
}

export interface PeachLibraryPreviewTargetGroup {
  category: string
  target_dir: string
  count: number
  companion_count: number
  copy_videos: number
  copy_bytes: number
  samples: PeachLibraryPreviewSample[]
}

export interface PeachLibraryPreviewRow {
  item_id: string
  src_rel: string
  dst_rel: string
  reason: string
  companions: string[]
  shared_companions: string[]
  is_conflict: boolean
  conflict_reason: string
  move_mode: 'fast' | 'copy'
  status: 'PLANNED' | 'REVIEW' | 'SKIPPED' | 'NOOP'
  size_bytes: number
  total_bytes: number
  renamed: boolean
  override_applied: boolean
  category?: string
  src_category?: string
}

export interface PeachLibraryPreviewPayload {
  view?: PeachLibraryView
  conflict_policy?: PeachInboxConflictPolicy
  allow_conflicts?: boolean
  exclude_copy?: boolean
  version?: number
  revision?: number
}

export interface PeachLibraryPreviewSummary {
  preview_id: string
  plan_digest: string
  version: number
  draft_revision: number
  view: PeachLibraryView
  conflict_policy: PeachInboxConflictPolicy
  allow_conflicts: boolean
  exclude_copy: boolean
  video_count: number
  total_items: number
  page_size: number
  planned_video_count: number
  skipped_video_count: number
  noop_video_count: number
  conflict_count: number
  review_video_count?: number
  missing_code_01_count: number
  companion_count: number
  excluded_count: number
  kept_count: number
  deferred_count: number
  fast_videos: number
  copy_videos: number
  copy_files: number
  copy_bytes: number
  category_counts: Record<string, number>
  target_groups: PeachLibraryPreviewTargetGroup[]
  source_batches: string[]
  requires_scope_confirm: boolean
  scope_confirm_reason: string
  read_only: boolean
  execution_enabled: boolean
  notice: string
  items: PeachLibraryPreviewRow[]
  truncated: boolean
  needs_target_confirm?: boolean
  target_choice?: PeachInboxTargetChoice
}

export interface PeachLibraryPreviewItemsResponse {
  preview_id: string
  found: boolean
  status: string
  total: number
  offset: number
  limit: number
  created_at?: number
  stale?: boolean
  items: PeachLibraryPreviewRow[]
}

export interface PeachLibraryExecutePayload {
  preview_id: string
  confirm_scope?: boolean
  background?: boolean
}

export interface PeachLibraryExecuteResponse {
  task_id?: string
  reused?: boolean
  already_executed?: boolean
  status?: string
  result?: Record<string, any>
  error?: string
}
