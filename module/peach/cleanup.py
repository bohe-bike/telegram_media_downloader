"""内容去重、Peach 点踩同步与可恢复的媒体删除。"""

from contextlib import closing
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
import time
from uuid import uuid4

from .classifier import IMAGE_EXTS, VIDEO_EXTS, index_companions
from .ledger import matches_asset, read_feedback, resolve_asset, storage_roots
from .transfer import DuplicateIndex, ScanProgress, file_sha256

TRASH = '.peach-tidy-trash'
RETENTION = 7 * 86400
GRACE = 120
SKIP_DIRS = {'$recycle.bin', 'system volume information', '@eadir', 'peach-tidy', 'peachvault'}
ARTWORK = {'poster', 'fanart', 'thumb', 'cover', 'folder', 'banner', 'logo', 'backdrop'}
ARTWORK_SUFFIXES = tuple(f'{separator}{name}' for name in ARTWORK for separator in ('-', '.', '_'))


def signature(attrs):
    return f'{attrs.st_dev}:{attrs.st_ino}:{attrs.st_size}:{attrs.st_mtime_ns}'


def regular_file(path: Path, root: Path):
    relative = path.relative_to(root)
    if not relative.parts or any(part.startswith('.') for part in relative.parts):
        raise ValueError('跳过隐藏文件或非法路径')
    attrs = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(attrs.st_mode) or path.resolve(strict=True) != path:
        raise ValueError('跳过符号链接或非普通文件')
    return attrs


@dataclass(frozen=True)
class Candidate:
    path: Path
    fingerprint: str
    size: int
    keeper: Path | None = None
    keeper_fingerprint: str = ''
    event: str | None = None
    group_id: str = ''
    dev_ino: tuple[int, int] = (0, 0)
    nlink: int = 1


def _source_label(path: Path, target_root: Path | None) -> str:
    if target_root is not None:
        try:
            path.relative_to(target_root)
            return '目标库'
        except ValueError:
            pass
    return '来源目录'


def duplicate_analysis(
    folders: list[Path],
    progress: ScanProgress,
    loose_root: Path,
    *,
    target_root: Path | None = None,
    file_index=None,
    force_recheck: bool = False,
    keep_overrides: dict[str, str] | None = None,
    skip_groups: set[str] | None = None,
):
    """按完整 SHA-256 分组查重，支持更换保留项、跳过整组、配套文件提示与硬链接空间估算。"""
    indices = {
        'video': DuplicateIndex(progress, file_index=file_index, kind='video', force_recheck=force_recheck),
        'image': DuplicateIndex(progress, file_index=file_index, kind='image', force_recheck=force_recheck),
    }
    known: dict[Path, tuple[os.stat_result, str, list[str]]] = {}
    group_members: dict[Path, list[Path]] = {}
    progress.stage = '查找重复文件'
    target_resolved = target_root.resolve() if target_root else None

    for folder in folders:
        progress.check_cancelled()
        if folder.is_symlink() or not folder.is_dir():
            continue
        for base, dirs, names in os.walk(folder):
            progress.check_cancelled()
            dirs[:] = [] if folder == loose_root else sorted(
                d for d in dirs if not d.startswith('.') and d.lower() not in SKIP_DIRS
            )
            progress.directories += 1
            files = [Path(base) / n for n in sorted(names) if not n.startswith('.')]
            videos = [p for p in files if p.suffix.lower() in VIDEO_EXTS]
            images = [p for p in files if p.suffix.lower() in IMAGE_EXTS]
            non_videos = [p for p in files if p.suffix.lower() not in VIDEO_EXTS]
            paired = index_companions(videos, non_videos) if videos else {}
            covers = {p for group in paired.values() for p in group if p.suffix.lower() in IMAGE_EXTS}
            for path in videos + images:
                progress.check_cancelled()
                kind = 'video' if path.suffix.lower() in VIDEO_EXTS else 'image'
                if kind == 'image' and (path in covers or path.stem.lower() in ARTWORK
                                        or path.stem.lower().endswith(ARTWORK_SUFFIXES)):
                    continue
                attrs = path.stat(follow_symlinks=False)
                if not stat.S_ISREG(attrs.st_mode) or not attrs.st_size or path in known:
                    continue
                progress.files += 1
                sidecar_names = [s.name for s in paired.get(path.stem.lower(), [])] if kind == 'video' else []
                known[path] = (attrs, signature(attrs), sidecar_names)
                keeper = indices[kind].find(path, attrs.st_size)
                if keeper:
                    if keeper not in group_members:
                        group_members[keeper] = [keeper]
                    group_members[keeper].append(path)

    overrides = keep_overrides or {}
    skipped_set = skip_groups or set()
    planned: list[Candidate] = []
    groups_summary: list[dict] = []
    inode_remove_counts: dict[tuple[int, int], int] = {}
    inode_meta: dict[tuple[int, int], tuple[int, int]] = {}

    for default_keeper, members in group_members.items():
        k_attrs = known[default_keeper][0]
        kind = 'video' if default_keeper.suffix.lower() in VIDEO_EXTS else 'image'
        if file_index is not None:
            group_hash = file_index.get_sha256(default_keeper, kind, force_recheck=False, progress=progress)
        else:
            group_hash = file_sha256(default_keeper, progress=progress)

        chosen_keeper = default_keeper
        reason = '优先保留目标库副本' if _source_label(default_keeper, target_resolved) == '目标库' else '优先保留首个有效副本'
        override_path = overrides.get(group_hash)
        if override_path:
            for m in members:
                if str(m) == override_path:
                    chosen_keeper = m
                    reason = '用户指定保留项'
                    break

        is_skipped = group_hash in skipped_set
        chosen_attrs, chosen_sig, _ = known[chosen_keeper]

        group_entries = []
        for m in members:
            m_attrs, m_sig, m_sidecars = known[m]
            is_keeper = (m == chosen_keeper)
            group_entries.append({
                'path': str(m),
                'size': m_attrs.st_size,
                'source': _source_label(m, target_resolved),
                'is_keeper': is_keeper,
                'nlink': m_attrs.st_nlink,
                'sidecars': m_sidecars,
            })
            if not is_skipped and not is_keeper:
                di = (m_attrs.st_dev, m_attrs.st_ino)
                inode_remove_counts[di] = inode_remove_counts.get(di, 0) + 1
                inode_meta[di] = (m_attrs.st_size, m_attrs.st_nlink)
                planned.append(Candidate(
                    m, m_sig, m_attrs.st_size, chosen_keeper, chosen_sig,
                    group_id=group_hash, dev_ino=di, nlink=m_attrs.st_nlink,
                ))

        groups_summary.append({
            'group_id': group_hash,
            'size': k_attrs.st_size,
            'skipped': is_skipped,
            'keeper': str(chosen_keeper),
            'reason': reason,
            'files': group_entries,
        })

    logical_bytes = sum(c.size for c in planned)
    reclaimable_bytes = 0
    shared_links = 0
    for di, remove_cnt in inode_remove_counts.items():
        fsize, nlink = inode_meta[di]
        if nlink <= remove_cnt:
            reclaimable_bytes += fsize
        else:
            shared_links += remove_cnt

    space = {
        'logical_bytes': logical_bytes,
        'reclaimable_bytes': reclaimable_bytes,
        'shared_links': shared_links,
        'group_count': len(groups_summary),
        'skipped_groups': sum(1 for g in groups_summary if g['skipped']),
    }
    return planned, groups_summary, space


def duplicate_files(
    folders: list[Path],
    progress: ScanProgress,
    loose_root: Path,
    *,
    file_index=None,
    force_recheck: bool = False,
):
    planned, _, _ = duplicate_analysis(
        folders, progress, loose_root, file_index=file_index, force_recheck=force_recheck
    )
    return planned


class Cleanup:
    def __init__(
        self,
        mounts,
        database,
        config,
        journal,
        file_index=None,
        *,
        extra_roots=None,
        extra_roots_provider=None,
    ):
        self.mounts = {prefix: path.resolve() for prefix, path in mounts.items()}
        self.database = database
        self.config = config
        self.journal = journal
        self.file_index = file_index
        self.extra_roots = [Path(p).resolve() for p in (extra_roots or []) if p]
        self.extra_roots_provider = extra_roots_provider
        self.auto_since = None

    def connect(self):
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.journal)
        db.row_factory = sqlite3.Row
        db.execute('''CREATE TABLE IF NOT EXISTS trash (
            id TEXT PRIMARY KEY, original TEXT NOT NULL, fingerprint TEXT NOT NULL,
            event TEXT UNIQUE, created REAL NOT NULL, state TEXT NOT NULL)''')
        return db

    def root(self, path):
        for directory in self.mounts.values():
            if path.is_relative_to(directory):
                return directory
        candidates = list(self.extra_roots)
        if self.extra_roots_provider is not None:
            try:
                for raw in self.extra_roots_provider() or []:
                    if raw:
                        candidates.append(Path(raw).resolve())
            except Exception:
                pass
        # 优先归入最外层的非根下载目录（如 /data/downloads/.peach-tidy-trash），避免在子目录散落隐藏回收站
        matched = [d for d in candidates if len(d.parts) > 1 and path.is_relative_to(d)]
        if matched:
            return min(matched, key=lambda d: len(d.parts))
        raise ValueError('路径超出允许的媒体目录')

    def enable_sync(self, now):
        with closing(self.connect()) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS sync (id INTEGER PRIMARY KEY, since REAL NOT NULL)')
            db.execute('INSERT OR IGNORE INTO sync VALUES (1, ?)', (now,))
            self.auto_since = db.execute('SELECT since FROM sync WHERE id=1').fetchone()[0]

    def dislikes(self, progress: ScanProgress, now: float, *, automatic=False):
        progress.stage = '读取 Peach 反馈'
        roots = storage_roots(self.config, self.mounts)
        rows = read_feedback(self.database)
        with closing(self.connect()) as db:
            handled = {r[0] for r in db.execute('SELECT event FROM trash WHERE event IS NOT NULL')}
        items = []
        pending = skipped = 0
        for row in rows:
            progress.files += 1
            stamp = row['feedback_at']
            event = f"{row['id']}:{stamp}"
            if event in handled:
                continue
            if not isinstance(stamp, (int, float)) or stamp <= 0:
                skipped += 1
                continue
            if automatic and (self.auto_since is None or stamp < self.auto_since):
                continue
            if stamp + GRACE > now:
                pending += 1
                continue
            path = resolve_asset(row, roots)
            extensions = VIDEO_EXTS if row['medium'] == 'video' else IMAGE_EXTS
            if not path or path.suffix.lower() not in extensions:
                skipped += 1
                continue
            try:
                attrs = regular_file(path, self.root(path))
            except (OSError, ValueError):
                skipped += 1
                continue
            if not matches_asset(row, attrs):
                skipped += 1
                continue
            items.append(Candidate(path, signature(attrs), attrs.st_size, event=event))
        return items, pending, skipped

    def archive_path(self, original, token):
        root = self.root(original)
        if len(token) != 32 or not all(c in '0123456789abcdef' for c in token):
            raise ValueError('无效回收记录')
        folder = root / TRASH
        folder.mkdir(mode=0o700, exist_ok=True)
        if folder.resolve(strict=True) != folder:
            raise ValueError('回收目录不能是链接')
        return folder / token

    def archive(self, db, item):
        attrs = regular_file(item.path, self.root(item.path))
        if signature(attrs) != item.fingerprint:
            raise ValueError('文件已变化')
        if item.keeper:
            kept = regular_file(item.keeper, self.root(item.keeper))
            if item.keeper == item.path or signature(kept) != item.keeper_fingerprint:
                raise ValueError('保留文件已变化')
        token = uuid4().hex
        dest = self.archive_path(item.path, token)
        with db:
            db.execute('INSERT INTO trash VALUES (?, ?, ?, ?, ?, ?)',
                       (token, str(item.path), item.fingerprint, item.event, time.time(), 'pending'))
        try:
            os.link(item.path, dest, follow_symlinks=False)
            if signature(dest.lstat()) != item.fingerprint or signature(item.path.lstat()) != item.fingerprint:
                raise ValueError('移动期间文件发生变化')
            if item.keeper:
                kept_after = regular_file(item.keeper, self.root(item.keeper))
                if item.keeper == item.path or signature(kept_after) != item.keeper_fingerprint:
                    raise ValueError('移动期间保留文件发生变化')
            item.path.unlink()
        except (OSError, ValueError):
            with db:
                db.execute('DELETE FROM trash WHERE id=?', (token,))
            if dest.exists() and item.path.exists() and dest.samefile(item.path):
                dest.unlink()
            raise
        with db:
            db.execute("UPDATE trash SET state='active' WHERE id=?", (token,))
        if self.file_index is not None:
            try:
                self.file_index.record_delete(item.path)
            except Exception:
                pass

    def recover(self):
        """启动时处理在建立链接、移除原件或还原过程中中断的记录。"""
        with closing(self.connect()) as db, db:
            rows = db.execute("SELECT * FROM trash WHERE state IN ('pending', 'restoring')").fetchall()
            for row in rows:
                original = Path(row['original'])
                token = row['id']
                archived = self.archive_path(original, token)
                if not original.exists() or signature(original.lstat()) != row['fingerprint']:
                    if archived.exists() and signature(archived.lstat()) == row['fingerprint']:
                        db.execute("UPDATE trash SET state='active' WHERE id=?", (token,))
                    continue
                if archived.exists():
                    if archived.is_symlink() or not archived.samefile(original):
                        continue
                    archived.unlink()
                if row['state'] == 'restoring':
                    db.execute("UPDATE trash SET state='restored' WHERE id=?", (token,))
                else:
                    db.execute('DELETE FROM trash WHERE id=?', (token,))

    def process(self, items, progress, *, execute, preview_id=None, automatic=False):
        digest = hashlib.sha256()
        for item in items:
            digest.update(repr(item).encode('utf-8'))
        preview = digest.hexdigest()
        result = {
            'planned': len(items), 'preview_id': preview, 'removed': 0, 'failed': 0,
            'bytes': sum(i.size for i in items), 'errors': [],
            'items': [{'path': str(i.path), 'keep': str(i.keeper) if i.keeper else None} for i in items[:100]],
        }
        if not execute:
            return result
        if not automatic and preview_id != preview:
            raise ValueError('待清理文件已变化，请重新预览')
        if any(item.event for item in items):
            active, _, _ = self.dislikes(progress, time.time(), automatic=automatic)
            if items != active:
                raise ValueError('Peach 反馈已变化，请重新预览')
        progress.stage = '移入回收站'
        progress.files = 0
        stopped_early = False
        with closing(self.connect()) as db:
            for item in items:
                if progress.is_cancelled():
                    stopped_early = True
                    break
                progress.files += 1
                try:
                    self.archive(db, item)
                    result['removed'] += 1
                except (OSError, ValueError) as exc:
                    result['failed'] += 1
                    if len(result['errors']) < 50:
                        result['errors'].append(f'{item.path} · {exc}')
        if stopped_early:
            result['stopped_early'] = True
            result['unprocessed'] = len(items) - result['removed'] - result['failed']
        return result

    def trash(self):
        with closing(self.connect()) as db:
            rows = db.execute("SELECT id, original, created, event IS NOT NULL AS disliked FROM trash "
                              "WHERE state IN ('active','pending') ORDER BY created DESC")
            return [dict(row) for row in rows]

    def restore(self, token):
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM trash WHERE id=? AND state IN ('active','pending')", (token,)).fetchone()
            if not row:
                raise ValueError('回收记录不存在')
            dest = Path(row['original'])
            source = self.archive_path(dest, token)
            if any(part.startswith('.') for part in dest.relative_to(self.root(dest)).parts):
                raise ValueError('恢复路径无效')
            if dest.resolve() != dest or signature(source.lstat()) != row['fingerprint']:
                raise ValueError('恢复路径或回收文件已变化')
            dest.parent.mkdir(parents=True, exist_ok=True)
            with db:
                db.execute("UPDATE trash SET state='restoring' WHERE id=?", (token,))
            try:
                os.link(source, dest, follow_symlinks=False)
            except OSError:
                with db:
                    db.execute("UPDATE trash SET state='active' WHERE id=?", (token,))
                raise
            source.unlink()
            with db:
                db.execute("UPDATE trash SET state='restored' WHERE id=?", (token,))
            if self.file_index is not None:
                try:
                    self.file_index.bump_root(dest)
                except Exception:
                    pass

    def purge(self, now):
        with closing(self.connect()) as db:
            rows = db.execute("SELECT * FROM trash WHERE state='active' AND created<=?", (now - RETENTION,)).fetchall()
            for row in rows:
                path = self.archive_path(Path(row['original']), row['id'])
                if path.exists():
                    if signature(path.lstat()) != row['fingerprint']:
                        continue
                    path.unlink()
                with db:
                    db.execute("UPDATE trash SET state='purged' WHERE id=?", (row['id'],))
