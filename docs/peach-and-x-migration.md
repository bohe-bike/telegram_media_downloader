# Peach Tidy 与 X 点赞下载器合并迁移指南

04 待整理区的分拣设计见[待整理工作台开发指导方案](peach-inbox-workbench.md)。已入库影片的批次复查、误归档纠正和二级目录整理见[库内整理开发计划](peach-library-reorganization.md)（待开发）。

本项目现已将原独立的 `peach-tidy` 伴侣服务与本地 X（Twitter）点赞下载工具完整融合进 `telegram_media_downloader`（单一仓库、单一镜像、单一 `5000` 端口控制台），彻底消除中间过渡文件夹，实现从 **TG / MeTube（YouTube） / X 点赞** 一步同卷硬链接秒移入库 `PeachVault`。

---

## 1. 推荐 Docker Compose 同卷布局

确保 TG 下载目录、MeTube 目录、X 点赞目录与 `PeachVault` 位于宿主机**同一存储卷**并通过**同一个父挂载点**挂进容器（如 `/vol2/1000/media:/data`），即可触发同卷硬链接（`os.link`）零拷贝毫秒级移动：

```yaml
services:
  telegram_media_downloader:
    build: .
    container_name: telegram_media_downloader
    ports:
      - "5000:5000"
    volumes:
      # 统一父卷挂载：TG 下载 / MeTube / X 点赞 / PeachVault 同处 /data 下，支持硬链接秒移
      - "/vol2/1000/media:/data"
      # 只读挂载 Peach 0.65 配置与数据库目录（含 WAL）
      - "/vol1/1000/peach/data/config.toml:/peach/config.toml:ro"
      - "/vol1/1000/peach/data/database:/peach/database:ro"
      # 可选：用于馆藏维护页读取 Peach 资源同步闲置缓存报告
      # - "/vol1/1000/peach/data/secrets/auth-token:/run/secrets/peach-token:ro"
      # 持久化配置、历史库、Peach 索引/任务/回收站记录（log/peach/）、X 去重库（log/x_likes/）与会话
      - "./config.yaml:/app/config.yaml"
      - "./data.yaml:/app/data.yaml"
      - "./log:/app/log"
      - "./sessions:/app/sessions"
      - "./temp:/app/temp"
    restart: unless-stopped

  metube:
    image: ghcr.io/alexta69/metube:latest
    container_name: metube
    profiles: ["metube"]
    ports:
      - "8081:8081"
    environment:
      - TZ=Asia/Shanghai
      - DOWNLOAD_DIR=/downloads
      - TEMP_DIR=/temp
      - OUTPUT_TEMPLATE=%(title)s.%(ext)s
      - 'YTDL_OPTIONS={"writeinfojson": true}'
    volumes:
      - "/vol2/1000/media/downloads/metube:/downloads"
      - "./temp/metube:/temp"
    restart: unless-stopped
```

---

## 2. 推荐 `config.yaml` 配置示例

```yaml
save_path: /data/downloads

organize:
  enable: true
  sync_root: /data/asmr                # ASMR 同步库（仅 TG ASMR 频道使用）
  download_root: /data/downloads
  extra_scan_dirs:
    - /data/downloads/metube
    - /data/downloads/x-likes
  media_rules:
    - id: peach_tg_video
      name: Peach 直通（TG 视频/图集）
      kind: video
      layout: peach_vault
      target_root: /data/PeachVault
      peach_source_tag: tg
      peach_clean_names: true
      peach_include_images: true
      peach_by_author: true
      channels:
        - "填入你的私密 TG 频道名"
    - id: peach_x_video
      name: Peach 直通（X 点赞）
      kind: video
      layout: peach_vault
      target_root: /data/PeachVault
      peach_source_tag: x
      peach_clean_names: true
      peach_include_images: true
      peach_by_author: true
      channels:
        - "x-likes"
    - id: peach_youtube_video
      name: Peach 直通（YouTube / MeTube）
      kind: video
      layout: peach_vault
      target_root: /data/PeachVault
      peach_source_tag: youtube
      peach_clean_names: true
      peach_include_images: true
      peach_by_author: true
      channels:
        - "metube"

peach:
  enable: true
  library_root: /data/PeachVault
  external_sources_dir: /data/other    # 如已无历史外部源可留空
  external_sources: []
  data_dir: log/peach
  peach_config_path: /peach/config.toml
  peach_db_path: /peach/database/ledger.db
  # 可选：补充允许回滚的源目录（运行时也会自动纳入 download_root、extra_scan_dirs 与 x_likes.download_dir）
  rollback_roots:
    - /data/downloads
    - /data/downloads/metube
    - /data/downloads/x-likes
  peach_url: ""                        # 留空默认访问浏览器当前主机 8900 端口
  peach_token_file: ""
  mounts:
    /media/PeachVault: /data/PeachVault
    /media/other: /data/other
    /media/link/teacher: /data/link/teacher
  legacy_sources_dir: /sources
  legacy_target_dir: /library
  auto_dislike_seconds: 60
  auto_clean_tags_minutes: 0
  maintenance_hours: 24

x_likes:
  enable: true
  download_dir: /data/downloads/x-likes
  data_dir: log/x_likes
  cookies_file: sessions/x_cookies.txt
  video_only: true
  auto_sync_enable: false              # 配置并测试 Cookie 后可开启定时增量同步
  auto_sync_interval_minutes: 120
  auto_sync_max_posts: 80
  sleep_request_min: 1.0
  sleep_request_max: 2.5
  archive_by_author: true
```

> [!NOTE]
> **目录隔离保障**：`layout: peach_vault` 指向的 `PeachVault` 目录会自动从 ASMR 作者学习索引和 `scan_library_roots` 回扫中排除，不会污染 ASMR 作者目录或别名规则。

---

## 3. 旧数据无损迁移步骤（切换上线时手动执行）

1. **构建前端与镜像**（需在装有 Node / Docker 的机器上执行）：
   - `Dockerfile` 的 Stage 1（`node:22-bookworm-slim`）会自动构建最新 React 控制台；若在本地单独开发前端，请执行 `cd webui && npm install && npm run build`。
   - 执行 `docker compose build` 构建包含 `gallery-dl` 与最新前端的新镜像。
2. **停止旧 `peach-tidy` 容器**（先保留数据以便回退）：
   ```bash
   docker compose -f /vol1/1000/peach-tidy/docker-compose.yml stop peach-tidy
   ```
3. **复制 `peach-tidy` 持久化状态到本项目的 `log/peach/`**：
   - `/vol1/1000/peach-tidy/config/tag_rules.json` → `./log/peach/tag_rules.json`
   - `/vol1/1000/peach-tidy/logs/file_index.sqlite3` → `./log/peach/file_index.sqlite3`（免重算 250 GB 哈希索引）
   - `/vol1/1000/peach-tidy/logs/cleanup.sqlite3` → `./log/peach/cleanup.sqlite3`（保留点踩历史与回收站记录）
   - `/vol1/1000/peach-tidy/logs/tasks.sqlite3` → `./log/peach/tasks.sqlite3`
   - `/vol1/1000/peach-tidy/logs/undo_log_*.csv` 与 `workbench_steps.json` → `./log/peach/`
   - 宿主机 `/vol2/1000/media/PeachVault/.peach-tidy-trash/` 与 `/vol2/1000/media/other/.peach-tidy-trash/` 保持原位不动。
4. **导入 X 点赞历史去重库（防止重复下载已有 609 条记录）**：
   - 方式 A：将 `C:\Users\Admin\Videos\X-Likes\.downloaded-archive.sqlite3` 直接复制到 `./log/x_likes/archive.sqlite3`；
   - 方式 B：启动后打开 Web「**X 点赞同步 → Cookie 与去重库**」，上传该 `.sqlite3` 文件做增量合并（`INSERT OR IGNORE`）。
5. **启动并验收**：
   - `docker compose up -d` 启动新容器后，打开 `http://<NAS_IP>:5000/app/`：
     1. 「**X 点赞同步 → Cookie 与去重库**」确认去重库条数 ≥ 609，粘贴 `auth_token` + `ct0` 并点「一键测试登录态」；
     2. 「**Peach 媒体库 → 工作台**」点击「同卷硬链接能力探测」，确认双向均为快速硬链接；
     3. 核对回收站列表、历史回滚列表与馆藏核对结果正常；
     4. 小批次测试一次 TG / X 下载 → 整理计划直通入库 `PeachVault` 正常后，即可归档下线旧 `peach-tidy` 容器。
