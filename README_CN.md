<h1 align="center">Telegram Media Downloader (MEDIA.FETCH)</h1>

<p align="center">
  面向 NAS 与个人媒体库的 Telegram 媒体下载、全局去重、智能整理与自动化入库系统
</p>

<p align="center">
  <a href="https://github.com/bohe-bike/telegram_media_downloader/actions/workflows/dockerhub-publish.yml"><img alt="Docker Hub Publish" src="https://github.com/bohe-bike/telegram_media_downloader/actions/workflows/dockerhub-publish.yml/badge.svg"></a>
  <a href="https://github.com/bohe-bike/telegram_media_downloader/blob/master/LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-blue.svg"></a>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white">
  <img alt="Web UI" src="https://img.shields.io/badge/Web%20UI-React%20%2B%20Vite%20%2B%20TS-61DAFB?logo=react&logoColor=black">
</p>

<p align="center">
  <a href="./README.md">English</a> ·
  <a href="#核心功能">核心功能</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#配置说明">配置说明</a> ·
  <a href="#nas--clouddrive2-cd2-适配">NAS / CD2 适配</a> ·
  <a href="#telegram-bot-命令">Bot 命令</a> ·
  <a href="./TG_PRIVATE_PROTECTED_DOWNLOAD_CN.md">私有群/受限资源用法</a>
</p>

---

## 项目简介

**Telegram Media Downloader（MEDIA.FETCH）** 是一套围绕 Telegram 媒体资源归档打造的完整自动化工具。除支持多频道并发下载与 Telegram Bot 远程控制外，项目内置了全新设计的 **React + Vite + TypeScript Web 控制台**、**SQLite 持久化历史与跨频道全局去重引擎**、**下载后媒体整理引擎（支持音视频作者识别、标签写入、预览试听、备份回滚与定时高置信自动整理）**、**CloudDrive2 (CD2) 远程挂载盘防掉挂载适配**、**Emby / Jellyfin / Navidrome 媒体库自动刷新**以及**多渠道消息告警推送**。

> 本项目最初 fork 自 [tangyoha/telegram_media_downloader](https://github.com/tangyoha/telegram_media_downloader)，在此基础上对前端控制台、下载管理、持久化去重、媒体库整理及 NAS 自动化工作流进行了全面重构与扩展。

---

## 核心功能

### 1. 现代化 Web 控制台（MEDIA.FETCH）

内置 Flask 后端与 React 19 + TypeScript SPA（构建后托管于 `/app/`，访问根路径自动跳转），支持 `NIGHT`（深色）与 `LAB`（浅色）双主题切换，并支持可选的 AES-128-CBC 加密口令登录（`web_login_secret`）：

| 模块 | 页面 | 主要能力 |
| --- | --- | --- |
| `01` | **进行中（Dashboard）** | 实时下载速率与进度监控、全局暂停/继续、单任务取消、按频道筛选；支持 **Web 端直接新建下载任务**（粘贴 Telegram 消息链接、频道区间扫描，或直连 **MeTube / YouTube** 推送外部链接）；内置基于 SQLite 的 **累计下载量 / 去重节省空间 / 近 7 天趋势图 / Top 频道统计** |
| `02` | **任务结果（Results）** | 4 个子视图：本次会话结果（支持单个/批量一键重试）、SQLite 持久下载历史（按状态/频道/关键词分页检索）、SQLite 整理流水审计、全局去重指纹库（检索或删除指纹以允许重新下载） |
| `03` | **整理计划（Organize）** | 3 个子视图：**计划审阅与执行**（列表/缩略图审核墙双视图、基于 `ffmpeg` 抽帧与封面预览、多选批量指定作者、内置 **音视频 Range 流式试听预览 Dock**、冲突策略与后台异步进度条）、**规则库管理**（作者别名、频道默认作者与正则命名模板 `pattern_rules` 增删改）、**备份管理**（查看批次与磁盘占用、一键回滚、按批次或保留天数清理） |
| `04` | **频道订阅（Channels）** | 可视化管理 `config.yaml` 中的频道订阅列表（添加、编辑、删除频道 ID / `@用户名` / `t.me` 链接 / `me`、游标 `last_read_message_id`、过滤表达式、转发目标、自动追更开关），支持单频道**立即扫描**与**一键同步全部** |
| `05` | **实时日志（Logs）** | 基于 SSE（`/stream_logs`）的实时日志终端，1000 条环形缓冲，支持断线自动游标续传、按级别（`ALL` / `INFO` / `SUCCESS` / `WARNING` / `ERROR`）与关键词过滤、暂停滚动与清屏 |
| `06` | **系统设置（Settings）** | 在线可视化修改并持久化到 `config.yaml`：下载并发/超时/重试、全局去重、**频道定时自动追更**、**本地磁盘水位保护**、**压缩包自动解压（密码本 + 一键扫描解压）**、整理/额外扫描目录与 CD2 远程挂载参数、定时自动整理与备份清理、**MeTube 联动**、多渠道通知与媒体服务器刷新 |

### 2. 高并发下载、过滤与容错

- **多类型媒体支持**：支持 `audio`、`video`、`photo`、`document`、`voice`、`video_note`、`animation`，可选下载纯文本消息（`enable_download_txt`）。
- **表达式过滤引擎**：每个频道或单次任务可配置 `download_filter`，支持按 `media_type`、`file_size`、`message_date`、`file_name`、`caption`、`media_duration`、`file_extension`、`sender_id`、`topic_id` 等字段组合筛选。
- **自定义目录与命名**：自由组合 `file_path_prefix`（`chat_title`、`media_datetime`、`media_type`）与 `file_name_prefix`（`message_id`、`file_name`、`caption`）。
- **稳定容错机制**：支持单文件下载硬超时（`download_media_timeout`）、文件大小校验、单次运行内自动重试（`failed_download_retry_count` / `failed_download_retry_interval`）、`data.yaml` 失败消息持久化重试，以及 Web 端手动取消与批量重试。
- **私有群与受保护内容**：支持通过用户账号下载已加入的私有群/频道资源，并支持通过 Bot `/forward` 以“下载后重传”方式转存禁止转发的受保护内容。
- **网盘上传（可选）**：支持通过 `rclone` 或 `aligo` 在下载后自动上传至云盘，可选上传前压缩与上传后删除本地文件。

### 3. SQLite 持久化历史与跨频道全局去重

- 所有下载结果、去重指纹与整理审计记录自动持久化至 `log/history.db`（SQLite WAL 模式），包含 `download_history`、`media_fingerprints`、`organize_history` 三张表。
- **下载前全局去重**（`enable_global_dedup: true`）：基于 Telegram 媒体 `file_unique_id` 跨频道识别已下载资源，直接跳过重复下载，节省带宽与磁盘空间。
- **整理期内容去重**：结合文件 `SHA-256` 指纹识别不同频道或不同文件名下的同内容文件，可在冲突策略中选择 `dedupe` 自动去重清理。
- 若需强制重新下载某资源，可在 Web 控制台 **任务结果 -> 去重指纹库** 中检索并移除对应指纹。

### 4. 智能下载后媒体整理引擎

启用 `organize.enable` 并配置 `organize.sync_root` 后，可将下载的音频（`mp3`、`m4a`、`flac`、`aac`、`mp4a`、`wav`、`ogg`、`opus`）与视频（`mp4`、`mkv`、`mov`、`webm`、`m4v`）安全归档到结构化媒体库：

```text
<sync_root>/
├── mp3/<作者>/<音频文件>
├── mp4/<作者>/<视频文件>
└── 未整理/<无法确认作者的文件>
```

- **先规划、后执行，绝不猜测**：扫描下载目录及同步库未归档根目录生成可审阅的整理计划（持久化至 `log/organize_plan.json`），作者无法确认时统一归入 `未整理`，绝不胡乱合并或猜测。
- **多维度作者识别**：
  - 音频优先读取 `Artist` / `AlbumArtist` / `Album` 标签并清理 `source_markers`（如 `TG@Jingluoasmr`、`ASMR圖書館` 等来源标记）；
  - 视频及无标签音频结合文件名方括号/前缀、同频道多文件共享前缀、Telegram 消息正文（如 `CV:`、`作者:`、`#标签`）以及 **yt-dlp 伴随 `.info.json`**（支持整理完成后自动清理 `cleanup_sidecar_info_json`）进行识别；
  - 支持从已有作者目录自动学习别名（`auto_learn_aliases`），以及手动维护 `author_aliases`（别名映射）、`channel_authors`（频道默认作者）与 `pattern_rules`（正则命名模板，持久化在 `log/organize_rules.json`）。
- **缩略图审核墙与批量归类**：整理计划页支持切换网格缩略图审核墙（内置 `ffmpeg` 抽帧 3 组关键帧与音频封面，含并发限流与缓存自动淘汰），支持多选批量指定作者并一键沉淀为正则规则。
- **跨来源统一入库**：通过 `extra_scan_dirs` 可将 MeTube 等外部下载目录一并纳入整理扫描。
- **音频标签统一写入**：对 `mp3` / `m4a` / `flac` / `mp4a` 通过 `mutagen` 自动统一写入正式作者标签；`aac` / `wav` / `ogg` / `opus` 安全移动不修改标签；可选在标签写入异常时自动降级为仅移动（`fallback_move_on_tag_error`）。
- **三种冲突策略**：`skip`（跳过不覆盖，默认）、`rename`（自动追加序号重命名保存）、`dedupe`（校验完全一致时删除重复源文件）。
- **安全备份与一键回滚**：移动前自动备份源文件并生成批次清单，移动后执行完整性校验（`sha256` 或 `size`），任一步骤失败自动恢复源文件；已完成的批次随时可在 Web 控制台一键回滚或按保留天数清理。
- **定时保守自动整理**：可开启后台定时维护（`auto_organize_enable`），仅对满足最低置信度（默认 `0.95`）且（可选）目标作者目录已存在的高确定性条目自动归档，低置信度条目保留供人工审阅；同时支持定时自动清理过期备份（`auto_backup_cleanup_enable`）。

### 5. NAS + CloudDrive2 (CD2) 远程挂载适配

针对将媒体库挂载为 CloudDrive2 / FUSE / SMB 等远程网盘目录的 NAS 场景，提供专门优化与安全保护：

- **远程挂载模式（`remote_mount_mode: true`）**：跳过对远程目录的大规模全文件标签扫描，并将目标校验从重读整文件计算 SHA-256 切换为轻量的 `size` 校验，避免触发 CD2 重复拉取网盘文件。
- **掉挂载写穿保护（`mount_sentinel`）**：整理执行前自动检查 `sync_root` 与哨兵文件是否存在；若检测到 CD2 掉挂载，立即阻断写入防止写穿 NAS 本地系统盘，并触发 `mount_blocked` 告警通知。
- **本地备份目录提醒**：当远程挂载模式下 `backup_dir` 位于 `sync_root` 内部时自动发出警告，建议将 `backup_dir` 指向 NAS 本地路径（如 `/app/downloads/.organize_backup`）以避免双倍上传流量。

### 6. 媒体服务器联动刷新 & YouTube / MeTube 桥接

- **媒体服务器自动扫库**：整理任务成功移动文件后，自动在后台异步触发媒体服务器扫库（支持 **Emby**、**Jellyfin** `POST /Library/Refresh` 与 **Navidrome / Subsonic** `GET /rest/startScan`，也可手动一键测试）。
- **YouTube / MeTube（yt-dlp）联动**：配置自建 MeTube 地址后，可在 Web 控制台「新建下载任务」直接推送 YouTube / 外部视频与音频链接（自定义清晰度、格式与子目录）；配合 `organize.extra_scan_dirs` 与 `.info.json` 伴随解析，下载完成后自动纳入同一套整理入库流程。
- **内网免代理优化**：访问局域网私有 IP、`localhost`、`.local` 或 Docker 内部服务名（如 `http://emby:8096`、`http://metube:8081`）时自动绕过容器级 `http_proxy` / `https_proxy`。

### 7. 无人值守自动化：定时追更、磁盘水位保护与压缩包自动解压

- **频道定时自动追更（`auto_sync_enable`）**：支持按周期（5–1440 分钟）自动对已订阅频道执行增量扫描（支持按单频道开关 `auto_sync`），衔接高置信自动整理与媒体服务器刷新，实现 7×24 全自动入库。
- **本地磁盘水位保护（`disk_guard`）**：定时监测 `save_path` 所在磁盘剩余空间；低于暂停阈值（`min_free_gb`）时自动暂停下载队列并推送 `disk_low` 告警，清理或整理腾出空间至恢复阈值（`resume_free_gb`）后自动恢复下载（绝不覆盖人工暂停）。
- **压缩包自动解压（`archive`）**：支持 `zip` / `tar` / `tar.gz` / `tgz` 以及 `7z` / `rar` / 加密压缩包（Docker 镜像内置 `7zip`）；支持多行密码本依次尝试、ZipSlip 路径穿越拦截与分卷识别，解压出的音视频保留原频道与正文上下文自动入队整理计划，可选成功产出媒体后清理原压缩包。

### 8. 多渠道通知与告警推送

内置轻量通知分发器，支持以下渠道同时配置与一键测试：

- **通用 Webhook**（JSON POST，含 `source` / `event` / `level` / `title` / `body` / `timestamp`）
- **Bark**（iOS 推送）
- **飞书（Feishu / Lark）机器人 Webhook**
- **Telegram Bot 独立通知推送**

支持按事件粒度开关：`on_download_complete`、`on_download_failed`、`on_organize_complete`、`on_mount_blocked`、`on_disk_low`（告警类通知内置 10 分钟冷却防刷屏）。

---

## 快速开始

### 方式一：Docker Compose 部署（推荐）

项目提供三阶段多架构友好的 [Dockerfile](./Dockerfile)（Node 22 自动构建 React 前端 + Python 3.11 Alpine 运行时 + 内置 `rclone`、`ffmpeg` 与 `7zip`）以及针对 NAS / CD2 优化的 [docker-compose.yaml](./docker-compose.yaml)。

1. **克隆仓库并准备配置文件**

```bash
git clone https://github.com/bohe-bike/telegram_media_downloader.git
cd telegram_media_downloader
mkdir -p downloads log sessions temp
```

2. **编辑 `config.yaml`**

至少填写 `api_id`、`api_hash`，并根据需要配置 `bot_token`、`chat`、`web_login_secret` 或代理（详见[配置说明](#配置说明)）。

3. **首次前台启动完成 Telegram 登录**

```bash
docker compose build
docker compose run --rm telegram_media_downloader
```

按提示输入手机号、验证码（以及两步验证密码，如有），登录成功后会在 `./sessions` 目录生成会话文件，按 `Ctrl + C` 退出。

4. **后台常驻运行**

```bash
docker compose up -d
```

启动后访问 `http://<你的IP>:5000` 即可打开 **MEDIA.FETCH Web 控制台**（默认自动跳转至 `/app/`）。

---

### 方式二：本地源码运行

**环境要求**：
- Python `3.10+`（推荐 `3.11`）
- Node.js `20+`（仅在需要重新构建前端时要求；仓库 `module/static/app` 通常已包含构建产物）

```bash
git clone https://github.com/bohe-bike/telegram_media_downloader.git
cd telegram_media_downloader

# 1. 安装 Python 依赖
pip install -r requirements.txt

# 2. （可选）如需自行构建 React Web 控制台
cd webui && npm ci && npm run build && cd ..

# 3. 编辑 config.yaml 后启动
python media_downloader.py
```

启动后在浏览器访问 `http://127.0.0.1:5000`（若需局域网访问，确保 `config.yaml` 中 `web_host: 0.0.0.0`）。

---

## 配置说明

### 获取 Telegram API 密钥与 Chat ID

1. **获取 `api_id` 与 `api_hash`**：登录 [https://my.telegram.org/apps](https://my.telegram.org/apps) 创建一个应用即可获得。
2. **获取 `chat_id`**：
   - 下载个人「收藏夹（Saved Messages）」请填写 `'me'`；
   - 公开频道/群组可直接填写 `'@username'` 或数字 ID；
   - 私有频道/超级群组可使用 [@username_to_id_bot](https://t.me/username_to_id_bot) 或从网页版消息链接 `https://t.me/c/<数字ID>/<消息ID>` 中提取，并在前面加上 `-100`（例如 `-1001234567890`）。

### 完整 `config.yaml` 参考示例

> 提示：除 `api_id`、`api_hash`、`bot_token`、`proxy`、`upload_drive`、`web_login_secret` 外，频道订阅、下载参数、整理规则、CD2 适配、通知推送与媒体服务器均可在启动后通过 Web 控制台的 **频道订阅** 与 **系统设置** 页面可视化编辑并自动回写到 `config.yaml`。

```yaml
# === Telegram 基础认证 ===
api_id: 12345678
api_hash: your_api_hash
# 可选：填写后启用 Telegram Bot 命令控制
bot_token: ""
allowed_user_ids:
  - "me"

# === 订阅频道列表（也可在 Web「频道订阅」页可视化管理） ===
chat:
  - chat_id: -1001234567890
    last_read_message_id: 0
    # 可选过滤表达式
    download_filter: "media_type == 'audio' or media_type == 'video'"
    # 可选：下载后转发到指定 Telegram 频道
    # upload_telegram_chat_id: -1009876543210

# === 下载媒体类型与格式 ===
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

# === 存储路径与命名 ===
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

# === 并发、重试、超时与全局去重 ===
max_download_task: 5
download_media_timeout: 3600              # 单文件下载硬超时（秒），0 表示关闭
run_until_all_task_finish_timeout: 0      # Bot 模式等待超时（秒），0 表示常驻不自动退出
failed_download_retry_count: 2            # 单次运行内失败后额外重试次数
failed_download_retry_interval: 30        # 重试等待间隔（秒）
enable_global_dedup: true                 # 跨频道全局去重（基于 SQLite file_unique_id）
auto_sync_enable: false                   # 开启订阅频道定时自动追更
auto_sync_interval_minutes: 60            # 自动追更周期（5 ~ 1440 分钟）

# === Web 控制台 ===
web_host: 0.0.0.0
web_port: 5000
web_login_secret: ""                      # 留空则无需登录；设置后启用口令登录
hide_file_name: false
language: ZH                              # EN / ZH / RU / UA
log_level: INFO

# === 代理（可选：支持 socks4 / socks5 / http） ===
# proxy:
#   scheme: socks5
#   hostname: 127.0.0.1
#   port: 7890
#   username: ""
#   password: ""

# === 下载后媒体整理引擎（默认关闭） ===
organize:
  enable: false
  sync_root: "/CloudNAS/115/ASMR"         # 媒体库根目录
  download_root: ""                       # 待整理下载目录，留空默认使用 save_path
  extra_scan_dirs: []                     # 额外扫描目录列表（例如 MeTube 下载目录）
  cleanup_sidecar_info_json: true         # 移动完成后自动清理 yt-dlp 同名 .info.json
  audio_dir: mp3                          # 音频子目录
  video_dir: mp4                          # 视频子目录
  pending_dir: 未整理                     # 作者无法确认时的暂存目录
  backup_dir: "/app/downloads/.organize_backup" # 移动前备份目录（CD2 模式强烈建议放本地）
  plan_file: log/organize_plan.json       # 计划审计文件
  write_audio_tags: true                  # 统一写入 mp3/m4a/flac/mp4a 作者标签
  fallback_move_on_tag_error: false       # 标签写入失败时是否降级为仅移动
  conflict_policy: skip                   # 冲突策略：skip / rename / dedupe
  auto_learn_aliases: true                # 自动从已有作者目录学习别名
  scan_library_roots: true                # 扫描同步库根目录下未归档文件
  scan_download_root: true                # 扫描下载目录（重启可继续整理）
  source_markers:                         # 从标签中剔除的来源标记
    - TG@Jingluoasmr
    - ASMR圖書館
  # author_aliases:                       # 手动别名映射（也可在 Web 规则库管理）
  #   别名: 正式作者
  # channel_authors:                      # 频道默认作者（也可在 Web 规则库管理）
  #   频道文件夹名: 正式作者
  # pattern_rules:                        # 正则命名模板（也可在 Web 规则库管理）
  #   "^ASMR剧情": 正式作者

  # --- 分频道多规则路由（可选；也可在 Web「整理计划 → 频道方案与规则」可视化配置） ---
  # media_rules:                          # 可复用的音频/视频整理规则库
  #   - id: asmr_audio
  #     name: ASMR 音频（按作者+写标签）
  #     kind: audio                       # audio / video
  #     layout: by_author                 # by_author / by_channel / flat / skip
  #     sub_dir: mp3                      # 留空 "" 表示目标根目录，不填则继承全局 audio_dir/video_dir
  #     write_audio_tags: true            # 仅音频有效；不填则继承全局 write_audio_tags
  #   - id: private_video
  #     name: 私密视频（按频道归档）
  #     kind: video
  #     layout: by_channel
  #     sub_dir: ""
  #   - id: skip_audio
  #     name: 跳过音频
  #     kind: audio
  #     layout: skip
  # channel_profiles:                     # 频道 → 目标根目录 + 音视频规则绑定（精确匹配优先于通配符）
  #   - id: profile_asmr
  #     name: ASMR 频道组
  #     channels: ["ASMR频道1", "ASMR频道2"]
  #     target_root: "/CloudNAS/115/ASMR" # 留空则继承全局 sync_root；各目标库作者索引相互隔离
  #     audio_rule: asmr_audio
  #     video_rule: ""                    # 留空沿用默认按作者规则
  #   - id: profile_private
  #     name: 私密视频组
  #     channels: ["私密频道3", "*收藏*"]
  #     target_root: "/CloudNAS/115/Private"
  #     audio_rule: skip_audio
  #     video_rule: private_video

  # --- NAS / CD2 远程挂载盘适配 ---
  remote_mount_mode: false                # 开启后优化远程 IO 并启用掉挂载检查
  verify_target_mode: sha256              # 校验模式：sha256（本地推荐）/ size（CD2 自动采用）
  mount_sentinel: ""                      # 哨兵文件/目录名（位于 sync_root 下，例如 .cd2_mounted）

  # --- 定时高置信自动整理 & 备份清理 ---
  auto_organize_enable: false             # 开启后台定时保守整理
  auto_organize_interval_minutes: 60      # 执行周期（5 ~ 1440 分钟）
  auto_organize_min_confidence: 0.95      # 仅自动执行置信度 >= 阈值的条目（0.5 ~ 1.0）
  auto_organize_existing_only: true       # 仅自动归档到已存在的作者目录
  auto_backup_cleanup_enable: false       # 开启过期备份自动清理
  auto_backup_retention_days: 7           # 备份保留天数（1 ~ 365 天）

# === 媒体服务器自动刷新（整理完成后触发） ===
media_server:
  enable: false
  refresh_after_organize: true
  emby_url: ""                            # 例如 http://192.168.1.10:8096
  emby_api_key: ""
  jellyfin_url: ""                        # 例如 http://192.168.1.10:8096
  jellyfin_api_key: ""
  navidrome_url: ""                       # 例如 http://192.168.1.10:4533
  navidrome_username: ""
  navidrome_password: ""

# === YouTube / MeTube (yt-dlp) 联动 ===
metube:
  enable: false
  url: ""                                 # 例如 http://metube:8081
  default_quality: best                   # best / 2160 / 1440 / 1080 / 720 / 480 / audio
  default_format: any                     # any / mp4 / mp3 / m4a / opus / wav / flac
  default_folder: ""                      # 可选：MeTube 相对子目录

# === 本地磁盘水位保护 ===
disk_guard:
  enable: false
  min_free_gb: 5.0                        # 低于该剩余空间自动暂停下载并告警
  resume_free_gb: 8.0                     # 空间恢复至该阈值后自动继续下载
  check_interval_seconds: 60
  auto_pause: true
  auto_resume: true

# === 压缩包自动解压（ZIP / TAR / 7z / RAR） ===
archive:
  enable: false
  passwords: []                           # 常用解压密码本（依次尝试）
  enqueue_to_organizer: true              # 解压产物保留频道/正文上下文自动入整理队列
  delete_after_extract: false             # 解压产出音视频后是否删除原压缩包
  max_extract_size_mb: 10240

# === 多渠道通知与告警推送 ===
notify:
  enable: false
  webhook_url: ""
  bark_url: ""                            # 例如 https://api.day.app/your_key
  feishu_webhook: ""
  telegram_bot_token: ""
  telegram_chat_id: ""
  on_download_complete: true
  on_download_failed: false
  on_organize_complete: true
  on_mount_blocked: true
  on_disk_low: true

# === 云盘直传（可选：rclone / aligo） ===
# upload_drive:
#   enable_upload_file: false
#   upload_adapter: rclone
#   rclone_path: /app/rclone/rclone
#   remote_dir: drive:/telegram
#   before_upload_file_zip: false
#   after_upload_file_delete: false
```

---

## NAS + CloudDrive2 (CD2) 适配

如果你在群晖 / 威联通 / Unraid / 飞牛等 NAS 上使用 Docker 部署本项目，并希望整理引擎直接归档至 CloudDrive2 挂载的网盘目录，请按以下最佳实践配置：

1. **Docker 挂载传播设为 `:rslave`（或 `:rshared`）**：
   在 `docker-compose.yaml` 中挂载 CD2 目录时必须添加传播选项，否则容器重启或 CD2 重连后容器内看不到网盘内容：
   ```yaml
   volumes:
     - "./downloads:/app/downloads"
     - "/CloudNAS:/CloudNAS:rslave"
   ```
2. **开启远程挂载模式**：
   在 Web 控制台「系统设置 -> 媒体整理」中勾选 **CD2 / 远程挂载盘适配模式（`remote_mount_mode: true`）**，将自动跳过远程全量标签扫描并切换为 `size` 校验。
3. **配置挂载哨兵文件**：
   在网盘同步库根目录（`sync_root`）下新建一个空文件（如 `.cd2_mounted`），并在设置中填入 `mount_sentinel: ".cd2_mounted"`。一旦 CD2 掉挂载，整理引擎会立刻拦截写入并推送 `mount_blocked` 告警。
4. **备份目录指向本地盘**：
   将 `organize.backup_dir` 设为 NAS 本地绝对路径（如 `/app/downloads/.organize_backup`），避免备份文件被上传到网盘产生双倍流量。

---

## Telegram Bot 命令

配置 `bot_token` 与 `allowed_user_ids` 后，可直接向 Bot 发送指令、转发媒体或粘贴 `https://t.me/...` 消息链接触发下载：

| 命令 / 操作 | 说明 |
| --- | --- |
| `/start` / `/help` | 查看帮助信息 |
| `/get_info <消息链接>` | 查询消息链接对应的群组/频道与用户信息 |
| `/download <链接> <起始ID> <结束ID> [过滤表达式]` | 按范围下载频道/私有群资源（结束 ID 填 `0` 表示下载至最新） |
| `/forward <源链接> <目标链接> <起始ID> <结束ID> [过滤表达式]` | 转发消息；若源频道开启禁止转发/保护内容，自动下载后重新上传 |
| `/listen_forward ...` | 监听源频道新消息并自动转发至目标频道 |
| `/forward_to_comments ...` | 转发内容到评论区 |
| `/add_filter ...` | 为 Bot 下载任务配置过滤表达式 |
| `/set_language` | 切换 Bot 交互语言 |
| `/stop` | 停止正在运行的 Bot 下载或转发任务 |
| 直接发送 `https://t.me/...` 链接或转发媒体 | 立即下载单条消息或所转发的媒体文件 |

关于私有群、私有频道及禁止转发内容的详细命令示例，请参阅 [私有群/受限资源下载用法](./TG_PRIVATE_PROTECTED_DOWNLOAD_CN.md)。

---

## 环境变量

| 环境变量 | 说明 | 默认值 |
| --- | --- | --- |
| `TDL_SECRET_KEY` | Flask Session 签名密钥。生产环境建议设为固定随机长字符串，避免重启后 Web 登录态失效 | 每次启动随机生成 |
| `TDL_AES_KEY` | Web 登录密码 AES-128-CBC 加密密钥（16 字节） | `1234123412ABCDEF` |
| `TDL_AES_IV` | Web 登录密码 AES-128-CBC 初始向量（16 字节） | `ABCDEF1234123412` |
| `TDL_CONFIG` | 本地前端联调桩（`tools/web_dev_harness.py`）加载的配置文件路径 | `config.yaml` |
| `TZ` | 容器时区 | `Asia/Shanghai` |
| `http_proxy` / `https_proxy` | 可选容器级 HTTP 代理 | 无 |

> **注意**：若修改了 `TDL_AES_KEY` 或 `TDL_AES_IV`，需同步修改 [webui/src/pages/LoginPage.tsx](./webui/src/pages/LoginPage.tsx) 中的 `AES_KEY` / `AES_IV` 并重新构建前端（`cd webui && npm run build`），否则 Web 登录将无法解密密码。

---

## 目录结构与本地开发

```text
telegram_media_downloader/
├── media_downloader.py          # 主程序入口（下载队列、去重、重试、Bot 与 Web 集成）
├── module/
│   ├── app.py                   # 配置模型与持久化
│   ├── archive.py               # ZIP / TAR / 7z / RAR 安全解压与整理衔接
│   ├── bot.py                   # Telegram Bot 命令与转发处理
│   ├── cloud_drive.py           # rclone / aligo 云盘上传适配器
│   ├── disk_guard.py            # 本地磁盘水位监控与滞回自动暂停/恢复
│   ├── download_stat.py         # 实时下载速率、状态与取消控制
│   ├── filter.py                # PLY 表达式过滤引擎
│   ├── history_store.py         # SQLite 历史记录、统计分析与全局去重指纹库
│   ├── media_server.py          # Emby / Jellyfin / Navidrome 刷新分发器
│   ├── metube.py                # MeTube (yt-dlp) 外部视频/音频下载桥接器
│   ├── notifier.py              # Webhook / Bark / 飞书 / Telegram 通知分发器
│   ├── organizer.py             # 媒体整理引擎、规则库、备份回滚与定时维护
│   ├── web.py                   # Flask REST / SSE API 与 React SPA 托管
│   ├── web_log.py               # 内存环形日志缓冲与 SSE 推送
│   └── static/app/              # 构建后的 React 前端静态产物
├── webui/                       # React 19 + Vite + TypeScript Web 控制台源码
├── tools/web_dev_harness.py     # 无 Telegram 账号的前端本地联调桩
├── tests/                       # 单元测试套件
├── Dockerfile                   # 三阶段生产镜像构建文件
└── docker-compose.yaml          # NAS + CD2 适配 Compose 模板
```

### 前端开发与联调（无需登录 Telegram）

```bash
# 终端 1：启动轻量 Flask 联调桩（默认 5000 端口）
python tools/web_dev_harness.py

# 终端 2：启动 Vite 开发服务器（5199 端口，已配置接口代理到 5000）
cd webui
npm install
npm run dev
```

构建生产前端并输出至 `module/static/app`：

```bash
cd webui && npm run build
```

### 运行单元测试

```bash
pytest tests/
```

---

## 许可证与致谢

本项目基于 [MIT License](./LICENSE) 开源。

感谢上游项目 [tangyoha/telegram_media_downloader](https://github.com/tangyoha/telegram_media_downloader) 提供的早期基础架构。
