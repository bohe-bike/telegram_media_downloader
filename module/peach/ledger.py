"""Peach 0.65 本地反馈，只读访问 ledger.db 和存储根目录映射。"""

from contextlib import closing
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
import sqlite3
import tomllib


QUERY = """
    SELECT id, path, size, mtime, medium, feedback_at
      FROM asset AS a
     WHERE location = 'local' AND medium IN ('video','image')
       AND feedback = 'dislike' AND disposal IS NULL
       AND NOT EXISTS (SELECT 1 FROM asset_preference AS p
                         WHERE p.asset_id = a.id AND p.liked = 1)
     ORDER BY id
"""


def read_ledger(database: Path, statement: str):
    uri = database.resolve(strict=True).as_uri() + '?mode=ro'

    def query(url):
        with closing(sqlite3.connect(url, uri=True, timeout=2)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA query_only = ON')
            return connection.execute(statement).fetchall()

    try:
        return query(uri)
    except sqlite3.OperationalError:
        # 只读挂载下 SQLite 无法新建共享内存。仅在没有 WAL 且主库稳定时读快照。
        wal = database.with_name(database.name + '-wal')
        before = database.stat()
        if wal.exists():
            raise
        rows = query(uri + '&immutable=1')
        after = database.stat()
        if wal.exists() or (before.st_ino, before.st_mtime_ns) != (after.st_ino, after.st_mtime_ns):
            raise ValueError('Peach 正在更新数据库，稍后重试')
        return rows


def read_feedback(database: Path):
    return read_ledger(database, QUERY)


def storage_roots(config: Path, mounts: dict[str, Path]):
    with config.open('rb') as stream:
        entries = tomllib.load(stream).get('media', {}).get('storage_roots', {})
    roots = {}
    for entry in entries.values():
        if entry.get('location') != 'local' or not entry.get('root') or not entry.get('mount'):
            continue
        mount = PurePosixPath(entry['mount'])
        if '..' in mount.parts:
            continue
        for prefix, directory in mounts.items():
            if mount.is_relative_to(prefix):
                root = PureWindowsPath(entry['root'])
                dest = directory.joinpath(*mount.relative_to(prefix).parts)
                if root in roots and roots[root] != dest:
                    raise ValueError('Peach 存储根目录映射冲突')
                roots[root] = dest
    if not roots:
        raise ValueError('未找到 Peach 本地目录映射')
    return sorted(roots.items(), key=lambda item: len(item[0].parts), reverse=True)


def locate_asset(row, roots):
    path = PureWindowsPath(row['path'])
    if '..' in path.parts:
        return None
    for prefix, directory in roots:
        if path.is_relative_to(prefix):
            parts = path.relative_to(prefix).parts
            if not parts or any(p.startswith('.') or ':' in p for p in parts):
                return None
            return directory, directory.joinpath(*parts)
    return None


def resolve_asset(row, roots):
    match = locate_asset(row, roots)
    return match[1] if match else None


def matches_asset(row, attrs):
    return (attrs.st_size == row['size'] and attrs.st_size > 0
            and datetime.fromtimestamp(attrs.st_mtime).date().isoformat() == row['mtime']
            and attrs.st_mtime <= row['feedback_at'] + 1)
