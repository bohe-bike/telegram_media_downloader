<h1 align="center">Telegram Media Downloader (MEDIA.FETCH)</h1>

<p align="center">
  End-to-end Telegram media downloading, cross-channel deduplication, intelligent library organization, and NAS/media-server automation.
</p>

<p align="center">
  <a href="https://github.com/bohe-bike/telegram_media_downloader/actions/workflows/dockerhub-publish.yml"><img alt="Docker Hub Publish" src="https://github.com/bohe-bike/telegram_media_downloader/actions/workflows/dockerhub-publish.yml/badge.svg"></a>
  <a href="https://github.com/bohe-bike/telegram_media_downloader/blob/master/LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-blue.svg"></a>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white">
  <img alt="Web UI" src="https://img.shields.io/badge/Web%20UI-React%20%2B%20Vite%20%2B%20TS-61DAFB?logo=react&logoColor=black">
</p>

<p align="center">
  <a href="./README_CN.md">简体中文</a> ·
  <a href="#key-features">Key Features</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#nas--clouddrive2-cd2-adaptation">NAS / CD2 Adaptation</a> ·
  <a href="#telegram-bot-commands">Bot Commands</a> ·
  <a href="./TG_PRIVATE_PROTECTED_DOWNLOAD_CN.md">Private / Protected Chats (CN)</a>
</p>

---

## Overview

**Telegram Media Downloader (`MEDIA.FETCH`)** is a self-hosted Telegram media archiving and automation suite built for personal media libraries and NAS deployments. Alongside high-concurrency multi-channel downloads and Telegram Bot control, it features a completely rebuilt **React + TypeScript + Vite Web Console**, a **SQLite-backed history & cross-channel deduplication store**, a **post-download media organizer** (with multi-signal author identification, audio tag unification, built-in preview playback, backup/rollback, and conservative scheduled auto-organizing), **CloudDrive2 (CD2) remote-mount protection**, **Emby / Jellyfin / Navidrome auto-refresh**, and **multi-channel notifications**.

> Originally forked from [tangyoha/telegram_media_downloader](https://github.com/tangyoha/telegram_media_downloader), this repository has been substantially redesigned and expanded with a modern SPA console, persistent deduplication, automated library organization, and NAS-oriented operational tooling.

---

## Key Features

### 1. Modern Web Console (`MEDIA.FETCH`)

Served by the built-in Flask backend at `http://<host>:5000` (automatically redirecting to `/app/`), featuring `NIGHT` (dark) and `LAB` (light) themes plus optional AES-128-CBC encrypted password authentication (`web_login_secret`):

| # | Page | Capabilities |
| --- | --- | --- |
| `01` | **Active Dashboard** | Live download speed & per-task progress, global pause/resume, single-task cancellation, channel filtering, **Web-side New Download Task dialog** (Telegram message links, channel range scan, or **MeTube / YouTube** URL dispatch), and **SQLite-backed analytics** (lifetime totals, dedup savings, 7-day trend chart, Top channels) |
| `02` | **Results & Archive** | 4 views: current-session completed items (with single/batch retry), SQLite persistent download history (filter by status, channel, keyword with pagination), SQLite organize audit log, and global deduplication fingerprint manager (search & remove fingerprints to allow re-download) |
| `03` | **Organize Plan** | 3 views: **Plan Review & Execution** (table & **video/cover thumbnail review wall** via `ffmpeg`, multi-select bulk author assignment, built-in **HTTP Range audio/video preview dock**, conflict policy selector, async background execution progress bar), **Rules Manager** (`author_aliases`, `channel_authors`, and regex `pattern_rules`), and **Backups Manager** (batch inspection, disk usage, one-click rollback, manual/age-based cleanup) |
| `04` | **Channel Subscriptions** | Visual CRUD for `config.yaml` channel entries (`chat_id` / `@username` / `t.me` link / `me`, `last_read_message_id` cursor, `download_filter`, `upload_telegram_chat_id`, per-channel `auto_sync`), plus **immediate single-channel scan** and **Sync All** |
| `05` | **Live Logs Terminal** | Real-time Server-Sent Events (`/stream_logs`) console backed by a 1000-entry ring buffer with cursor-aware auto-reconnect, level filters (`ALL` / `INFO` / `SUCCESS` / `WARNING` / `ERROR`), keyword search, pause/resume, and clear |
| `06` | **System Settings** | Online editor that persists directly to `config.yaml`: download concurrency/timeout/retry, global dedup, **scheduled channel auto-sync**, **local disk watermark guard**, **archive auto-extraction (password book + scan now)**, organizer / extra scan dirs & CD2 remote-mount settings, scheduled auto-organize & backup cleanup, **MeTube bridge**, multi-channel notifications, and media server refresh |

### 2. High-Concurrency Downloading, Filtering & Resilience

- **Supported Media Types**: `audio`, `video`, `photo`, `document`, `voice`, `video_note`, `animation`, plus optional plain-text message saving (`enable_download_txt`).
- **Expression-Based Filtering**: Filter messages per channel or per task with `download_filter` expressions using `media_type`, `file_size`, `message_date`, `file_name`, `caption`, `media_duration`, `file_extension`, `sender_id`, `topic_id`, and more.
- **Flexible Folder & Filename Templates**: Combine `file_path_prefix` (`chat_title`, `media_datetime`, `media_type`) and `file_name_prefix` (`message_id`, `file_name`, `caption`).
- **Fault Tolerance**: Configurable per-file hard timeout (`download_media_timeout`), downloaded file-size verification, same-run automatic retries (`failed_download_retry_count` / `failed_download_retry_interval`), persistent `data.yaml` retry queue, plus Web UI cancellation and single/batch retry.
- **Private & Protected Chats**: Download from joined private groups/channels via user session and archive forward-restricted content using Bot `/forward` (download-then-reupload).
- **Optional Cloud Drive Upload**: Upload finished files via `rclone` or `aligo`, with optional zip-before-upload and delete-after-upload.

### 3. SQLite Persistent History & Cross-Channel Global Deduplication

- Persists download history, deduplication fingerprints, and organize audit logs in `log/history.db` (SQLite WAL mode: `download_history`, `media_fingerprints`, `organize_history`).
- **Pre-Download Global Dedup (`enable_global_dedup: true`)**: Matches Telegram's `file_unique_id` across all channels and skips already-archived media before downloading.
- **Organize-Time Content Dedup**: Uses `SHA-256` digests to detect identical content across channels or renamed files, supporting automatic duplicate cleanup under `conflict_policy: dedupe`.
- Any fingerprint can be inspected and removed from the Web Console (**Results -> Dedup Fingerprints**) if you ever want to re-download a file.

### 4. Intelligent Post-Download Media Organizer

When `organize.enable` and `organize.sync_root` are configured, audio (`mp3`, `m4a`, `flac`, `aac`, `mp4a`, `wav`, `ogg`, `opus`) and video (`mp4`, `mkv`, `mov`, `webm`, `m4v`) files are safely organized into a structured library:

```text
<sync_root>/
├── mp3/<author>/<audio_file>
├── mp4/<author>/<video_file>
└── 未整理/<unconfirmed_files>
```

- **Plan First, Never Guess**: Scans download folders and unclassified library roots into a reviewable plan (`log/organize_plan.json`). Files whose author cannot be confirmed go to `pending_dir` (`未整理`) rather than being guessed.
- **Multi-Level Author Recognition**:
  - Reads audio `Artist` / `AlbumArtist` / `Album` tags after stripping configurable `source_markers`;
  - Parses video & untagged filenames (brackets, prefixes, shared prefixes per channel folder), saved Telegram message captions (`CV:`, `Author:`, `#tag`), and **yt-dlp sidecar `.info.json` files** (optionally auto-cleaned via `cleanup_sidecar_info_json`);
  - Supports automatic alias learning from existing author folders (`auto_learn_aliases`) plus persistent `author_aliases`, `channel_authors`, and regex `pattern_rules` (`log/organize_rules.json`).
- **Thumbnail Review Wall & Bulk Assignment**: Switch the Organize Plan page into a visual thumbnail review wall (extracting 3 video keyframes via bundled `ffmpeg` with concurrency throttling & cache eviction, plus embedded audio covers), bulk-assign authors, and save reusable regex pattern rules in one click.
- **Multi-Source Scanning**: Configure `extra_scan_dirs` to automatically ingest external download folders such as MeTube alongside Telegram downloads.
- **Audio Tag Unification**: Unifies `Artist` / `AlbumArtist` / `Album` tags via `mutagen` for `mp3`, `m4a`, `flac`, and `mp4a` (`aac`, `wav`, `ogg`, `opus` are moved cleanly without tag edits), with optional fallback-move on tag errors (`fallback_move_on_tag_error`).
- **Conflict Policies**: `skip` (default, never overwrite), `rename` (append numeric suffix), or `dedupe` (remove duplicate source when contents match).
- **Backup, Verification & Rollback**: Every move backs up the source into a timestamped batch manifest, verifies integrity (`sha256` or `size`), and automatically restores the source on any failure. Completed batches can be rolled back or pruned from the Web Console.
- **Scheduled Conservative Maintenance**: Optional background scheduler (`auto_organize_enable`) automatically organizes only high-confidence entries (default threshold `0.95`, optionally restricted to already-existing author folders), holding uncertain items for manual review, and optionally prunes expired backups (`auto_backup_cleanup_enable`).

### 5. NAS + CloudDrive2 (CD2) Adaptation

Built for NAS setups mounting cloud storage via CloudDrive2 / FUSE / SMB:

- **Remote Mount Mode (`remote_mount_mode: true`)**: Skips heavy remote full-file tag-learning scans and switches post-move verification from full `sha256` re-reads to lightweight `size` verification.
- **Mount-Drop Protection (`mount_sentinel`)**: Verifies `sync_root` and an optional sentinel file/directory before any write; if a mount drop is detected, writes are blocked immediately to avoid filling local NAS storage and a `mount_blocked` alert is dispatched.
- **Local Backup Warning**: Warns if `backup_dir` resides inside `sync_root` so backups stay on local storage (e.g., `/app/downloads/.organize_backup`) instead of triggering double cloud uploads.

### 6. Media Server Auto-Refresh & YouTube / MeTube Bridge

- **Media Server Auto-Refresh**: Automatically triggers library scans in the background after organize execution completes (or on demand from Web Settings) for **Emby**, **Jellyfin** (`POST /Library/Refresh`), and **Navidrome / Subsonic** (`GET /rest/startScan` with salted MD5 token auth).
- **YouTube / MeTube (`yt-dlp`) Bridge**: Dispatch YouTube and external video/audio URLs straight to a self-hosted MeTube instance from the Web Console's New Task dialog (with quality, format, and folder options). Pair with `organize.extra_scan_dirs` and `.info.json` metadata parsing to unify external downloads into the same organizer pipeline.
- **LAN Proxy Bypass**: Requests to loopback, private LAN IPs, `.local` hosts, and single-label Docker service hostnames (e.g., `http://emby:8096`, `http://metube:8081`) automatically bypass container-level `http_proxy` / `https_proxy`.

### 7. Unattended Automation: Auto-Sync, Disk Guard & Archive Extraction

- **Scheduled Channel Auto-Sync (`auto_sync_enable`)**: Periodically performs incremental scans across subscribed channels every 5–1440 minutes (with per-channel `auto_sync` opt-in/out), chaining cleanly with high-confidence auto-organizing and media server refreshes for 24/7 hands-off archiving.
- **Local Disk Watermark Guard (`disk_guard`)**: Monitors free space on the download disk with hysteresis thresholds — automatically pauses downloads and sends a `disk_low` alert when below `min_free_gb`, and auto-resumes once space recovers to `resume_free_gb` (never overriding a manual pause).
- **Archive Auto-Extraction (`archive`)**: Extracts `zip`, `tar`, `tar.gz`, `tgz`, plus `7z`, `rar`, and AES-encrypted archives (via bundled `7zip` in Docker); includes ZipSlip path-traversal protection, multi-part archive handling, a configurable password book, automatic organizer handoff preserving channel & caption metadata, and optional post-extract archive deletion.

### 8. Multi-Channel Notifications & Alerts

Supports simultaneous delivery and one-click testing across:

- **Generic Webhook** (JSON POST with `source`, `event`, `level`, `title`, `body`, `timestamp`)
- **Bark** (iOS push)
- **Feishu (Lark) Bot Webhook**
- **Telegram Bot Push**

Configurable per event: `on_download_complete`, `on_download_failed`, `on_organize_complete`, `on_mount_blocked`, and `on_disk_low` (with a 10-minute alert cooldown).

---

## Quick Start

### Option 1: Docker Compose (Recommended)

The repository includes a 3-stage [Dockerfile](./Dockerfile) (Node 22 for React Web UI build + Python 3.11 Alpine runtime + bundled `rclone`, `ffmpeg`, and `7zip`) and a NAS/CD2-ready [docker-compose.yaml](./docker-compose.yaml).

1. **Clone the repository and prepare persistence directories**

```bash
git clone https://github.com/bohe-bike/telegram_media_downloader.git
cd telegram_media_downloader
mkdir -p downloads log sessions temp
```

2. **Edit `config.yaml`**

Configure at least `api_id` and `api_hash`, plus optional `bot_token`, `chat`, `web_login_secret`, or `proxy` (see [Configuration](#configuration)).

3. **First-time interactive Telegram login**

```bash
docker compose build
docker compose run --rm telegram_media_downloader
```

Enter your phone number and Telegram login code (and 2FA password if enabled). Once logged in and the session is saved under `./sessions`, press `Ctrl + C`.

4. **Start in the background**

```bash
docker compose up -d
```

Open `http://<your-host>:5000` in your browser to access the **MEDIA.FETCH Web Console**.

---

### Option 2: Run from Source

**Requirements**:
- Python `3.10+` (tested with `3.11`)
- Node.js `20+` (only required if rebuilding the frontend; prebuilt assets are served from `module/static/app`)

```bash
git clone https://github.com/bohe-bike/telegram_media_downloader.git
cd telegram_media_downloader

# 1. Install Python dependencies
pip install -r requirements.txt

# 2. (Optional) Rebuild the React Web Console
cd webui && npm ci && npm run build && cd ..

# 3. Configure config.yaml and run
python media_downloader.py
```

Open `http://127.0.0.1:5000` (set `web_host: 0.0.0.0` in `config.yaml` for LAN/remote access).

---

## Configuration

### Obtaining Telegram API Keys & Chat IDs

1. **API Credentials**: Visit [https://my.telegram.org/apps](https://my.telegram.org/apps), sign in, and register an app to get your `api_id` and `api_hash`.
2. **Chat IDs**:
   - Use `'me'` for Saved Messages;
   - Use `'@username'` or numeric ID for public chats/channels;
   - For private channels/supergroups, use [@username_to_id_bot](https://t.me/username_to_id_bot) or take the numeric chat segment from `https://t.me/c/<id>/<msg_id>` and prefix it with `-100` (e.g., `-1001234567890`).

### Annotated `config.yaml` Reference

> Tip: Channel subscriptions, download concurrency/retries, global dedup, organizer & CD2 settings, notifications, and media server credentials can also be configured visually from the Web Console (**Channels** & **Settings** pages), which writes changes straight back to `config.yaml`.

```yaml
# === Telegram Credentials ===
api_id: 12345678
api_hash: your_api_hash
bot_token: ""                             # Optional: enables Telegram Bot commands
allowed_user_ids:
  - "me"

# === Channel Subscriptions (also manageable in Web UI) ===
chat:
  - chat_id: -1001234567890
    last_read_message_id: 0
    download_filter: "media_type == 'audio' or media_type == 'video'"
    # upload_telegram_chat_id: -1009876543210

# === Media Types & Formats ===
media_types:
  - audio
  - video
  - photo
  - document
  - voice
  - video_note
  - animation
file_formats:
  audio: [all]
  document: [all]
  video: [all]

# === Storage Paths & Naming ===
save_path: ./downloads
file_path_prefix:
  - chat_title
  - media_datetime
file_name_prefix:
  - message_id
  - file_name
file_name_prefix_split: " - "
date_format: "%Y_%m"
enable_download_txt: false

# === Concurrency, Retries, Timeouts & Global Dedup ===
max_download_task: 5
download_media_timeout: 3600              # Hard timeout per file (seconds); 0 disables
run_until_all_task_finish_timeout: 0      # Bot mode idle timeout (seconds); 0 keeps running
failed_download_retry_count: 2            # Extra same-run retries after failure
failed_download_retry_interval: 30        # Seconds before requeuing a failed task
enable_global_dedup: true                 # Cross-channel SQLite file_unique_id dedup
auto_sync_enable: false                   # Enable periodic incremental channel auto-sync
auto_sync_interval_minutes: 60            # Auto-sync interval (5 ~ 1440 minutes)

# === Web Console ===
web_host: 0.0.0.0
web_port: 5000
web_login_secret: ""                      # Leave empty to disable login prompt
hide_file_name: false
language: EN                              # EN / ZH / RU / UA
log_level: INFO

# === Proxy (Optional: socks4 / socks5 / http) ===
# proxy:
#   scheme: socks5
#   hostname: 127.0.0.1
#   port: 7890
#   username: ""
#   password: ""

# === Post-Download Media Organizer (disabled by default) ===
organize:
  enable: false
  sync_root: "/CloudNAS/115/ASMR"         # Media library root
  download_root: ""                       # Defaults to save_path when empty
  extra_scan_dirs: []                     # Additional folders to scan (e.g., MeTube downloads)
  cleanup_sidecar_info_json: true         # Auto-remove yt-dlp .info.json after moving media
  audio_dir: mp3
  video_dir: mp4
  pending_dir: 未整理
  backup_dir: "/app/downloads/.organize_backup"
  plan_file: log/organize_plan.json
  write_audio_tags: true                  # Unify Artist/AlbumArtist/Album for mp3/m4a/flac/mp4a
  fallback_move_on_tag_error: false
  conflict_policy: skip                   # skip / rename / dedupe
  auto_learn_aliases: true
  scan_library_roots: true
  scan_download_root: true
  source_markers:
    - TG@Jingluoasmr
    - ASMR圖書館
  # author_aliases:
  #   AliasName: CanonicalAuthor
  # channel_authors:
  #   ChannelFolderName: CanonicalAuthor
  # pattern_rules:
  #   "^ASMR": CanonicalAuthor

  # --- Per-Channel Multi-Rule Routing (optional; also configurable in Web UI -> Organize -> Profiles) ---
  # media_rules:                          # Reusable audio/video rule library
  #   - id: asmr_audio
  #     name: ASMR Audio (by author + tags)
  #     kind: audio                       # audio / video
  #     layout: by_author                 # by_author / by_channel / flat / skip
  #     sub_dir: mp3                      # "" for target root; omit to inherit audio_dir/video_dir
  #     write_audio_tags: true            # Audio only; omit to inherit global write_audio_tags
  #   - id: private_video
  #     name: Private Video (by channel)
  #     kind: video
  #     layout: by_channel
  #     sub_dir: ""
  #   - id: skip_audio
  #     name: Skip Audio
  #     kind: audio
  #     layout: skip
  # channel_profiles:                     # Bind channels to target_root + audio/video rules (exact beats wildcard)
  #   - id: profile_asmr
  #     name: ASMR Channels
  #     channels: ["ASMR_Channel_1", "ASMR_Channel_2"]
  #     target_root: "/CloudNAS/115/ASMR" # Author indices are isolated per target_root
  #     audio_rule: asmr_audio
  #     video_rule: ""
  #   - id: profile_private
  #     name: Private Videos
  #     channels: ["Private_Channel_3", "*Private*"]
  #     target_root: "/CloudNAS/115/Private"
  #     audio_rule: skip_audio
  #     video_rule: private_video

  # --- NAS / CD2 Remote Mount Options ---
  remote_mount_mode: false
  verify_target_mode: sha256              # sha256 (local) / size (auto-used in remote_mount_mode)
  mount_sentinel: ""                      # Relative file/dir inside sync_root, e.g. .cd2_mounted

  # --- Scheduled Conservative Auto-Organize & Backup Cleanup ---
  auto_organize_enable: false
  auto_organize_interval_minutes: 60      # 5 ~ 1440
  auto_organize_min_confidence: 0.95      # 0.5 ~ 1.0
  auto_organize_existing_only: true
  auto_backup_cleanup_enable: false
  auto_backup_retention_days: 7           # 1 ~ 365

# === Media Server Auto-Refresh ===
media_server:
  enable: false
  refresh_after_organize: true
  emby_url: ""
  emby_api_key: ""
  jellyfin_url: ""
  jellyfin_api_key: ""
  navidrome_url: ""
  navidrome_username: ""
  navidrome_password: ""

# === YouTube / MeTube (yt-dlp) Bridge ===
metube:
  enable: false
  url: ""                                 # e.g. http://metube:8081
  default_quality: best                   # best / 2160 / 1440 / 1080 / 720 / 480 / audio
  default_format: any                     # any / mp4 / mp3 / m4a / opus / wav / flac
  default_folder: ""                      # Optional relative folder inside MeTube

# === Local Disk Watermark Guard ===
disk_guard:
  enable: false
  min_free_gb: 5.0                        # Auto-pause & alert below this free space
  resume_free_gb: 8.0                     # Auto-resume once free space recovers
  check_interval_seconds: 60
  auto_pause: true
  auto_resume: true

# === Archive Auto-Extraction (ZIP / TAR / 7z / RAR) ===
archive:
  enable: false
  passwords: []                           # Password list tried in order
  enqueue_to_organizer: true              # Hand off extracted media with channel/caption metadata
  delete_after_extract: false             # Remove source archive after media is extracted
  max_extract_size_mb: 10240

# === Multi-Channel Notifications ===
notify:
  enable: false
  webhook_url: ""
  bark_url: ""
  feishu_webhook: ""
  telegram_bot_token: ""
  telegram_chat_id: ""
  on_download_complete: true
  on_download_failed: false
  on_organize_complete: true
  on_mount_blocked: true
  on_disk_low: true

# === Cloud Drive Upload (Optional: rclone / aligo) ===
# upload_drive:
#   enable_upload_file: false
#   upload_adapter: rclone
#   rclone_path: /app/rclone/rclone
#   remote_dir: drive:/telegram
#   before_upload_file_zip: false
#   after_upload_file_delete: false
```

---

## NAS + CloudDrive2 (CD2) Adaptation

When running in Docker on a NAS and organizing into a CloudDrive2-mounted cloud drive:

1. **Use `:rslave` (or `:rshared`) mount propagation** in `docker-compose.yaml`:
   ```yaml
   volumes:
     - "./downloads:/app/downloads"
     - "/CloudNAS:/CloudNAS:rslave"
   ```
2. **Enable Remote Mount Mode** (`organize.remote_mount_mode: true`) in Web Settings to avoid unnecessary remote tag scans and switch verification to `size`.
3. **Configure a Mount Sentinel** (`organize.mount_sentinel`, e.g., `.cd2_mounted` created inside `sync_root`) so writes are blocked and alerted if CD2 disconnects.
4. **Keep `organize.backup_dir` on local NAS storage** (e.g., `/app/downloads/.organize_backup`) to prevent backups from uploading to cloud storage.

---

## Telegram Bot Commands

When `bot_token` and `allowed_user_ids` are configured, you can control the downloader via Telegram:

| Command / Action | Description |
| --- | --- |
| `/start` / `/help` | Show help message |
| `/get_info <message_link>` | Inspect chat/user metadata from a message link |
| `/download <link> <start_id> <end_id> [filter]` | Download a range of messages (`end_id = 0` downloads up to latest) |
| `/forward <src_link> <dst_link> <start_id> <end_id> [filter]` | Forward messages; automatically downloads & re-uploads protected/no-forward content |
| `/listen_forward ...` | Listen to new messages in a source chat and auto-forward to target |
| `/forward_to_comments ...` | Forward content into discussion comments |
| `/add_filter ...` | Configure bot download filter expression |
| `/set_language` | Switch bot interface language |
| `/stop` | Stop active bot download or forward tasks |
| Send a `https://t.me/...` link or forward media | Download that single message or forwarded media immediately |

For detailed examples of downloading private/protected channels, see [TG_PRIVATE_PROTECTED_DOWNLOAD_CN.md](./TG_PRIVATE_PROTECTED_DOWNLOAD_CN.md).

---

## Environment Variables

| Variable | Description | Default |
| --- | --- | --- |
| `TDL_SECRET_KEY` | Flask session signing key. Set a fixed long random string in production to keep Web sessions valid across restarts. | Random hex string |
| `TDL_AES_KEY` | 16-byte AES-128-CBC key for Web login password encryption. | `1234123412ABCDEF` |
| `TDL_AES_IV` | 16-byte AES-128-CBC IV for Web login password encryption. | `ABCDEF1234123412` |
| `TDL_CONFIG` | Config file path loaded by `tools/web_dev_harness.py`. | `config.yaml` |
| `TZ` | Container timezone. | `Asia/Shanghai` |
| `http_proxy` / `https_proxy` | Optional container-level HTTP proxy. | None |

> **Note**: If you change `TDL_AES_KEY` or `TDL_AES_IV`, update the matching `AES_KEY` / `AES_IV` constants in [webui/src/pages/LoginPage.tsx](./webui/src/pages/LoginPage.tsx) and rebuild the frontend (`cd webui && npm run build`).

---

## Project Layout & Local Development

```text
telegram_media_downloader/
├── media_downloader.py          # Main entry point (download queue, dedup, retries, Bot & Web init)
├── module/
│   ├── app.py                   # Config model & YAML persistence
│   ├── archive.py               # Safe ZIP / TAR / 7z / RAR extraction & organizer handoff
│   ├── bot.py                   # Telegram Bot command & forward handlers
│   ├── cloud_drive.py           # rclone / aligo upload adapters
│   ├── disk_guard.py            # Local disk watermark watchdog with hysteresis pause/resume
│   ├── download_stat.py         # Real-time speed, progress & cancellation state
│   ├── filter.py                # PLY expression filter parser
│   ├── history_store.py         # SQLite history, analytics & global dedup fingerprints
│   ├── media_server.py          # Emby / Jellyfin / Navidrome refresh dispatcher
│   ├── metube.py                # MeTube (yt-dlp) external download bridge
│   ├── notifier.py              # Webhook / Bark / Feishu / Telegram notification dispatcher
│   ├── organizer.py             # Media organizer, rules, backups/rollback & scheduler
│   ├── web.py                   # Flask REST / SSE API & React SPA hosting
│   ├── web_log.py               # In-memory ring log buffer & SSE stream
│   └── static/app/              # Built React SPA bundle
├── webui/                       # React 19 + Vite + TypeScript Web Console source
├── tools/web_dev_harness.py     # Standalone Flask preview harness (no Telegram login required)
├── tests/                       # Automated unit test suite
├── Dockerfile                   # 3-stage production image build
└── docker-compose.yaml          # NAS + CD2 Docker Compose template
```

### Frontend Development (Without Telegram Login)

```bash
# Terminal 1: Start lightweight Flask preview harness on port 5000
python tools/web_dev_harness.py

# Terminal 2: Start Vite dev server on port 5199 (proxies API calls to 127.0.0.1:5000)
cd webui
npm install
npm run dev
```

Build the production Web Console bundle into `module/static/app`:

```bash
cd webui && npm run build
```

### Running Tests

```bash
pytest tests/
```

---

## License & Acknowledgments

Released under the [MIT License](./LICENSE).

Thanks to the upstream [tangyoha/telegram_media_downloader](https://github.com/tangyoha/telegram_media_downloader) project for providing the original foundation.
