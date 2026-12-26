#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
共享持久化文件索引（file_index.sqlite3）

为「文件整理」「媒体清理」「标签清洗」提供统一的文件元数据、文件头摘要、
完整 SHA-256 与 NFO 解析缓存，避免重复全盘读取大文件。
该数据库完全可重建，与业务日志（cleanup.sqlite3 / undo_log_*.csv）分离存放。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

ALGO_VERSION = 1
HEAD_THRESHOLD = 2 * 1024 * 1024
HEAD_BYTES = 64 * 1024


class FileIndex:
    """线程安全的 SQLite 文件索引，按挂载根与文件身份缓存哈希和 NFO 解析结果。"""

    def __init__(self, db_path: Path, roots: Optional[List[Path]] = None):
        self.db_path = db_path
        self.roots = [r.resolve() for r in (roots or [])]
        self._lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS files (
                    mount_root TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    abs_path TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    dev TEXT NOT NULL,
                    ino TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    ctime_ns INTEGER NOT NULL,
                    head_hash BLOB,
                    sha256 TEXT,
                    nfo_json TEXT,
                    algo_version INTEGER NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (mount_root, rel_path)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_files_abs ON files(abs_path)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_files_size_kind ON files(size, kind)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS roots (
                    mount_root TEXT PRIMARY KEY,
                    version INTEGER NOT NULL DEFAULT 1,
                    last_verified_at REAL,
                    trusted INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'unknown'
                )
                """
            )

    def _split_root(self, path: Path) -> Tuple[str, str, str]:
        resolved = path.resolve()
        for root in sorted(self.roots, key=lambda r: len(r.parts), reverse=True):
            try:
                rel = resolved.relative_to(root)
                return str(root), str(rel).replace("\\", "/"), str(resolved)
            except ValueError:
                continue
        parent = resolved.parent
        return str(parent), resolved.name, str(resolved)

    @staticmethod
    def _matches_stat(row: sqlite3.Row, attrs: os.stat_result) -> bool:
        return (
            row["algo_version"] == ALGO_VERSION
            and str(row["dev"]) == str(attrs.st_dev)
            and str(row["ino"]) == str(attrs.st_ino)
            and row["size"] == attrs.st_size
            and row["mtime_ns"] == attrs.st_mtime_ns
            and row["ctime_ns"] == attrs.st_ctime_ns
        )

    def get_root_versions(self, roots: Optional[List[Path]] = None) -> Dict[str, int]:
        targets = [str(r.resolve()) for r in (roots or self.roots)]
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT mount_root, version FROM roots").fetchall()
            mapping = {r["mount_root"]: r["version"] for r in rows}
        return {t: mapping.get(t, 0) for t in targets}

    def bump_root(self, path: Path, *, trusted: bool = True) -> None:
        mount_root, _, _ = self._split_root(path)
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO roots(mount_root, version, last_verified_at, trusted, status)
                VALUES (?, 1, ?, ?, 'ready')
                ON CONFLICT(mount_root) DO UPDATE SET
                    version = version + 1,
                    last_verified_at = excluded.last_verified_at,
                    trusted = excluded.trusted,
                    status = 'ready'
                """,
                (mount_root, now, 1 if trusted else 0),
            )

    def mark_root_verified(self, root: Path, *, status: str = "ready") -> None:
        key = str(root.resolve())
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO roots(mount_root, version, last_verified_at, trusted, status)
                VALUES (?, 1, ?, ?, ?)
                ON CONFLICT(mount_root) DO UPDATE SET
                    last_verified_at = excluded.last_verified_at,
                    trusted = excluded.trusted,
                    status = excluded.status
                """,
                (key, now, 1 if status == "ready" else 0, status),
            )

    def lookup(self, path: Path, attrs: os.stat_result) -> Optional[Dict[str, Any]]:
        mount_root, rel_path, _ = self._split_root(path)
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM files WHERE mount_root = ? AND rel_path = ?",
                (mount_root, rel_path),
            ).fetchone()
        if row and self._matches_stat(row, attrs):
            return dict(row)
        return None

    def upsert_file(
        self,
        path: Path,
        kind: str,
        attrs: os.stat_result,
        *,
        head_hash: Optional[bytes] = None,
        sha256: Optional[str] = None,
        nfo_json: Optional[str] = None,
    ) -> None:
        mount_root, rel_path, abs_path = self._split_root(path)
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT * FROM files WHERE mount_root = ? AND rel_path = ?",
                (mount_root, rel_path),
            ).fetchone()
            if existing and self._matches_stat(existing, attrs):
                new_head = head_hash if head_hash is not None else existing["head_hash"]
                new_sha = sha256 if sha256 is not None else existing["sha256"]
                new_nfo = nfo_json if nfo_json is not None else existing["nfo_json"]
            else:
                new_head = head_hash
                new_sha = sha256
                new_nfo = nfo_json
            conn.execute(
                """
                INSERT INTO files(
                    mount_root, rel_path, abs_path, kind, dev, ino, size,
                    mtime_ns, ctime_ns, head_hash, sha256, nfo_json, algo_version, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mount_root, rel_path) DO UPDATE SET
                    abs_path = excluded.abs_path,
                    kind = excluded.kind,
                    dev = excluded.dev,
                    ino = excluded.ino,
                    size = excluded.size,
                    mtime_ns = excluded.mtime_ns,
                    ctime_ns = excluded.ctime_ns,
                    head_hash = excluded.head_hash,
                    sha256 = excluded.sha256,
                    nfo_json = excluded.nfo_json,
                    algo_version = excluded.algo_version,
                    updated_at = excluded.updated_at
                """,
                (
                    mount_root, rel_path, abs_path, kind,
                    str(attrs.st_dev), str(attrs.st_ino), attrs.st_size,
                    attrs.st_mtime_ns, attrs.st_ctime_ns,
                    new_head, new_sha, new_nfo, ALGO_VERSION, now,
                ),
            )

    def get_head_hash(
        self,
        path: Path,
        kind: str,
        *,
        force_recheck: bool = False,
        progress: Any = None,
    ) -> bytes:
        attrs = path.stat(follow_symlinks=False)
        if not stat.S_ISREG(attrs.st_mode):
            raise ValueError("非普通文件，跳过摘要计算")
        if attrs.st_size < HEAD_THRESHOLD:
            return b""
        if not force_recheck:
            cached = self.lookup(path, attrs)
            if cached and cached["head_hash"] is not None:
                if progress is not None and hasattr(progress, "cache_hits"):
                    progress.cache_hits += 1
                return bytes(cached["head_hash"])
        if progress is not None and hasattr(progress, "check_cancelled"):
            progress.check_cancelled()
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            prefix = stream.read(HEAD_BYTES)
            after_fd = os.fstat(stream.fileno())
        if progress is not None and hasattr(progress, "bytes_read"):
            progress.bytes_read += len(prefix)
        digest = hashlib.sha256(prefix).digest()
        after = path.stat(follow_symlinks=False)
        if (
            (before.st_size, before.st_mtime_ns) == (after_fd.st_size, after_fd.st_mtime_ns)
            and (attrs.st_dev, attrs.st_ino, attrs.st_size, attrs.st_mtime_ns)
            == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        ):
            self.upsert_file(path, kind, after, head_hash=digest)
        return digest

    def get_sha256(
        self,
        path: Path,
        kind: str,
        *,
        force_recheck: bool = False,
        progress: Any = None,
        chunk_size: int = 1024 * 1024,
    ) -> str:
        attrs = path.stat(follow_symlinks=False)
        if not stat.S_ISREG(attrs.st_mode):
            raise ValueError("非普通文件，跳过完整校验")
        if not force_recheck:
            cached = self.lookup(path, attrs)
            if cached and cached["sha256"]:
                if progress is not None and hasattr(progress, "cache_hits"):
                    progress.cache_hits += 1
                return str(cached["sha256"])

        h = hashlib.sha256()
        head_digest: Optional[bytes] = None
        first_chunk = True
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            while True:
                if progress is not None and hasattr(progress, "check_cancelled"):
                    progress.check_cancelled()
                chunk = stream.read(chunk_size)
                if not chunk:
                    break
                if first_chunk and before.st_size >= HEAD_THRESHOLD:
                    head_digest = hashlib.sha256(chunk[:HEAD_BYTES]).digest()
                first_chunk = False
                h.update(chunk)
                if progress is not None and hasattr(progress, "bytes_read"):
                    progress.bytes_read += len(chunk)
            after_fd = os.fstat(stream.fileno())

        digest = h.hexdigest()
        after = path.stat(follow_symlinks=False)
        if (
            (before.st_size, before.st_mtime_ns) == (after_fd.st_size, after_fd.st_mtime_ns)
            and (attrs.st_dev, attrs.st_ino, attrs.st_size, attrs.st_mtime_ns)
            == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        ):
            self.upsert_file(path, kind, after, head_hash=head_digest, sha256=digest)
        return digest

    def get_nfo_parsed(
        self,
        path: Path,
        parser: Callable[[Path], Dict[str, Any]],
        *,
        force_recheck: bool = False,
        progress: Any = None,
    ) -> Dict[str, Any]:
        attrs = path.stat(follow_symlinks=False)
        if not force_recheck:
            cached = self.lookup(path, attrs)
            if cached and cached["nfo_json"]:
                if progress is not None and hasattr(progress, "cache_hits"):
                    progress.cache_hits += 1
                try:
                    return json.loads(cached["nfo_json"])
                except ValueError:
                    pass
        if progress is not None and hasattr(progress, "check_cancelled"):
            progress.check_cancelled()
        parsed = parser(path)
        self.upsert_file(path, "nfo", attrs, nfo_json=json.dumps(parsed, ensure_ascii=False))
        return parsed

    def record_move(self, src: Path, dst: Path) -> None:
        """移动文件后将原缓存摘要迁移到新路径，避免下次重新哈希。"""
        src_root, src_rel, _ = self._split_root(src)
        dst_root, dst_rel, dst_abs = self._split_root(dst)
        try:
            attrs = dst.stat(follow_symlinks=False)
        except OSError:
            self.record_delete(src)
            return
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            old = conn.execute(
                "SELECT kind, head_hash, sha256, nfo_json FROM files WHERE mount_root = ? AND rel_path = ?",
                (src_root, src_rel),
            ).fetchone()
            conn.execute(
                "DELETE FROM files WHERE mount_root = ? AND rel_path = ?",
                (src_root, src_rel),
            )
            if old:
                conn.execute(
                    """
                    INSERT INTO files(
                        mount_root, rel_path, abs_path, kind, dev, ino, size,
                        mtime_ns, ctime_ns, head_hash, sha256, nfo_json, algo_version, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(mount_root, rel_path) DO UPDATE SET
                        abs_path = excluded.abs_path,
                        dev = excluded.dev,
                        ino = excluded.ino,
                        size = excluded.size,
                        mtime_ns = excluded.mtime_ns,
                        ctime_ns = excluded.ctime_ns,
                        head_hash = excluded.head_hash,
                        sha256 = excluded.sha256,
                        nfo_json = excluded.nfo_json,
                        algo_version = excluded.algo_version,
                        updated_at = excluded.updated_at
                    """,
                    (
                        dst_root, dst_rel, dst_abs, old["kind"],
                        str(attrs.st_dev), str(attrs.st_ino), attrs.st_size,
                        attrs.st_mtime_ns, attrs.st_ctime_ns,
                        old["head_hash"], old["sha256"], old["nfo_json"],
                        ALGO_VERSION, now,
                    ),
                )
        self.bump_root(src)
        if dst_root != src_root:
            self.bump_root(dst)

    def record_delete(self, path: Path) -> None:
        mount_root, rel_path, _ = self._split_root(path)
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                "DELETE FROM files WHERE mount_root = ? AND rel_path = ?",
                (mount_root, rel_path),
            )
        self.bump_root(path)

    def record_nfo_write(self, path: Path) -> None:
        mount_root, rel_path, _ = self._split_root(path)
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE files SET nfo_json = NULL WHERE mount_root = ? AND rel_path = ?",
                (mount_root, rel_path),
            )
        self.bump_root(path)

    def stats(self) -> Dict[str, Any]:
        with self._lock, closing(self._connect()) as conn:
            total = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            hashed = conn.execute("SELECT COUNT(*) FROM files WHERE sha256 IS NOT NULL").fetchone()[0]
            nfos = conn.execute("SELECT COUNT(*) FROM files WHERE nfo_json IS NOT NULL").fetchone()[0]
            roots = [dict(r) for r in conn.execute("SELECT * FROM roots ORDER BY mount_root").fetchall()]
        return {"indexed_files": total, "hashed_files": hashed, "cached_nfos": nfos, "roots": roots}
