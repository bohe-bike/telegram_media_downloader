"""Peach 0.65 本地馆藏核对。仅读取文件属性与 Peach 已生成的资源同步报告。"""

from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import sqlite3
import stat
import time
from urllib.parse import urlsplit

from .ledger import locate_asset, read_ledger, storage_roots


LOCAL_ASSETS = """
    WITH personal AS (
        SELECT asset_id FROM asset_preference UNION SELECT asset_id FROM watch_queue
        UNION SELECT asset_id FROM playlist_item UNION SELECT asset_id FROM asset_quality_goal
        UNION SELECT asset_id FROM activity_event UNION SELECT asset_id FROM asset_tag_preference
    )
    SELECT path, disposal,
           (disposal IS NULL AND (rating IS NOT NULL OR coalesce(o_count, 0) > 0
            OR coalesce(play_count, 0) > 0 OR last_played IS NOT NULL
            OR id IN (SELECT asset_id FROM personal WHERE asset_id IS NOT NULL))) AS personal
      FROM asset WHERE location = 'local'
       AND (disposal IS NULL OR disposal IN ('trash', 'vanished'))
"""


def root_identity(root: Path):
    try:
        attrs = root.lstat()
        if stat.S_ISDIR(attrs.st_mode) and root.resolve(strict=True) == root:
            with os.scandir(root):
                return attrs.st_dev, attrs.st_ino
    except (OSError, RuntimeError):
        pass
    return None


def check_file(path: Path, root: Path, checked_dirs: dict) -> str:
    # 逐级排除符号链接。只有明确的 ENOENT 算缺失，权限或 I/O 错误单列。
    parent = root
    for part in path.relative_to(root).parts[:-1]:
        parent = parent / part
        if parent not in checked_dirs:
            try:
                checked_dirs[parent] = 'present' if stat.S_ISDIR(parent.lstat().st_mode) else 'unknown'
            except FileNotFoundError:
                checked_dirs[parent] = 'missing'
            except (OSError, ValueError):
                checked_dirs[parent] = 'unknown'
        if checked_dirs[parent] != 'present':
            return checked_dirs[parent]
    try:
        return 'present' if stat.S_ISREG(path.lstat().st_mode) else 'unknown'
    except FileNotFoundError:
        return 'missing'
    except (OSError, ValueError):
        return 'unknown'


def inspect_library(database, config, mounts, progress):
    progress.stage = '读取 Peach 本地馆藏'
    try:
        roots = storage_roots(config, mounts)
        rows = read_ledger(database, LOCAL_ASSETS)
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise ValueError('无法读取 Peach 馆藏，请检查配置、数据库挂载和版本') from exc

    groups = {directory: [] for _, directory in roots}
    unmapped = vanished = 0
    for row in rows:
        progress.check_cancelled()
        if row['disposal'] == 'vanished':
            vanished += 1
            continue
        match = locate_asset(row, roots) if row['path'] else None
        if match is None:
            unmapped += 1
            continue
        directory, path = match
        groups[directory].append((path, row['personal']))

    sources = []
    progress.stage = '核对本地路径'
    for root, records in groups.items():
        progress.check_cancelled()
        progress.directories += 1
        identity = root_identity(root)
        counts = dict(missing=0, personal=0, unknown=0)
        if identity is not None:
            checked_dirs = {}
            for path, personal in records:
                progress.check_cancelled()
                progress.files += 1
                state = check_file(path, root, checked_dirs)
                if state == 'missing':
                    counts['personal' if personal else 'missing'] += 1
                elif state == 'unknown':
                    counts['unknown'] += 1
        online = identity is not None and identity == root_identity(root)
        if not online:
            counts = dict(missing=0, personal=0, unknown=len(records))
        sources.append(dict(root=str(root), online=online, total=len(records), **counts))

    totals = {key: sum(s[key] for s in sources) for key in ('missing', 'personal', 'unknown')}
    return dict(created_at=time.time(), sources=sources, unmapped=unmapped,
                vanished=vanished, offline=sum(not s['online'] for s in sources), **totals)


def peach_base_url(value: str) -> str:
    value = value.strip().rstrip('/')
    if not value:
        return ''
    parts = urlsplit(value)
    if (parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment or '\\' in value or parts.port == 0):
        raise ValueError('PEACH_URL 需填写不含账号、密码或查询参数的 HTTP(S) 地址')
    return value


def read_cache_report(base_url: str, token_file: str):
    """只查询官方最近一次检查的状态，避免新扫描令用户正在确认的报告过期。"""
    if not token_file or not base_url:
        return {'status': 'unconfigured'}
    try:
        target = urlsplit(peach_base_url(base_url))
        token = Path(token_file).read_text(encoding='utf-8').strip()
        if not token:
            return {'status': 'unavailable'}
        transport = HTTPSConnection if target.scheme == 'https' else HTTPConnection
        conn = transport(target.hostname, target.port, timeout=4)
        try:
            conn.request('POST', target.path.rstrip('/') + '/api/resource-sync/scan',
                         body=json.dumps({'background': True, 'status_only': True}),
                         headers={'Content-Type': 'application/json', 'X-Token': token})
            response = conn.getresponse()
            if response.status != 200:
                return {'status': 'unavailable'}
            report = json.loads(response.read(1024 * 1024))
        finally:
            conn.close()
        if isinstance(report, dict):
            status = report.get('status')
            if status in ('idle', 'running', 'failed'):
                return {'status': status}
            if status == 'complete':
                if report.get('applied'):
                    return {'status': 'applied'}
                cache = report.get('cache')
                if isinstance(cache, dict) and all(type(cache.get(k)) is int and cache[k] >= 0
                                                   for k in ('files', 'bytes')):
                    return {'status': status, 'files': cache['files'], 'bytes': cache['bytes']}
    except (OSError, HTTPException, ValueError):
        pass
    return {'status': 'unavailable'}
