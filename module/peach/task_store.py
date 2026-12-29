#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
任务持久化与独立预览存储（tasks.sqlite3）

支持：
1. 持久化任务记录（进程重启后自动将未完成的 running 任务标为 interrupted）。
2. 按功能与模式独立保存最近一次成功预览（organize、cleanup:duplicate、cleanup:dislike、clean-tags），
   包括零结果预览，支持分页读取完整明细（突破前 100 条限制）。
3. 预览失效控制：仅使受影响的功能槽位失效，不互相清空。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional, Set


def preview_slot(kind: str, mode: str = "") -> str:
    return f"{kind}:{mode}" if mode else kind


class TaskStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path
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
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT '',
                    execute INTEGER NOT NULL DEFAULT 0,
                    scope_key TEXT NOT NULL DEFAULT '',
                    options_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL,
                    stage TEXT NOT NULL DEFAULT '',
                    directories INTEGER NOT NULL DEFAULT 0,
                    files INTEGER NOT NULL DEFAULT 0,
                    bytes_read INTEGER NOT NULL DEFAULT 0,
                    cache_hits INTEGER NOT NULL DEFAULT 0,
                    started_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    finished_at REAL,
                    result_json TEXT,
                    error TEXT
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_started ON tasks(started_at DESC)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS previews (
                    slot TEXT PRIMARY KEY,
                    task_id TEXT,
                    preview_id TEXT,
                    scope_key TEXT NOT NULL,
                    options_json TEXT NOT NULL,
                    index_versions_json TEXT NOT NULL,
                    rules_version TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    stale INTEGER NOT NULL DEFAULT 0,
                    summary_json TEXT NOT NULL,
                    items_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS move_journal (
                    task_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    src TEXT NOT NULL,
                    dst TEXT NOT NULL,
                    temp_path TEXT NOT NULL DEFAULT '',
                    src_dev TEXT NOT NULL DEFAULT '',
                    src_ino TEXT NOT NULL DEFAULT '',
                    src_size INTEGER NOT NULL DEFAULT 0,
                    src_mtime_ns INTEGER NOT NULL DEFAULT 0,
                    dst_dev TEXT NOT NULL DEFAULT '',
                    dst_ino TEXT NOT NULL DEFAULT '',
                    move_mode TEXT NOT NULL DEFAULT '',
                    stage TEXT NOT NULL,
                    undo_log TEXT NOT NULL DEFAULT '',
                    undo_log_name TEXT NOT NULL DEFAULT '',
                    group_key TEXT NOT NULL DEFAULT '',
                    dst_size INTEGER NOT NULL DEFAULT 0,
                    dst_mtime_ns INTEGER NOT NULL DEFAULT 0,
                    error TEXT NOT NULL DEFAULT '',
                    meta_json TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (task_id, seq)
                )
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(move_journal)").fetchall()}
            if "meta_json" not in cols:
                conn.execute("ALTER TABLE move_journal ADD COLUMN meta_json TEXT NOT NULL DEFAULT ''")
            if "undo_log_name" not in cols:
                conn.execute("ALTER TABLE move_journal ADD COLUMN undo_log_name TEXT NOT NULL DEFAULT ''")
            if "group_key" not in cols:
                conn.execute("ALTER TABLE move_journal ADD COLUMN group_key TEXT NOT NULL DEFAULT ''")
            if "dst_size" not in cols:
                conn.execute("ALTER TABLE move_journal ADD COLUMN dst_size INTEGER NOT NULL DEFAULT 0")
            if "dst_mtime_ns" not in cols:
                conn.execute("ALTER TABLE move_journal ADD COLUMN dst_mtime_ns INTEGER NOT NULL DEFAULT 0")
            # 回填旧库的日志文件名索引列（同时兼容 POSIX 与 Windows 路径）
            missing_names = conn.execute(
                "SELECT task_id, seq, undo_log FROM move_journal WHERE undo_log != '' AND undo_log_name = ''"
            ).fetchall()
            for r in missing_names:
                conn.execute(
                    "UPDATE move_journal SET undo_log_name = ? WHERE task_id = ? AND seq = ?",
                    (Path(str(r["undo_log"])).name, r["task_id"], r["seq"]),
                )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_move_journal_stage ON move_journal(stage)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_move_journal_exact ON move_journal(undo_log, dst, src, updated_at DESC)"
            )
            conn.execute("DROP INDEX IF EXISTS idx_move_journal_lookup")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_move_journal_lookup ON move_journal(undo_log_name, dst, src, updated_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_move_journal_group ON move_journal(undo_log_name, group_key)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS undo_journal (
                    undo_log_name TEXT NOT NULL,
                    group_key TEXT NOT NULL,
                    item_seq INTEGER NOT NULL,
                    row_key TEXT NOT NULL DEFAULT '',
                    src_cur TEXT NOT NULL,
                    dst_orig TEXT NOT NULL,
                    src_dev TEXT NOT NULL DEFAULT '',
                    src_ino TEXT NOT NULL DEFAULT '',
                    src_size INTEGER NOT NULL DEFAULT 0,
                    src_mtime_ns INTEGER NOT NULL DEFAULT 0,
                    dst_dev TEXT NOT NULL DEFAULT '',
                    dst_ino TEXT NOT NULL DEFAULT '',
                    dst_size INTEGER NOT NULL DEFAULT 0,
                    dst_mtime_ns INTEGER NOT NULL DEFAULT 0,
                    stage TEXT NOT NULL,
                    is_video INTEGER NOT NULL DEFAULT 0,
                    code_review INTEGER NOT NULL DEFAULT 0,
                    prev_meta_json TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (undo_log_name, group_key, item_seq)
                )
                """
            )
            ucols = {r["name"] for r in conn.execute("PRAGMA table_info(undo_journal)").fetchall()}
            for cname, cdef in (
                ("src_dev", "TEXT NOT NULL DEFAULT ''"),
                ("src_ino", "TEXT NOT NULL DEFAULT ''"),
                ("src_size", "INTEGER NOT NULL DEFAULT 0"),
                ("src_mtime_ns", "INTEGER NOT NULL DEFAULT 0"),
                ("dst_dev", "TEXT NOT NULL DEFAULT ''"),
                ("dst_ino", "TEXT NOT NULL DEFAULT ''"),
                ("dst_size", "INTEGER NOT NULL DEFAULT 0"),
                ("dst_mtime_ns", "INTEGER NOT NULL DEFAULT 0"),
                ("prev_meta_json", "TEXT NOT NULL DEFAULT ''"),
            ):
                if cname not in ucols:
                    conn.execute(f"ALTER TABLE undo_journal ADD COLUMN {cname} {cdef}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_undo_journal_stage ON undo_journal(stage)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS undo_batches (
                    undo_log_name TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    completed INTEGER NOT NULL DEFAULT 0,
                    restored_rows_json TEXT NOT NULL DEFAULT '[]',
                    missing_rows_json TEXT NOT NULL DEFAULT '[]',
                    needs_review_rows_json TEXT NOT NULL DEFAULT '[]',
                    restored INTEGER NOT NULL DEFAULT 0,
                    failed INTEGER NOT NULL DEFAULT 0,
                    origin TEXT NOT NULL DEFAULT '',
                    undone_at REAL,
                    updated_at REAL NOT NULL
                )
                """
            )
            ubcols = {r["name"] for r in conn.execute("PRAGMA table_info(undo_batches)").fetchall()}
            if "origin" not in ubcols:
                conn.execute("ALTER TABLE undo_batches ADD COLUMN origin TEXT NOT NULL DEFAULT ''")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS root_identities (
                    root_path TEXT PRIMARY KEY,
                    dev TEXT NOT NULL,
                    ino TEXT NOT NULL,
                    sentinel TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS batch_root_identities (
                    undo_log_name TEXT NOT NULL,
                    root_path TEXT NOT NULL,
                    dev TEXT NOT NULL,
                    ino TEXT NOT NULL,
                    sentinel TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    PRIMARY KEY (undo_log_name, root_path)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS file_mutations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    prev_dev TEXT NOT NULL DEFAULT '',
                    prev_ino TEXT NOT NULL DEFAULT '',
                    prev_size INTEGER NOT NULL DEFAULT 0,
                    prev_mtime_ns INTEGER NOT NULL DEFAULT 0,
                    new_dev TEXT NOT NULL DEFAULT '',
                    new_ino TEXT NOT NULL DEFAULT '',
                    new_size INTEGER NOT NULL DEFAULT 0,
                    new_mtime_ns INTEGER NOT NULL DEFAULT 0,
                    backup_path TEXT NOT NULL DEFAULT '',
                    backup_dev TEXT NOT NULL DEFAULT '',
                    backup_ino TEXT NOT NULL DEFAULT '',
                    backup_size INTEGER NOT NULL DEFAULT 0,
                    backup_mtime_ns INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_file_mutations_path ON file_mutations(path)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS archive_metadata (
                    current_path TEXT PRIMARY KEY,
                    original_path TEXT NOT NULL DEFAULT '',
                    source_tag TEXT NOT NULL DEFAULT '',
                    channel_folder TEXT NOT NULL DEFAULT '',
                    source_name TEXT NOT NULL DEFAULT '',
                    extra_hint TEXT NOT NULL DEFAULT '',
                    detected_code TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    manual_override INTEGER NOT NULL DEFAULT 0,
                    dst_dev TEXT NOT NULL DEFAULT '',
                    dst_ino TEXT NOT NULL DEFAULT '',
                    dst_size INTEGER NOT NULL DEFAULT 0,
                    dst_mtime_ns INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS inbox_meta (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS inbox_items (
                    item_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL DEFAULT 0,
                    rel_path TEXT NOT NULL,
                    parent_rel TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    dev TEXT NOT NULL DEFAULT '',
                    ino TEXT NOT NULL DEFAULT '',
                    size INTEGER NOT NULL DEFAULT 0,
                    mtime_ns INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_inbox_items_parent ON inbox_items(parent_rel)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS inbox_executions (
                    preview_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL DEFAULT '',
                    undo_log_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'running',
                    result_json TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS inbox_draft (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    version INTEGER NOT NULL DEFAULT 0,
                    draft_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS inbox_preview_rows (
                    preview_id TEXT PRIMARY KEY,
                    rows_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_archive_metadata_orig ON archive_metadata(original_path)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS library_meta (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS library_items (
                    item_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL DEFAULT 0,
                    category TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    parent_rel TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    dev TEXT NOT NULL DEFAULT '',
                    ino TEXT NOT NULL DEFAULT '',
                    size INTEGER NOT NULL DEFAULT 0,
                    mtime_ns INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_library_items_cat_parent ON library_items(category, parent_rel)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS library_batch_links (
                    batch_name TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    orig_path TEXT NOT NULL DEFAULT '',
                    current_path TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (batch_name, item_id)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_library_batch_links_item ON library_batch_links(item_id)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS library_review_decisions (
                    item_id TEXT PRIMARY KEY,
                    decision TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    dev TEXT NOT NULL DEFAULT '',
                    ino TEXT NOT NULL DEFAULT '',
                    size INTEGER NOT NULL DEFAULT 0,
                    mtime_ns INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS library_draft (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    version INTEGER NOT NULL DEFAULT 0,
                    draft_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS library_preview_rows (
                    preview_id TEXT PRIMARY KEY,
                    rows_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS library_executions (
                    preview_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL DEFAULT '',
                    undo_log_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'running',
                    result_json TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )

    def recover_on_startup(self) -> int:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            rows = conn.execute("SELECT id, execute FROM tasks WHERE status = 'running'").fetchall()
            for row in rows:
                msg = (
                    "进程重启中断，请核对回滚记录或回收站状态"
                    if row["execute"]
                    else "进程重启中断，可重新触发预览（已完成的文件哈希已缓存）"
                )
                conn.execute(
                    "UPDATE tasks SET status = 'interrupted', finished_at = ?, updated_at = ?, error = ? WHERE id = ?",
                    (now, now, msg, row["id"]),
                )
            return len(rows)

    def create_task(
        self,
        task_id: str,
        *,
        kind: str,
        mode: str,
        execute: bool,
        scope_key: str,
        options: Dict[str, Any],
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO tasks(
                    id, kind, mode, execute, scope_key, options_json,
                    status, stage, started_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'running', '准备任务', ?, ?)
                """,
                (
                    task_id, kind, mode, 1 if execute else 0,
                    scope_key, json.dumps(options, ensure_ascii=False), now, now,
                ),
            )
            conn.execute(
                """
                DELETE FROM tasks WHERE id NOT IN (
                    SELECT id FROM tasks ORDER BY started_at DESC LIMIT 100
                )
                """
            )

    def update_progress(
        self,
        task_id: str,
        *,
        stage: str,
        directories: int,
        files: int,
        bytes_read: int,
        cache_hits: int,
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                UPDATE tasks
                   SET stage = ?, directories = ?, files = ?, bytes_read = ?, cache_hits = ?, updated_at = ?
                 WHERE id = ? AND status = 'running'
                """,
                (stage, directories, files, bytes_read, cache_hits, now, task_id),
            )

    def finish_task(
        self,
        task_id: str,
        *,
        status: str,
        stage: str = "",
        directories: int = 0,
        files: int = 0,
        bytes_read: int = 0,
        cache_hits: int = 0,
        result: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                UPDATE tasks
                   SET status = ?, stage = ?, directories = ?, files = ?, bytes_read = ?,
                       cache_hits = ?, updated_at = ?, finished_at = ?, result_json = ?, error = ?
                 WHERE id = ?
                """,
                (
                    status, stage, directories, files, bytes_read, cache_hits,
                    now, now,
                    json.dumps(result, ensure_ascii=False) if result is not None else None,
                    error, task_id,
                ),
            )

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return None
        return self._format_task(row)

    def list_recent_tasks(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM tasks ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._format_task(r, include_result=False) for r in rows]

    @staticmethod
    def _format_task(row: sqlite3.Row, *, include_result: bool = True) -> Dict[str, Any]:
        item: Dict[str, Any] = {
            "id": row["id"],
            "kind": row["kind"],
            "mode": row["mode"],
            "execute": bool(row["execute"]),
            "scope_key": row["scope_key"],
            "options": json.loads(row["options_json"] or "{}"),
            "status": row["status"],
            "stage": row["stage"],
            "directories": row["directories"],
            "files": row["files"],
            "bytes_read": row["bytes_read"],
            "cache_hits": row["cache_hits"],
            "started_at": row["started_at"],
            "updated_at": row["updated_at"],
            "finished_at": row["finished_at"],
            "error": row["error"],
        }
        if include_result and row["result_json"]:
            try:
                item["result"] = json.loads(row["result_json"])
            except ValueError:
                item["result"] = None
        return item

    def save_preview(
        self,
        *,
        slot: str,
        task_id: str,
        preview_id: str,
        scope_key: str,
        options: Dict[str, Any],
        index_versions: Dict[str, int],
        rules_version: str,
        summary: Dict[str, Any],
        items: List[Dict[str, Any]],
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO previews(
                    slot, task_id, preview_id, scope_key, options_json,
                    index_versions_json, rules_version, created_at, stale, summary_json, items_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(slot) DO UPDATE SET
                    task_id = excluded.task_id,
                    preview_id = excluded.preview_id,
                    scope_key = excluded.scope_key,
                    options_json = excluded.options_json,
                    index_versions_json = excluded.index_versions_json,
                    rules_version = excluded.rules_version,
                    created_at = excluded.created_at,
                    stale = 0,
                    summary_json = excluded.summary_json,
                    items_json = excluded.items_json
                """,
                (
                    slot, task_id, preview_id, scope_key,
                    json.dumps(options, ensure_ascii=False),
                    json.dumps(index_versions, ensure_ascii=False),
                    rules_version, now,
                    json.dumps(summary, ensure_ascii=False),
                    json.dumps(items, ensure_ascii=False),
                ),
            )

    def get_preview(self, slot: str, *, include_items: bool = False) -> Optional[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM previews WHERE slot = ?", (slot,)).fetchone()
        if not row:
            return None
        summary = json.loads(row["summary_json"])
        data = {
            "slot": row["slot"],
            "task_id": row["task_id"],
            "preview_id": row["preview_id"],
            "scope_key": row["scope_key"],
            "options": json.loads(row["options_json"]),
            "index_versions": json.loads(row["index_versions_json"]),
            "rules_version": row["rules_version"],
            "created_at": row["created_at"],
            "stale": bool(row["stale"]),
            "summary": summary,
        }
        if include_items:
            data["items"] = json.loads(row["items_json"])
        return data

    def get_preview_items(self, slot: str, offset: int = 0, limit: int = 100, *, category: str = "") -> Dict[str, Any]:
        offset = max(0, offset)
        limit = max(1, min(limit, 500))
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT preview_id, items_json, created_at, stale FROM previews WHERE slot = ?", (slot,)).fetchone()
        if not row:
            return {"slot": slot, "total": 0, "offset": offset, "limit": limit, "items": []}
        all_items = json.loads(row["items_json"])
        if category:
            all_items = [item for item in all_items if item.get("category") == category]
        return {
            "slot": slot,
            "preview_id": row["preview_id"],
            "category": category,
            "total": len(all_items),
            "offset": offset,
            "limit": limit,
            "stale": bool(row["stale"]),
            "created_at": row["created_at"],
            "items": all_items[offset:offset + limit],
        }

    def get_preview_video_groups(self, slot: str, *, category: str = "") -> Dict[str, Any]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT preview_id, items_json, stale FROM previews WHERE slot = ?",
                (slot,),
            ).fetchone()
        if not row:
            return {"slot": slot, "preview_id": "", "category": category, "stale": True, "total": 0, "videos": []}
        videos: List[str] = []
        seen = set()
        for item in json.loads(row["items_json"]):
            if item.get("status") != "PLANNED":
                continue
            group = item.get("video_group") or ""
            if not group or group != item.get("src"):
                continue
            if category and item.get("category") != category:
                continue
            if group not in seen:
                seen.add(group)
                videos.append(group)
        return {
            "slot": slot,
            "preview_id": row["preview_id"],
            "category": category,
            "stale": bool(row["stale"]),
            "total": len(videos),
            "videos": videos,
        }

    def list_previews(self) -> Dict[str, Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM previews").fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            out[row["slot"]] = {
                "slot": row["slot"],
                "task_id": row["task_id"],
                "preview_id": row["preview_id"],
                "scope_key": row["scope_key"],
                "options": json.loads(row["options_json"]),
                "index_versions": json.loads(row["index_versions_json"]),
                "rules_version": row["rules_version"],
                "created_at": row["created_at"],
                "stale": bool(row["stale"]),
                "result": json.loads(row["summary_json"]),
            }
        return out

    def mark_stale(self, slots: Optional[List[str]] = None) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            if slots:
                placeholders = ",".join("?" for _ in slots)
                conn.execute(f"UPDATE previews SET stale = 1 WHERE slot IN ({placeholders})", slots)
            else:
                conn.execute("UPDATE previews SET stale = 1")

    def journal_intent(
        self,
        task_id: str,
        seq: int,
        *,
        src: str,
        dst: str,
        src_dev: str,
        src_ino: str,
        src_size: int,
        src_mtime_ns: int,
        undo_log: str,
        group_key: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        now = time.time()
        meta_json = json.dumps(meta, ensure_ascii=False) if meta else ""
        undo_log_name = Path(undo_log).name if undo_log else ""
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO move_journal(
                    task_id, seq, src, dst, src_dev, src_ino, src_size, src_mtime_ns,
                    stage, undo_log, undo_log_name, group_key, meta_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'intent', ?, ?, ?, ?, ?)
                ON CONFLICT(task_id, seq) DO UPDATE SET
                    stage = 'intent',
                    error = '',
                    undo_log_name = excluded.undo_log_name,
                    group_key = CASE WHEN excluded.group_key != '' THEN excluded.group_key ELSE move_journal.group_key END,
                    meta_json = CASE WHEN excluded.meta_json != '' THEN excluded.meta_json ELSE move_journal.meta_json END,
                    updated_at = excluded.updated_at
                """,
                (
                    task_id, seq, src, dst, src_dev, src_ino, src_size, src_mtime_ns,
                    undo_log, undo_log_name, group_key, meta_json, now,
                ),
            )

    def journal_update(
        self,
        task_id: str,
        seq: int,
        *,
        stage: str,
        temp_path: Optional[str] = None,
        dst_dev: Optional[str] = None,
        dst_ino: Optional[str] = None,
        dst_size: Optional[int] = None,
        dst_mtime_ns: Optional[int] = None,
        move_mode: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        now = time.time()
        sets = ["stage = ?", "updated_at = ?"]
        vals: List[Any] = [stage, now]
        if temp_path is not None:
            sets.append("temp_path = ?")
            vals.append(temp_path)
        if dst_dev is not None:
            sets.append("dst_dev = ?")
            vals.append(dst_dev)
        if dst_ino is not None:
            sets.append("dst_ino = ?")
            vals.append(dst_ino)
        if dst_size is not None:
            sets.append("dst_size = ?")
            vals.append(int(dst_size))
        if dst_mtime_ns is not None:
            sets.append("dst_mtime_ns = ?")
            vals.append(int(dst_mtime_ns))
        if move_mode is not None:
            sets.append("move_mode = ?")
            vals.append(move_mode)
        if error is not None:
            sets.append("error = ?")
            vals.append(error)
        vals.extend([task_id, seq])
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                f"UPDATE move_journal SET {', '.join(sets)} WHERE task_id = ? AND seq = ?",
                vals,
            )

    def list_incomplete_journal(self) -> List[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT * FROM move_journal
                 WHERE stage IN ('intent', 'copying', 'published', 'both_exist_matched', 'manual_review')
                 ORDER BY updated_at DESC, seq ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def next_journal_seq(self, task_id: str) -> int:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM move_journal WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            return int(row[0]) if row else 1

    def journal_summary(self) -> Dict[str, int]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT stage, COUNT(*) AS cnt FROM move_journal WHERE stage != 'committed' GROUP BY stage"
            ).fetchall()
        return {r["stage"]: r["cnt"] for r in rows}

    def lookup_journal_identity(
        self,
        undo_log: str,
        dst: str,
        src: str,
        *,
        raw_dst: str = "",
        raw_src: str = "",
    ) -> Optional[Dict[str, Any]]:
        """通过联合索引查询历史移动身份（兼容旧容器日志路径与挂载前缀映射）。"""
        log_name = Path(undo_log).name
        dst_candidates = tuple({d for d in (dst, raw_dst) if d})
        src_candidates = tuple({s for s in (src, raw_src) if s})
        if not dst_candidates or not src_candidates:
            return None
        dst_ph = ",".join("?" for _ in dst_candidates)
        src_ph = ",".join("?" for _ in src_candidates)
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT dst_dev, dst_ino, src_size, src_mtime_ns, move_mode, meta_json
                  FROM move_journal
                 WHERE undo_log = ? AND dst = ? AND src = ? AND dst_dev != '' AND dst_ino != ''
                 ORDER BY updated_at DESC
                 LIMIT 1
                """,
                (undo_log, dst, src),
            ).fetchone()
            if row:
                return dict(row)

            row = conn.execute(
                f"""
                SELECT dst_dev, dst_ino, src_size, src_mtime_ns, move_mode, meta_json
                  FROM move_journal
                 WHERE undo_log_name = ?
                   AND dst IN ({dst_ph})
                   AND src IN ({src_ph})
                   AND dst_dev != '' AND dst_ino != ''
                 ORDER BY updated_at DESC
                 LIMIT 1
                """,
                (log_name, *dst_candidates, *src_candidates),
            ).fetchone()
            return dict(row) if row else None

    def journal_incomplete_counts_for_undo_log(self, undo_log: str) -> Dict[str, int]:
        """统计指定回滚日志名对应的未完成事务阶段计数。"""
        log_name = Path(undo_log).name
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT stage, COUNT(*) AS cnt
                  FROM move_journal
                 WHERE undo_log_name = ?
                   AND stage IN ('intent', 'copying', 'published', 'both_exist_matched', 'manual_review')
                 GROUP BY stage
                """,
                (log_name,),
            ).fetchall()
        return {str(r["stage"]): int(r["cnt"]) for r in rows}

    def lookup_created_file_mutation(
        self,
        path: str,
        *,
        cur_dev: str,
        cur_ino: str,
        cur_size: int,
        cur_mtime_ns: int,
    ) -> Tuple[bool, List[Dict[str, Any]]]:
        """检查目标文件是否由标签清洗自动新建，并继续追踪其后续多次洗标修改链。"""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT * FROM file_mutations
                 WHERE path = ?
                 ORDER BY id ASC
                """,
                (path,),
            ).fetchall()
        dicts = [dict(r) for r in rows]
        create_indices = [i for i, r in enumerate(dicts) if r["kind"] == "tag_clean_create"]
        for start_idx in reversed(create_indices):
            c_row = dicts[start_idx]
            state_dev = str(c_row["new_dev"])
            state_ino = str(c_row["new_ino"])
            state_size = int(c_row["new_size"])
            state_mtime = int(c_row["new_mtime_ns"])
            chain: List[Dict[str, Any]] = [c_row]
            if (
                state_dev == str(cur_dev)
                and state_ino == str(cur_ino)
                and state_size == int(cur_size)
                and state_mtime == int(cur_mtime_ns)
            ):
                return True, chain
            for r in dicts[start_idx + 1 :]:
                if r["kind"] != "tag_clean":
                    continue
                if (
                    str(r["prev_dev"]) == state_dev
                    and str(r["prev_ino"]) == state_ino
                    and int(r["prev_size"]) == state_size
                    and int(r["prev_mtime_ns"]) == state_mtime
                ):
                    chain.append(r)
                    state_dev = str(r["new_dev"])
                    state_ino = str(r["new_ino"])
                    state_size = int(r["new_size"])
                    state_mtime = int(r["new_mtime_ns"])
                    if (
                        state_dev == str(cur_dev)
                        and state_ino == str(cur_ino)
                        and state_size == int(cur_size)
                        and state_mtime == int(cur_mtime_ns)
                    ):
                        return True, chain
        return False, []

    def commit_journal_and_metadata(
        self,
        task_id: str,
        seq: int,
        *,
        archive_meta: Optional[Dict[str, Any]] = None,
        move_old_path: str = "",
        move_new_path: str = "",
        dst_dev: str = "",
        dst_ino: str = "",
        dst_size: Optional[int] = None,
        dst_mtime_ns: Optional[int] = None,
    ) -> None:
        """在同一个 SQLite 事务内原子提交 move_journal='committed' 与 archive_metadata。"""
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE move_journal SET stage = 'committed', error = '', updated_at = ? WHERE task_id = ? AND seq = ?",
                (now, task_id, seq),
            )
            if move_old_path and move_new_path:
                row = conn.execute(
                    "SELECT * FROM archive_metadata WHERE current_path = ?",
                    (move_old_path,),
                ).fetchone()
                meta = archive_meta or {}
                if row:
                    conn.execute("DELETE FROM archive_metadata WHERE current_path = ?", (move_old_path,))
                    manual_val = (
                        (1 if meta["manual_override"] else 0)
                        if "manual_override" in meta and meta["manual_override"] is not None
                        else row["manual_override"]
                    )
                    conn.execute(
                        """
                        INSERT INTO archive_metadata(
                            current_path, original_path, source_tag, channel_folder, source_name,
                            extra_hint, detected_code, category, reason, manual_override,
                            dst_dev, dst_ino, dst_size, dst_mtime_ns, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(current_path) DO UPDATE SET
                            original_path = excluded.original_path,
                            source_tag = excluded.source_tag,
                            channel_folder = excluded.channel_folder,
                            source_name = excluded.source_name,
                            extra_hint = excluded.extra_hint,
                            detected_code = excluded.detected_code,
                            category = excluded.category,
                            reason = excluded.reason,
                            manual_override = excluded.manual_override,
                            dst_dev = excluded.dst_dev,
                            dst_ino = excluded.dst_ino,
                            dst_size = excluded.dst_size,
                            dst_mtime_ns = excluded.dst_mtime_ns,
                            updated_at = excluded.updated_at
                        """,
                        (
                            move_new_path,
                            row["original_path"],
                            row["source_tag"],
                            row["channel_folder"],
                            row["source_name"],
                            row["extra_hint"],
                            meta.get("detected_code", row["detected_code"]),
                            meta.get("category", row["category"]),
                            meta.get("reason", row["reason"]),
                            manual_val,
                            str(dst_dev) if dst_dev else row["dst_dev"],
                            str(dst_ino) if dst_ino else row["dst_ino"],
                            row["dst_size"] if dst_size is None else int(dst_size),
                            row["dst_mtime_ns"] if dst_mtime_ns is None else int(dst_mtime_ns),
                            now,
                        ),
                    )
                elif meta.get("create_if_missing"):
                    conn.execute(
                        """
                        INSERT INTO archive_metadata(
                            current_path, original_path, source_tag, channel_folder, source_name,
                            extra_hint, detected_code, category, reason, manual_override,
                            dst_dev, dst_ino, dst_size, dst_mtime_ns, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(current_path) DO UPDATE SET
                            original_path = excluded.original_path,
                            source_tag = excluded.source_tag,
                            channel_folder = excluded.channel_folder,
                            source_name = excluded.source_name,
                            extra_hint = excluded.extra_hint,
                            detected_code = excluded.detected_code,
                            category = excluded.category,
                            reason = excluded.reason,
                            manual_override = excluded.manual_override,
                            dst_dev = excluded.dst_dev,
                            dst_ino = excluded.dst_ino,
                            dst_size = excluded.dst_size,
                            dst_mtime_ns = excluded.dst_mtime_ns,
                            updated_at = excluded.updated_at
                        """,
                        (
                            move_new_path,
                            str(meta.get("original_path") or move_old_path),
                            str(meta.get("source_tag") or ""),
                            str(meta.get("channel_folder") or ""),
                            str(meta.get("source_name") or ""),
                            str(meta.get("extra_hint") or ""),
                            str(meta.get("detected_code") or ""),
                            str(meta.get("category") or ""),
                            str(meta.get("reason") or ""),
                            1 if meta.get("manual_override") else 0,
                            str(dst_dev),
                            str(dst_ino),
                            int(dst_size or 0),
                            int(dst_mtime_ns or 0),
                            now,
                        ),
                    )
            elif archive_meta is not None:
                conn.execute(
                    """
                    INSERT INTO archive_metadata(
                        current_path, original_path, source_tag, channel_folder, source_name,
                        extra_hint, detected_code, category, reason, manual_override,
                        dst_dev, dst_ino, dst_size, dst_mtime_ns, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(current_path) DO UPDATE SET
                        original_path = excluded.original_path,
                        source_tag = excluded.source_tag,
                        channel_folder = excluded.channel_folder,
                        source_name = excluded.source_name,
                        extra_hint = excluded.extra_hint,
                        detected_code = excluded.detected_code,
                        category = excluded.category,
                        reason = excluded.reason,
                        manual_override = excluded.manual_override,
                        dst_dev = excluded.dst_dev,
                        dst_ino = excluded.dst_ino,
                        dst_size = excluded.dst_size,
                        dst_mtime_ns = excluded.dst_mtime_ns,
                        updated_at = excluded.updated_at
                    """,
                    (
                        str(archive_meta["current_path"]),
                        str(archive_meta.get("original_path") or ""),
                        str(archive_meta.get("source_tag") or ""),
                        str(archive_meta.get("channel_folder") or ""),
                        str(archive_meta.get("source_name") or ""),
                        str(archive_meta.get("extra_hint") or ""),
                        str(archive_meta.get("detected_code") or ""),
                        str(archive_meta.get("category") or ""),
                        str(archive_meta.get("reason") or ""),
                        1 if archive_meta.get("manual_override") else 0,
                        str(dst_dev),
                        str(dst_ino),
                        int(dst_size or 0),
                        int(dst_mtime_ns or 0),
                        now,
                    ),
                )

    def list_incomplete_journal_dsts(self) -> Set[str]:
        """列出尚处于未提交/待核对阶段的目标路径，防止归档复核在恢复前误改分类。"""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT dst FROM move_journal
                 WHERE stage IN ('intent', 'copying', 'published', 'both_exist_matched', 'manual_review')
                """
            ).fetchall()
        return {str(r["dst"]) for r in rows if r["dst"]}

    def list_incomplete_journal_groups(self) -> Dict[Tuple[str, str], List[Dict[str, Any]]]:
        """按 (undo_log_name, group_key) 聚合包含未完成事务的整个正向移动文件组。"""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT * FROM move_journal
                 WHERE (undo_log_name, group_key) IN (
                     SELECT DISTINCT undo_log_name, group_key
                       FROM move_journal
                      WHERE group_key != ''
                        AND stage IN ('intent', 'copying', 'published', 'both_exist_matched', 'manual_review')
                 )
                 ORDER BY undo_log_name, group_key, seq ASC
                """
            ).fetchall()
        groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        for r in rows:
            groups.setdefault((str(r["undo_log_name"]), str(r["group_key"])), []).append(dict(r))
        return groups

    def record_root_identity(
        self,
        root_path: str,
        *,
        dev: str,
        ino: str,
        sentinel: str = "",
        force_rebind: bool = False,
    ) -> None:
        """默认采用不可覆盖写入（INSERT OR IGNORE），防止后续批次静默覆盖旧目录身份。"""
        now = time.time()
        norm = str(Path(root_path).resolve())
        with self._lock, closing(self._connect()) as conn, conn:
            if force_rebind:
                conn.execute(
                    """
                    INSERT INTO root_identities(root_path, dev, ino, sentinel, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(root_path) DO UPDATE SET
                        dev = excluded.dev,
                        ino = excluded.ino,
                        sentinel = CASE WHEN excluded.sentinel != '' THEN excluded.sentinel ELSE root_identities.sentinel END,
                        updated_at = excluded.updated_at
                    """,
                    (norm, str(dev), str(ino), sentinel, now),
                )
            else:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO root_identities(root_path, dev, ino, sentinel, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (norm, str(dev), str(ino), sentinel, now),
                )

    def get_root_identity(self, root_path: str) -> Optional[Dict[str, Any]]:
        norm = str(Path(root_path).resolve())
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM root_identities WHERE root_path = ?",
                (norm,),
            ).fetchone()
        return dict(row) if row else None

    def record_batch_root_identity(
        self,
        undo_log_name: str,
        root_path: str,
        *,
        dev: str,
        ino: str,
        sentinel: str = "",
    ) -> None:
        """按批次与来源根目录写入不可覆盖的身份快照，杜绝新批次覆盖旧批次。"""
        now = time.time()
        norm = str(Path(root_path).resolve())
        log_name = Path(undo_log_name).name
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO batch_root_identities(
                    undo_log_name, root_path, dev, ino, sentinel, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (log_name, norm, str(dev), str(ino), sentinel, now),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO root_identities(root_path, dev, ino, sentinel, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (norm, str(dev), str(ino), sentinel, now),
            )

    def get_batch_root_identity(self, undo_log_name: str, root_path: str) -> Optional[Dict[str, Any]]:
        norm = str(Path(root_path).resolve())
        log_name = Path(undo_log_name).name
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM batch_root_identities WHERE undo_log_name = ? AND root_path = ?",
                (log_name, norm),
            ).fetchone()
        return dict(row) if row else None

    def update_journal_stages_atomic(
        self,
        task_id: str,
        updates: List[tuple],
    ) -> None:
        """在同一 SQLite 事务内原子结束整组移动日志（区分 failed / reverted / not_started / manual_review）。"""
        if not updates:
            return
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            for seq, stage, error in updates:
                conn.execute(
                    "UPDATE move_journal SET stage = ?, error = ?, updated_at = ? WHERE task_id = ? AND seq = ?",
                    (str(stage), str(error), now, task_id, int(seq)),
                )

    def list_committed_journal_rows_for_undo_log(self, undo_log: str) -> List[Dict[str, Any]]:
        """返回指定批次已提交的全部正向移动记录，用于核对与原子补写被截断的 CSV。"""
        log_name = Path(undo_log).name
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT * FROM move_journal
                 WHERE undo_log_name = ? AND stage = 'committed'
                 ORDER BY task_id ASC, seq ASC
                """,
                (log_name,),
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_undo_batch(
        self,
        undo_log_name: str,
        *,
        status: str,
        completed: bool,
        restored_rows: List[str],
        missing_rows: List[str],
        needs_review_rows: List[str],
        restored: int,
        failed: int,
        undone_at: Optional[float] = None,
        origin: Optional[str] = None,
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO undo_batches(
                    undo_log_name, status, completed, restored_rows_json,
                    missing_rows_json, needs_review_rows_json, restored, failed,
                    origin, undone_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(undo_log_name) DO UPDATE SET
                    status = excluded.status,
                    completed = excluded.completed,
                    restored_rows_json = excluded.restored_rows_json,
                    missing_rows_json = excluded.missing_rows_json,
                    needs_review_rows_json = excluded.needs_review_rows_json,
                    restored = excluded.restored,
                    failed = excluded.failed,
                    origin = CASE WHEN excluded.origin != '' THEN excluded.origin ELSE undo_batches.origin END,
                    undone_at = excluded.undone_at,
                    updated_at = excluded.updated_at
                """,
                (
                    undo_log_name,
                    status,
                    1 if completed else 0,
                    json.dumps(restored_rows, ensure_ascii=False),
                    json.dumps(missing_rows, ensure_ascii=False),
                    json.dumps(needs_review_rows, ensure_ascii=False),
                    int(restored),
                    int(failed),
                    str(origin or ""),
                    undone_at,
                    now,
                ),
            )

    def get_undo_batch(self, undo_log_name: str) -> Optional[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM undo_batches WHERE undo_log_name = ?",
                (undo_log_name,),
            ).fetchone()
        if not row:
            return None
        return {
            "status": str(row["status"]),
            "completed": bool(row["completed"]),
            "restored_rows": json.loads(row["restored_rows_json"] or "[]"),
            "missing_rows": json.loads(row["missing_rows_json"] or "[]"),
            "needs_review_rows": json.loads(row["needs_review_rows_json"] or "[]"),
            "restored": int(row["restored"]),
            "failed": int(row["failed"]),
            "origin": str(row["origin"] or "") if "origin" in row.keys() else "",
            "undone_at": row["undone_at"],
            "updated_at": row["updated_at"],
        }

    def list_undo_batch_names(self) -> List[str]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT undo_log_name FROM undo_batches").fetchall()
        return [str(r["undo_log_name"]) for r in rows]

    def delete_undo_batch(self, undo_log_name: str) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM undo_batches WHERE undo_log_name = ?", (undo_log_name,))

    def get_committed_undo_row_keys(self, undo_log_name: str) -> List[str]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT row_key FROM undo_journal
                 WHERE undo_log_name = ? AND stage = 'committed' AND row_key != ''
                """,
                (undo_log_name,),
            ).fetchall()
        return sorted({str(r["row_key"]) for r in rows}, key=int)

    def list_incomplete_undo_groups_for_log(self, undo_log_name: str) -> int:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT COUNT(DISTINCT group_key) AS cnt FROM undo_journal
                 WHERE undo_log_name = ? AND stage IN ('planned', 'moved')
                """,
                (undo_log_name,),
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def record_undo_group_plan(
        self,
        undo_log_name: str,
        group_key: str,
        items: List[Dict[str, Any]],
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                "DELETE FROM undo_journal WHERE undo_log_name = ? AND group_key = ?",
                (undo_log_name, group_key),
            )
            for idx, item in enumerate(items):
                conn.execute(
                    """
                    INSERT INTO undo_journal(
                        undo_log_name, group_key, item_seq, row_key, src_cur, dst_orig,
                        src_dev, src_ino, src_size, src_mtime_ns,
                        stage, is_video, code_review, prev_meta_json, error, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'planned', ?, ?, ?, '', ?)
                    """,
                    (
                        undo_log_name,
                        group_key,
                        idx,
                        str(item.get("row_key") or ""),
                        str(item["src_cur"]),
                        str(item["dst_orig"]),
                        str(item.get("src_dev") or ""),
                        str(item.get("src_ino") or ""),
                        int(item.get("src_size") or 0),
                        int(item.get("src_mtime_ns") or 0),
                        1 if item.get("is_video") else 0,
                        1 if item.get("code_review") else 0,
                        str(item.get("prev_meta_json") or ""),
                        now,
                    ),
                )

    def update_undo_item_stage(
        self,
        undo_log_name: str,
        group_key: str,
        item_seq: int,
        stage: str,
        error: str = "",
        *,
        dst_dev: str = "",
        dst_ino: str = "",
        dst_size: Optional[int] = None,
        dst_mtime_ns: Optional[int] = None,
    ) -> None:
        now = time.time()
        sets = ["stage = ?", "error = ?", "updated_at = ?"]
        vals: List[Any] = [stage, error, now]
        if dst_dev:
            sets.append("dst_dev = ?")
            vals.append(str(dst_dev))
        if dst_ino:
            sets.append("dst_ino = ?")
            vals.append(str(dst_ino))
        if dst_size is not None:
            sets.append("dst_size = ?")
            vals.append(int(dst_size))
        if dst_mtime_ns is not None:
            sets.append("dst_mtime_ns = ?")
            vals.append(int(dst_mtime_ns))
        vals.extend([undo_log_name, group_key, item_seq])
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                f"""
                UPDATE undo_journal
                   SET {', '.join(sets)}
                 WHERE undo_log_name = ? AND group_key = ? AND item_seq = ?
                """,
                vals,
            )

    def finalize_undo_group(
        self,
        undo_log_name: str,
        group_key: str,
        stage: str,
        error: str = "",
        *,
        row_keys: Optional[List[str]] = None,
        total_csv_rows: Optional[int] = None,
    ) -> None:
        """在同一 SQLite 事务内提交 undo_journal 组状态与 undo_batches 权威批次状态。"""
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                UPDATE undo_journal
                   SET stage = ?, error = ?, updated_at = ?
                 WHERE undo_log_name = ? AND group_key = ?
                """,
                (stage, error, now, undo_log_name, group_key),
            )
            if stage == "committed":
                if row_keys is None:
                    rrows = conn.execute(
                        "SELECT DISTINCT row_key FROM undo_journal WHERE undo_log_name = ? AND group_key = ? AND row_key != ''",
                        (undo_log_name, group_key),
                    ).fetchall()
                    add_keys = {str(r["row_key"]) for r in rrows}
                else:
                    add_keys = {str(k) for k in row_keys if str(k)}
                existing = conn.execute(
                    "SELECT * FROM undo_batches WHERE undo_log_name = ?",
                    (undo_log_name,),
                ).fetchone()
                prev_keys = set(json.loads(existing["restored_rows_json"] or "[]")) if existing else set()
                prev_missing = set(json.loads(existing["missing_rows_json"] or "[]")) if existing else set()
                prev_review = set(json.loads(existing["needs_review_rows_json"] or "[]")) if existing else set()
                merged_keys = sorted(prev_keys | add_keys, key=int)
                new_missing = sorted(prev_missing - add_keys, key=int)
                new_review = sorted(prev_review - add_keys, key=int)
                incomplete_mj = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt FROM move_journal
                     WHERE undo_log_name = ?
                       AND stage IN ('intent', 'copying', 'published', 'both_exist_matched', 'manual_review')
                    """,
                    (undo_log_name,),
                ).fetchone()["cnt"]
                incomplete_uj = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt FROM undo_journal
                     WHERE undo_log_name = ? AND stage IN ('planned', 'moved')
                    """,
                    (undo_log_name,),
                ).fetchone()["cnt"]
                is_done = (
                    total_csv_rows is not None
                    and total_csv_rows > 0
                    and len(merged_keys) >= total_csv_rows
                    and incomplete_mj == 0
                    and incomplete_uj == 0
                    and not new_missing
                    and not new_review
                )
                batch_status = "completed" if is_done else (existing["status"] if existing else "undoing")
                conn.execute(
                    """
                    INSERT INTO undo_batches(
                        undo_log_name, status, completed, restored_rows_json,
                        missing_rows_json, needs_review_rows_json, restored, failed,
                        undone_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(undo_log_name) DO UPDATE SET
                        status = excluded.status,
                        completed = excluded.completed,
                        restored_rows_json = excluded.restored_rows_json,
                        missing_rows_json = excluded.missing_rows_json,
                        needs_review_rows_json = excluded.needs_review_rows_json,
                        restored = excluded.restored,
                        failed = excluded.failed,
                        undone_at = excluded.undone_at,
                        updated_at = excluded.updated_at
                    """,
                    (
                        undo_log_name,
                        batch_status,
                        1 if is_done else 0,
                        json.dumps(merged_keys, ensure_ascii=False),
                        json.dumps(new_missing, ensure_ascii=False),
                        json.dumps(new_review, ensure_ascii=False),
                        len(merged_keys),
                        int(existing["failed"]) if existing else 0,
                        now,
                        now,
                    ),
                )

    def list_incomplete_undo_groups(self) -> Dict[Tuple[str, str], List[Dict[str, Any]]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT * FROM undo_journal
                 WHERE (undo_log_name, group_key) IN (
                     SELECT DISTINCT undo_log_name, group_key
                       FROM undo_journal
                      WHERE stage IN ('planned', 'moved')
                 )
                 ORDER BY undo_log_name, group_key, item_seq ASC
                """
            ).fetchall()
        groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        for r in rows:
            key = (str(r["undo_log_name"]), str(r["group_key"]))
            groups.setdefault(key, []).append(dict(r))
        return groups

    def record_file_mutation(
        self,
        *,
        path: str,
        kind: str,
        prev_dev: str,
        prev_ino: str,
        prev_size: int,
        prev_mtime_ns: int,
        new_dev: str,
        new_ino: str,
        new_size: int,
        new_mtime_ns: int,
        backup_path: str = "",
        backup_dev: str = "",
        backup_ino: str = "",
        backup_size: int = 0,
        backup_mtime_ns: int = 0,
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO file_mutations(
                    path, kind,
                    prev_dev, prev_ino, prev_size, prev_mtime_ns,
                    new_dev, new_ino, new_size, new_mtime_ns,
                    backup_path, backup_dev, backup_ino, backup_size, backup_mtime_ns,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    path,
                    kind,
                    str(prev_dev),
                    str(prev_ino),
                    int(prev_size),
                    int(prev_mtime_ns),
                    str(new_dev),
                    str(new_ino),
                    int(new_size),
                    int(new_mtime_ns),
                    backup_path,
                    str(backup_dev),
                    str(backup_ino),
                    int(backup_size),
                    int(backup_mtime_ns),
                    now,
                ),
            )

    def resolve_trusted_identity(
        self,
        path: str,
        *,
        cur_dev: str,
        cur_ino: str,
        cur_size: int,
        cur_mtime_ns: int,
        expected_dev: str,
        expected_ino: str,
        expected_size: Optional[int],
        expected_mtime_ns: Optional[int],
    ) -> Tuple[bool, List[Dict[str, Any]]]:
        """沿着服务自身（如标签清洗）记录的修改链，验证当前文件身份是否可信。"""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM file_mutations WHERE path = ? ORDER BY id ASC",
                (path,),
            ).fetchall()
        if not rows:
            return False, []
        chain: List[Dict[str, Any]] = []
        state_dev = str(expected_dev)
        state_ino = str(expected_ino)
        state_size = expected_size
        state_mtime = expected_mtime_ns
        for raw in rows:
            r = dict(raw)
            if state_dev and r["prev_dev"] != state_dev:
                continue
            if state_ino and r["prev_ino"] != state_ino:
                continue
            if state_size is not None and int(r["prev_size"]) != int(state_size):
                continue
            if state_mtime is not None and int(r["prev_mtime_ns"]) != int(state_mtime):
                continue
            chain.append(r)
            state_dev = str(r["new_dev"])
            state_ino = str(r["new_ino"])
            state_size = int(r["new_size"])
            state_mtime = int(r["new_mtime_ns"])
            if (
                state_dev == str(cur_dev)
                and state_ino == str(cur_ino)
                and state_size == int(cur_size)
                and state_mtime == int(cur_mtime_ns)
            ):
                return True, chain
        return False, []

    def record_archive_metadata(
        self,
        *,
        current_path: str,
        original_path: str = "",
        source_tag: str = "",
        channel_folder: str = "",
        source_name: str = "",
        extra_hint: str = "",
        detected_code: str = "",
        category: str = "",
        reason: str = "",
        manual_override: bool = False,
        dst_dev: str = "",
        dst_ino: str = "",
        dst_size: int = 0,
        dst_mtime_ns: int = 0,
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO archive_metadata(
                    current_path, original_path, source_tag, channel_folder, source_name,
                    extra_hint, detected_code, category, reason, manual_override,
                    dst_dev, dst_ino, dst_size, dst_mtime_ns, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(current_path) DO UPDATE SET
                    original_path = excluded.original_path,
                    source_tag = excluded.source_tag,
                    channel_folder = excluded.channel_folder,
                    source_name = excluded.source_name,
                    extra_hint = excluded.extra_hint,
                    detected_code = excluded.detected_code,
                    category = excluded.category,
                    reason = excluded.reason,
                    manual_override = excluded.manual_override,
                    dst_dev = excluded.dst_dev,
                    dst_ino = excluded.dst_ino,
                    dst_size = excluded.dst_size,
                    dst_mtime_ns = excluded.dst_mtime_ns,
                    updated_at = excluded.updated_at
                """,
                (
                    current_path,
                    original_path,
                    source_tag,
                    channel_folder,
                    source_name,
                    extra_hint,
                    detected_code,
                    category,
                    reason,
                    1 if manual_override else 0,
                    str(dst_dev),
                    str(dst_ino),
                    int(dst_size),
                    int(dst_mtime_ns),
                    now,
                ),
            )

    def move_archive_metadata(
        self,
        old_path: str,
        new_path: str,
        *,
        category: Optional[str] = None,
        detected_code: Optional[str] = None,
        reason: Optional[str] = None,
        dst_dev: str = "",
        dst_ino: str = "",
        dst_size: Optional[int] = None,
        dst_mtime_ns: Optional[int] = None,
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            row = conn.execute(
                "SELECT * FROM archive_metadata WHERE current_path = ?",
                (old_path,),
            ).fetchone()
            if not row:
                return
            conn.execute("DELETE FROM archive_metadata WHERE current_path = ?", (old_path,))
            conn.execute(
                """
                INSERT INTO archive_metadata(
                    current_path, original_path, source_tag, channel_folder, source_name,
                    extra_hint, detected_code, category, reason, manual_override,
                    dst_dev, dst_ino, dst_size, dst_mtime_ns, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(current_path) DO UPDATE SET
                    original_path = excluded.original_path,
                    source_tag = excluded.source_tag,
                    channel_folder = excluded.channel_folder,
                    source_name = excluded.source_name,
                    extra_hint = excluded.extra_hint,
                    detected_code = excluded.detected_code,
                    category = excluded.category,
                    reason = excluded.reason,
                    manual_override = excluded.manual_override,
                    dst_dev = excluded.dst_dev,
                    dst_ino = excluded.dst_ino,
                    dst_size = excluded.dst_size,
                    dst_mtime_ns = excluded.dst_mtime_ns,
                    updated_at = excluded.updated_at
                """,
                (
                    new_path,
                    row["original_path"],
                    row["source_tag"],
                    row["channel_folder"],
                    row["source_name"],
                    row["extra_hint"],
                    row["detected_code"] if detected_code is None else detected_code,
                    row["category"] if category is None else category,
                    row["reason"] if reason is None else reason,
                    row["manual_override"],
                    str(dst_dev) if dst_dev else row["dst_dev"],
                    str(dst_ino) if dst_ino else row["dst_ino"],
                    row["dst_size"] if dst_size is None else int(dst_size),
                    row["dst_mtime_ns"] if dst_mtime_ns is None else int(dst_mtime_ns),
                    now,
                ),
            )

    def get_archive_metadata(self, current_path: str) -> Optional[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM archive_metadata WHERE current_path = ?",
                (current_path,),
            ).fetchone()
        if not row:
            return None
        data = dict(row)
        data["manual_override"] = bool(data.get("manual_override"))
        return data

    def delete_archive_metadata(self, current_path: str) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM archive_metadata WHERE current_path = ?", (current_path,))

    def list_archive_metadata(self) -> Dict[str, Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM archive_metadata").fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            data = dict(r)
            data["manual_override"] = bool(data.get("manual_override"))
            out[data["current_path"]] = data
        return out

    def save_inbox_snapshot(
        self,
        version: int,
        items: List[Dict[str, Any]],
        stats: Dict[str, Any],
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM inbox_items")
            conn.executemany(
                """
                INSERT INTO inbox_items(
                    item_id, version, rel_path, parent_rel, filename,
                    dev, ino, size, mtime_ns, payload_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(it["item_id"]),
                        int(version),
                        str(it["rel_path"]),
                        str(it.get("parent_rel") or "."),
                        str(it.get("filename") or ""),
                        str(it.get("dev") or ""),
                        str(it.get("ino") or ""),
                        int(it.get("size") or 0),
                        int(it.get("mtime_ns") or 0),
                        json.dumps(it, ensure_ascii=False),
                        now,
                    )
                    for it in items
                ],
            )
            conn.execute(
                """
                INSERT INTO inbox_meta(key, value_json, updated_at)
                VALUES ('snapshot', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (json.dumps({"version": int(version), "stats": stats, "updated_at": now}, ensure_ascii=False), now),
            )

    def load_inbox_snapshot(self) -> tuple:
        with self._lock, closing(self._connect()) as conn:
            meta_row = conn.execute("SELECT value_json, updated_at FROM inbox_meta WHERE key = 'snapshot'").fetchone()
            item_rows = conn.execute("SELECT payload_json FROM inbox_items ORDER BY rel_path ASC").fetchall()
        version = 0
        updated_at = 0.0
        stats: Dict[str, Any] = {}
        if meta_row:
            try:
                meta = json.loads(meta_row["value_json"] or "{}")
                version = int(meta.get("version") or 0)
                updated_at = float(meta.get("updated_at") or meta_row["updated_at"] or 0.0)
                stats = dict(meta.get("stats") or {})
            except ValueError:
                pass
        items: List[Dict[str, Any]] = []
        for r in item_rows:
            try:
                data = json.loads(r["payload_json"])
                if isinstance(data, dict):
                    items.append(data)
            except ValueError:
                continue
        return version, updated_at, stats, items

    def get_inbox_item(self, item_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT payload_json FROM inbox_items WHERE item_id = ?", (str(item_id),)).fetchone()
        if not row:
            return None
        try:
            data = json.loads(row["payload_json"])
            return data if isinstance(data, dict) else None
        except ValueError:
            return None

    def get_inbox_draft(self) -> Dict[str, Any]:
        default: Dict[str, Any] = {
            "version": 0,
            "revision": 0,
            "selected_groups": [],
            "selected_items": [],
            "excluded_items": [],
            "deferred_items": [],
            "item_overrides": {},
            "target_choice": {
                "category": "02_素人_社媒",
                "mode": "split_by_account",
                "source": "",
                "subcategory": "",
                "folder_name": "",
            },
            "history": [],
            "updated_at": 0.0,
        }
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT version, draft_json, updated_at FROM inbox_draft WHERE id = 1").fetchone()
        if not row:
            return default
        try:
            parsed = json.loads(row["draft_json"] or "{}")
            if isinstance(parsed, dict):
                default.update(parsed)
                default["version"] = int(row["version"] or 0)
                default["revision"] = int(default.get("revision") or 0)
                default["updated_at"] = float(row["updated_at"] or 0.0)
        except ValueError:
            pass
        return default

    def save_inbox_draft(self, draft: Dict[str, Any]) -> Dict[str, Any]:
        now = time.time()
        version = int(draft.get("version") or 0)
        clean = dict(draft)
        clean["updated_at"] = now
        with self._lock, closing(self._connect()) as conn, conn:
            prev_row = conn.execute("SELECT draft_json FROM inbox_draft WHERE id = 1").fetchone()
            prev_rev = 0
            if prev_row and prev_row["draft_json"]:
                try:
                    prev_parsed = json.loads(prev_row["draft_json"])
                    if isinstance(prev_parsed, dict):
                        prev_rev = int(prev_parsed.get("revision") or 0)
                except ValueError:
                    prev_rev = 0
            clean["revision"] = max(prev_rev, int(clean.get("revision") or 0)) + 1
            conn.execute(
                """
                INSERT INTO inbox_draft(id, version, draft_json, updated_at)
                VALUES (1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    version = excluded.version,
                    draft_json = excluded.draft_json,
                    updated_at = excluded.updated_at
                """,
                (version, json.dumps(clean, ensure_ascii=False), now),
            )
        return clean

    def upsert_inbox_parent_items(self, parent_rel: str, new_items: List[Dict[str, Any]]) -> None:
        now = time.time()
        norm_parent = str(parent_rel or ".").replace("\\", "/").strip("/") or "."
        with self._lock, closing(self._connect()) as conn, conn:
            meta_row = conn.execute("SELECT value_json FROM inbox_meta WHERE key = 'snapshot'").fetchone()
            snap_version = int(now * 1000)
            meta: Dict[str, Any] = {"version": snap_version, "stats": {}, "updated_at": now}
            if meta_row and meta_row["value_json"]:
                try:
                    parsed = json.loads(meta_row["value_json"])
                    if isinstance(parsed, dict):
                        meta = parsed
                        snap_version = max(snap_version, int(meta.get("version") or 0) + 1)
                except ValueError:
                    pass
            conn.execute("DELETE FROM inbox_items WHERE parent_rel = ?", (norm_parent,))
            if new_items:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO inbox_items(
                        item_id, version, rel_path, parent_rel, filename,
                        dev, ino, size, mtime_ns, payload_json, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            str(it["item_id"]),
                            int(snap_version),
                            str(it["rel_path"]),
                            str(it.get("parent_rel") or norm_parent),
                            str(it.get("filename") or ""),
                            str(it.get("dev") or ""),
                            str(it.get("ino") or ""),
                            int(it.get("size") or 0),
                            int(it.get("mtime_ns") or 0),
                            json.dumps(it, ensure_ascii=False),
                            now,
                        )
                        for it in new_items
                    ],
                )
            total_now = conn.execute("SELECT COUNT(*) FROM inbox_items").fetchone()[0]
            loose_now = conn.execute("SELECT COUNT(*) FROM inbox_items WHERE parent_rel = '.'").fetchone()[0]
            conflict_rows = conn.execute("SELECT payload_json FROM inbox_items").fetchall()
            conflict_now = 0
            for cr in conflict_rows:
                try:
                    if json.loads(cr["payload_json"]).get("is_conflict"):
                        conflict_now += 1
                except (ValueError, AttributeError):
                    pass
            stats = dict(meta.get("stats") or {})
            stats["total_videos"] = int(total_now)
            stats["loose_videos"] = int(loose_now)
            stats["conflict_items"] = int(conflict_now)
            stats["needs_rescan"] = False
            meta["version"] = int(snap_version)
            meta["stats"] = stats
            meta["updated_at"] = now
            conn.execute(
                """
                INSERT INTO inbox_meta(key, value_json, updated_at)
                VALUES ('snapshot', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (json.dumps(meta, ensure_ascii=False), now),
            )

    def set_inbox_needs_rescan(self, needs_rescan: bool) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            meta_row = conn.execute("SELECT value_json FROM inbox_meta WHERE key = 'snapshot'").fetchone()
            meta: Dict[str, Any] = {"version": 0, "stats": {}, "updated_at": now}
            if meta_row and meta_row["value_json"]:
                try:
                    parsed = json.loads(meta_row["value_json"])
                    if isinstance(parsed, dict):
                        meta = parsed
                except ValueError:
                    pass
            stats = dict(meta.get("stats") or {})
            stats["needs_rescan"] = bool(needs_rescan)
            meta["stats"] = stats
            meta["updated_at"] = now
            conn.execute(
                """
                INSERT INTO inbox_meta(key, value_json, updated_at)
                VALUES ('snapshot', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (json.dumps(meta, ensure_ascii=False), now),
            )

    def save_inbox_preview_rows(
        self,
        preview_id: str,
        rows: List[Dict[str, Any]],
        *,
        keep_latest: int = 10,
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO inbox_preview_rows(preview_id, rows_json, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(preview_id) DO UPDATE SET
                    rows_json = excluded.rows_json,
                    created_at = excluded.created_at
                """,
                (str(preview_id), json.dumps(rows, ensure_ascii=False), now),
            )
            if keep_latest > 0:
                old_ids = conn.execute(
                    "SELECT preview_id FROM inbox_preview_rows ORDER BY created_at DESC LIMIT -1 OFFSET ?",
                    (int(keep_latest),),
                ).fetchall()
                for r in old_ids:
                    conn.execute("DELETE FROM inbox_preview_rows WHERE preview_id = ?", (r["preview_id"],))

    def get_inbox_preview_items(
        self,
        preview_id: str,
        offset: int = 0,
        limit: int = 100,
        *,
        status_filter: str = "",
    ) -> Dict[str, Any]:
        safe_offset = max(0, int(offset))
        safe_limit = max(1, min(int(limit), 500))
        sf = str(status_filter or "").strip().lower()
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT rows_json, created_at FROM inbox_preview_rows WHERE preview_id = ?",
                (str(preview_id),),
            ).fetchone()
        if not row:
            return {
                "preview_id": str(preview_id),
                "found": False,
                "status": sf,
                "total": 0,
                "offset": safe_offset,
                "limit": safe_limit,
                "items": [],
            }
        try:
            all_rows = json.loads(row["rows_json"] or "[]")
            if not isinstance(all_rows, list):
                all_rows = []
        except ValueError:
            all_rows = []
        if sf in ("conflict", "review"):
            filtered = [r for r in all_rows if r.get("status") == "REVIEW" or r.get("is_conflict")]
        elif sf == "renamed":
            filtered = [r for r in all_rows if r.get("renamed")]
        elif sf == "copy":
            filtered = [r for r in all_rows if r.get("status") == "PLANNED" and r.get("move_mode") == "copy"]
        elif sf == "skipped":
            filtered = [r for r in all_rows if r.get("status") == "SKIPPED"]
        elif sf == "planned":
            filtered = [r for r in all_rows if r.get("status") == "PLANNED"]
        else:
            filtered = all_rows
        return {
            "preview_id": str(preview_id),
            "found": True,
            "status": sf,
            "total": len(filtered),
            "offset": safe_offset,
            "limit": safe_limit,
            "created_at": float(row["created_at"] or 0.0),
            "items": filtered[safe_offset : safe_offset + safe_limit],
        }

    def remove_inbox_items(self, item_ids: List[str]) -> None:
        if not item_ids:
            return
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            placeholders = ",".join("?" for _ in item_ids)
            conn.execute(f"DELETE FROM inbox_items WHERE item_id IN ({placeholders})", [str(x) for x in item_ids])
            meta_row = conn.execute("SELECT value_json FROM inbox_meta WHERE key = 'snapshot'").fetchone()
            if meta_row:
                try:
                    meta = json.loads(meta_row["value_json"] or "{}")
                    stats = dict(meta.get("stats") or {})
                    total_now = conn.execute("SELECT COUNT(*) FROM inbox_items").fetchone()[0]
                    loose_now = conn.execute("SELECT COUNT(*) FROM inbox_items WHERE parent_rel = '.'").fetchone()[0]
                    stats["total_videos"] = int(total_now)
                    stats["loose_videos"] = int(loose_now)
                    meta["stats"] = stats
                    meta["updated_at"] = now
                    conn.execute(
                        "UPDATE inbox_meta SET value_json = ?, updated_at = ? WHERE key = 'snapshot'",
                        (json.dumps(meta, ensure_ascii=False), now),
                    )
                except ValueError:
                    pass

    def claim_inbox_execution(self, preview_id: str, task_id: str) -> tuple:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO inbox_executions(
                    preview_id, task_id, undo_log_name, status, result_json, created_at, updated_at
                )
                VALUES (?, ?, '', 'running', '', ?, ?)
                """,
                (str(preview_id), str(task_id), now, now),
            )
            if cur.rowcount == 1:
                return True, None
            row = conn.execute(
                "SELECT * FROM inbox_executions WHERE preview_id = ?",
                (str(preview_id),),
            ).fetchone()
            if not row:
                return False, None
            data = dict(row)
            if data.get("result_json"):
                try:
                    data["result"] = json.loads(data["result_json"])
                except ValueError:
                    data["result"] = None
            return False, data

    def update_inbox_execution(
        self,
        preview_id: str,
        *,
        status: str,
        undo_log_name: str = "",
        result: Optional[Dict[str, Any]] = None,
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                UPDATE inbox_executions
                   SET status = ?,
                       undo_log_name = CASE WHEN ? != '' THEN ? ELSE undo_log_name END,
                       result_json = CASE WHEN ? IS NOT NULL THEN ? ELSE result_json END,
                       updated_at = ?
                 WHERE preview_id = ?
                """,
                (
                    str(status),
                    str(undo_log_name),
                    str(undo_log_name),
                    "" if result is None else "1",
                    json.dumps(result, ensure_ascii=False) if result is not None else "",
                    now,
                    str(preview_id),
                ),
            )

    def get_inbox_execution(self, preview_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM inbox_executions WHERE preview_id = ?",
                (str(preview_id),),
            ).fetchone()
        if not row:
            return None
        data = dict(row)
        if data.get("result_json"):
            try:
                data["result"] = json.loads(data["result_json"])
            except ValueError:
                data["result"] = None
        return data

    def save_library_snapshot(
        self,
        version: int,
        items: List[Dict[str, Any]],
        stats: Dict[str, Any],
        *,
        batch_links: Optional[List[Dict[str, Any]]] = None,
        batch_summaries: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """原子保存库内整理清单、可选的历史批次关联及批次汇总元数据。"""
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM library_items")
            if items:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO library_items(
                        item_id, version, category, rel_path, parent_rel, filename,
                        dev, ino, size, mtime_ns, payload_json, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            str(it["item_id"]),
                            int(version),
                            str(it.get("category") or ""),
                            str(it["rel_path"]),
                            str(it.get("parent_rel") or "."),
                            str(it.get("filename") or ""),
                            str(it.get("dev") or ""),
                            str(it.get("ino") or ""),
                            int(it.get("size") or 0),
                            int(it.get("mtime_ns") or 0),
                            json.dumps(it, ensure_ascii=False),
                            now,
                        )
                        for it in items
                    ],
                )
            if batch_links is not None:
                conn.execute("DELETE FROM library_batch_links")
                if batch_links:
                    conn.executemany(
                        """
                        INSERT OR REPLACE INTO library_batch_links(
                            batch_name, item_id, status, orig_path, current_path
                        )
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        [
                            (
                                str(link["batch_name"]),
                                str(link["item_id"]),
                                str(link.get("status") or ""),
                                str(link.get("orig_path") or ""),
                                str(link.get("current_path") or ""),
                            )
                            for link in batch_links
                        ],
                    )
            conn.execute(
                """
                INSERT INTO library_meta(key, value_json, updated_at)
                VALUES ('snapshot', ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (
                    json.dumps(
                        {"version": int(version), "stats": stats, "updated_at": now},
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )
            if batch_summaries is not None:
                conn.execute(
                    """
                    INSERT INTO library_meta(key, value_json, updated_at)
                    VALUES ('batches', ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        json.dumps(
                            {"batch_summaries": batch_summaries, "updated_at": now},
                            ensure_ascii=False,
                        ),
                        now,
                    ),
                )

    def load_library_snapshot(self) -> tuple:
        """读取已保存的库内整理快照，返回 ``(version, updated_at, stats, items)``。"""
        with self._lock, closing(self._connect()) as conn:
            meta_row = conn.execute(
                "SELECT value_json, updated_at FROM library_meta WHERE key = 'snapshot'"
            ).fetchone()
            item_rows = conn.execute(
                "SELECT payload_json FROM library_items ORDER BY rel_path ASC"
            ).fetchall()
        version = 0
        updated_at = 0.0
        stats: Dict[str, Any] = {}
        if meta_row:
            try:
                meta = json.loads(meta_row["value_json"] or "{}")
                version = int(meta.get("version") or 0)
                updated_at = float(meta.get("updated_at") or meta_row["updated_at"] or 0.0)
                stats = dict(meta.get("stats") or {})
            except ValueError:
                pass
        items: List[Dict[str, Any]] = []
        for r in item_rows:
            try:
                data = json.loads(r["payload_json"])
                if isinstance(data, dict):
                    items.append(data)
            except ValueError:
                continue
        return version, updated_at, stats, items

    def load_library_batch_summaries(self) -> List[Dict[str, Any]]:
        """读取最近一次核对保存的历史批次汇总列表。"""
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT value_json FROM library_meta WHERE key = 'batches'"
            ).fetchone()
        if not row or not row["value_json"]:
            return []
        try:
            parsed = json.loads(row["value_json"])
            summaries = parsed.get("batch_summaries") if isinstance(parsed, dict) else []
            return [x for x in summaries if isinstance(x, dict)] if isinstance(summaries, list) else []
        except ValueError:
            return []

    def get_library_item(self, item_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT payload_json FROM library_items WHERE item_id = ?",
                (str(item_id),),
            ).fetchone()
        if not row:
            return None
        try:
            data = json.loads(row["payload_json"])
            return data if isinstance(data, dict) else None
        except ValueError:
            return None

    def get_library_review_decisions(self) -> Dict[str, Dict[str, Any]]:
        """返回 ``{item_id: decision_row}``。"""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM library_review_decisions").fetchall()
        return {str(r["item_id"]): dict(r) for r in rows}

    def set_library_review_decision(
        self,
        item_id: str,
        decision: str,
        *,
        dev: str = "",
        ino: str = "",
        size: int = 0,
        mtime_ns: int = 0,
        note: str = "",
    ) -> Optional[Dict[str, Any]]:
        """记录或清除单条库内复查决定（仅允许 ``""``、``"keep"``、``"defer"``）。"""
        norm_dec = str(decision or "").strip().lower()
        if norm_dec not in ("", "keep", "defer"):
            raise ValueError(f"非法复查决定: {decision!r}")
        iid = str(item_id or "").strip()
        if not iid:
            raise ValueError("item_id 不能为空")
        now = time.time()
        clean_note = str(note or "").strip()
        with self._lock, closing(self._connect()) as conn, conn:
            # 仅当复查决定与备注同时为空时才删除记录，避免待复查影片的备注刷新后丢失
            if norm_dec == "" and not clean_note:
                conn.execute("DELETE FROM library_review_decisions WHERE item_id = ?", (iid,))
                return None
            record = {
                "item_id": iid,
                "decision": norm_dec,
                "note": clean_note,
                "dev": str(dev or ""),
                "ino": str(ino or ""),
                "size": int(size or 0),
                "mtime_ns": int(mtime_ns or 0),
                "updated_at": now,
            }
            conn.execute(
                """
                INSERT INTO library_review_decisions(
                    item_id, decision, note, dev, ino, size, mtime_ns, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_id) DO UPDATE SET
                    decision = excluded.decision,
                    note = excluded.note,
                    dev = excluded.dev,
                    ino = excluded.ino,
                    size = excluded.size,
                    mtime_ns = excluded.mtime_ns,
                    updated_at = excluded.updated_at
                """,
                (
                    record["item_id"],
                    record["decision"],
                    record["note"],
                    record["dev"],
                    record["ino"],
                    record["size"],
                    record["mtime_ns"],
                    record["updated_at"],
                ),
            )
            return record

    def delete_library_review_decisions(self, item_ids: List[str]) -> int:
        """批量删除指定条目的库内复查决定（如撤回批次后重开），返回实际删除条数。"""
        clean_ids = sorted({str(x) for x in item_ids if x})
        if not clean_ids:
            return 0
        deleted = 0
        chunk_size = 500
        with self._lock, closing(self._connect()) as conn, conn:
            for i in range(0, len(clean_ids), chunk_size):
                chunk = clean_ids[i : i + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    f"DELETE FROM library_review_decisions WHERE item_id IN ({placeholders})",
                    chunk,
                )
                deleted += max(0, int(cur.rowcount or 0))
        return deleted

    def clear_stale_library_decisions(self, changed_item_ids: List[str]) -> int:
        """批量清除已消失或文件身份已变更条目的过期复查决定。"""
        return self.delete_library_review_decisions(changed_item_ids)

    def get_library_draft(self) -> Dict[str, Any]:
        """读取库内整理草稿；默认目标类别为空且未确认，避免静默误选社媒。"""
        default_target: Dict[str, Any] = {
            "category": "",
            "mode": "",
            "source": "",
            "subcategory": "",
            "folder_name": "",
            "confirmed": False,
        }
        default: Dict[str, Any] = {
            "version": 0,
            "revision": 0,
            "selected_items": [],
            "selected_groups": [],
            "excluded_items": [],
            "item_overrides": {},
            "target_choice": dict(default_target),
            "history": [],
            "updated_at": 0.0,
        }
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT version, draft_json, updated_at FROM library_draft WHERE id = 1"
            ).fetchone()
        if not row:
            return default
        try:
            parsed = json.loads(row["draft_json"] or "{}")
            if isinstance(parsed, dict):
                raw_target = parsed.get("target_choice")
                merged_target = dict(default_target)
                if isinstance(raw_target, dict):
                    merged_target.update(raw_target)
                merged_target["confirmed"] = bool(merged_target.get("confirmed"))
                default.update(parsed)
                default["target_choice"] = merged_target
                default["version"] = int(row["version"] or 0)
                default["revision"] = int(default.get("revision") or 0)
                default["updated_at"] = float(row["updated_at"] or 0.0)
        except ValueError:
            pass
        return default

    def save_library_draft(
        self,
        draft: Dict[str, Any],
        *,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """单调递增修订号保存库内整理草稿，可选在事务内原子校验 ``expected_revision``。"""
        now = time.time()
        version = int(draft.get("version") or 0)
        clean = dict(draft)
        clean["updated_at"] = now
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                prev_row = conn.execute("SELECT draft_json FROM library_draft WHERE id = 1").fetchone()
                prev_rev = 0
                if prev_row and prev_row["draft_json"]:
                    try:
                        prev_parsed = json.loads(prev_row["draft_json"])
                        if isinstance(prev_parsed, dict):
                            prev_rev = int(prev_parsed.get("revision") or 0)
                    except ValueError:
                        prev_rev = 0
                if expected_revision is not None and int(expected_revision) != prev_rev:
                    raise ValueError("草稿已被其他操作更新，请刷新后重试")
                clean["revision"] = max(prev_rev, int(clean.get("revision") or 0)) + 1
                conn.execute(
                    """
                    INSERT INTO library_draft(id, version, draft_json, updated_at)
                    VALUES (1, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        version = excluded.version,
                        draft_json = excluded.draft_json,
                        updated_at = excluded.updated_at
                    """,
                    (version, json.dumps(clean, ensure_ascii=False), now),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return clean

    def list_undo_batches_map(self) -> Dict[str, Dict[str, Any]]:
        """返回所有 ``undo_batches`` 记录的 ``{undo_log_name: row_dict}`` 映射。"""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM undo_batches").fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            name = str(row["undo_log_name"])
            out[name] = {
                "undo_log_name": name,
                "status": str(row["status"]),
                "completed": bool(row["completed"]),
                "restored_rows": json.loads(row["restored_rows_json"] or "[]"),
                "missing_rows": json.loads(row["missing_rows_json"] or "[]"),
                "needs_review_rows": json.loads(row["needs_review_rows_json"] or "[]"),
                "restored": int(row["restored"]),
                "failed": int(row["failed"]),
                "origin": str(row["origin"] or "") if "origin" in row.keys() else "",
                "undone_at": row["undone_at"],
                "updated_at": row["updated_at"],
            }
        return out

    def get_inbox_executions_by_undo_log(self) -> Dict[str, Dict[str, Any]]:
        """返回所有绑定了回滚日志名的 ``inbox_executions`` 记录映射。"""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM inbox_executions WHERE undo_log_name != '' ORDER BY updated_at DESC"
            ).fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            data = dict(row)
            log_name = str(data.get("undo_log_name") or "")
            if not log_name or log_name in out:
                continue
            if data.get("result_json"):
                try:
                    data["result"] = json.loads(data["result_json"])
                except ValueError:
                    data["result"] = None
            out[log_name] = data
        return out

    def list_committed_move_journal_rows(self) -> List[Dict[str, Any]]:
        """返回所有已提交的 ``move_journal`` 记录，按时间与序号升序排列以供后续变更链路追踪。"""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT task_id, seq, src, dst, undo_log, undo_log_name,
                       src_dev, src_ino, src_size, src_mtime_ns,
                       dst_dev, dst_ino, dst_size, dst_mtime_ns,
                       meta_json, updated_at
                  FROM move_journal
                 WHERE stage = 'committed'
                 ORDER BY updated_at ASC, task_id ASC, seq ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def list_committed_undo_row_keys_map(self) -> Dict[str, Set[str]]:
        """返回 ``{undo_log_name: set_of_committed_row_keys}``。"""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT undo_log_name, row_key FROM undo_journal
                 WHERE stage = 'committed' AND row_key != ''
                """
            ).fetchall()
        out: Dict[str, Set[str]] = {}
        for r in rows:
            log_name = str(r["undo_log_name"] or "")
            rk = str(r["row_key"] or "")
            if log_name and rk:
                out.setdefault(log_name, set()).add(rk)
        return out

    def save_library_preview_rows(
        self,
        preview_id: str,
        rows: List[Dict[str, Any]],
        *,
        keep_latest: int = 10,
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO library_preview_rows(preview_id, rows_json, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(preview_id) DO UPDATE SET
                    rows_json = excluded.rows_json,
                    created_at = excluded.created_at
                """,
                (str(preview_id), json.dumps(rows, ensure_ascii=False), now),
            )
            if keep_latest > 0:
                old_ids = conn.execute(
                    "SELECT preview_id FROM library_preview_rows ORDER BY created_at DESC LIMIT -1 OFFSET ?",
                    (int(keep_latest),),
                ).fetchall()
                for r in old_ids:
                    conn.execute("DELETE FROM library_preview_rows WHERE preview_id = ?", (r["preview_id"],))

    def get_library_preview_items(
        self,
        preview_id: str,
        offset: int = 0,
        limit: int = 100,
        *,
        status_filter: str = "",
    ) -> Dict[str, Any]:
        safe_offset = max(0, int(offset))
        safe_limit = max(1, min(int(limit), 500))
        sf = str(status_filter or "").strip().lower()
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT rows_json, created_at FROM library_preview_rows WHERE preview_id = ?",
                (str(preview_id),),
            ).fetchone()
        if not row:
            return {
                "preview_id": str(preview_id),
                "found": False,
                "status": sf,
                "total": 0,
                "offset": safe_offset,
                "limit": safe_limit,
                "created_at": 0.0,
                "items": [],
            }
        try:
            all_rows = json.loads(row["rows_json"] or "[]")
            if not isinstance(all_rows, list):
                all_rows = []
        except ValueError:
            all_rows = []
        if sf in ("", "all"):
            filtered = all_rows
        elif sf in ("conflict", "review"):
            filtered = [r for r in all_rows if r.get("status") == "REVIEW" or r.get("is_conflict")]
        elif sf == "renamed":
            filtered = [r for r in all_rows if r.get("renamed")]
        elif sf == "copy":
            filtered = [r for r in all_rows if r.get("status") == "PLANNED" and r.get("move_mode") == "copy"]
        elif sf == "skipped":
            filtered = [r for r in all_rows if r.get("status") == "SKIPPED"]
        elif sf in ("noop", "same"):
            filtered = [r for r in all_rows if r.get("status") == "NOOP"]
        elif sf == "planned":
            filtered = [r for r in all_rows if r.get("status") == "PLANNED"]
        else:
            filtered = all_rows
        return {
            "preview_id": str(preview_id),
            "found": True,
            "status": sf,
            "total": len(filtered),
            "offset": safe_offset,
            "limit": safe_limit,
            "created_at": float(row["created_at"] or 0.0),
            "items": filtered[safe_offset : safe_offset + safe_limit],
        }

    def claim_library_execution(self, preview_id: str, task_id: str) -> tuple:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO library_executions(
                    preview_id, task_id, undo_log_name, status, result_json, created_at, updated_at
                )
                VALUES (?, ?, '', 'running', '', ?, ?)
                """,
                (str(preview_id), str(task_id), now, now),
            )
            if cur.rowcount == 1:
                return True, None
            row = conn.execute(
                "SELECT * FROM library_executions WHERE preview_id = ?",
                (str(preview_id),),
            ).fetchone()
            if not row:
                return False, None
            data = dict(row)
            if data.get("result_json"):
                try:
                    data["result"] = json.loads(data["result_json"])
                except ValueError:
                    data["result"] = None
            return False, data

    def update_library_execution(
        self,
        preview_id: str,
        *,
        status: str,
        undo_log_name: str = "",
        result: Optional[Dict[str, Any]] = None,
    ) -> None:
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                UPDATE library_executions
                   SET status = ?,
                       undo_log_name = CASE WHEN ? != '' THEN ? ELSE undo_log_name END,
                       result_json = CASE WHEN ? IS NOT NULL THEN ? ELSE result_json END,
                       updated_at = ?
                 WHERE preview_id = ?
                """,
                (
                    str(status),
                    str(undo_log_name),
                    str(undo_log_name),
                    "" if result is None else "1",
                    json.dumps(result, ensure_ascii=False) if result is not None else "",
                    now,
                    str(preview_id),
                ),
            )

    def get_library_execution(self, preview_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM library_executions WHERE preview_id = ?",
                (str(preview_id),),
            ).fetchone()
        if not row:
            return None
        data = dict(row)
        if data.get("result_json"):
            try:
                data["result"] = json.loads(data["result_json"])
            except ValueError:
                data["result"] = None
        return data

    def get_library_executions_by_undo_log(self) -> Dict[str, Dict[str, Any]]:
        """返回所有绑定了回滚日志名的 ``library_executions`` 记录映射。"""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM library_executions WHERE undo_log_name != '' ORDER BY updated_at DESC"
            ).fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            data = dict(row)
            log_name = str(data.get("undo_log_name") or "")
            if not log_name or log_name in out:
                continue
            if data.get("result_json"):
                try:
                    data["result"] = json.loads(data["result_json"])
                except ValueError:
                    data["result"] = None
            out[log_name] = data
        return out

    def remove_library_items(self, item_ids: List[str]) -> None:
        """按分块删除 ``library_items`` 中的旧路径条目，并同步更新快照 stats 计数。"""
        clean_ids = sorted({str(x) for x in item_ids if x})
        if not clean_ids:
            return
        now = time.time()
        chunk_size = 500
        with self._lock, closing(self._connect()) as conn, conn:
            for i in range(0, len(clean_ids), chunk_size):
                chunk = clean_ids[i : i + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                conn.execute(
                    f"DELETE FROM library_items WHERE item_id IN ({placeholders})",
                    chunk,
                )
            meta_row = conn.execute(
                "SELECT value_json FROM library_meta WHERE key = 'snapshot'"
            ).fetchone()
            if meta_row:
                try:
                    meta = json.loads(meta_row["value_json"] or "{}")
                    if not isinstance(meta, dict):
                        meta = {}
                    stats = dict(meta.get("stats") or {})
                    total_now = conn.execute("SELECT COUNT(*) FROM library_items").fetchone()[0]
                    cat_rows = conn.execute(
                        "SELECT category, COUNT(*) AS cnt FROM library_items GROUP BY category"
                    ).fetchall()
                    cat_counts = {str(r["category"]): int(r["cnt"]) for r in cat_rows}
                    stats["total_videos"] = int(total_now)
                    stats["in_01"] = int(cat_counts.get("01_可刮削影视", 0))
                    stats["in_02"] = int(cat_counts.get("02_素人_社媒", 0))
                    stats["in_03"] = int(cat_counts.get("03_动漫_3D", 0))
                    meta["stats"] = stats
                    meta["updated_at"] = now
                    conn.execute(
                        "UPDATE library_meta SET value_json = ?, updated_at = ? WHERE key = 'snapshot'",
                        (json.dumps(meta, ensure_ascii=False), now),
                    )
                except ValueError:
                    pass

    def set_library_needs_rescan(self, flag: bool = True) -> None:
        """更新 ``library_meta`` 快照 stats 中的 ``needs_rescan`` 标记。"""
        now = time.time()
        with self._lock, closing(self._connect()) as conn, conn:
            meta_row = conn.execute(
                "SELECT value_json FROM library_meta WHERE key = 'snapshot'"
            ).fetchone()
            meta: Dict[str, Any] = {"version": 0, "stats": {}, "updated_at": now}
            if meta_row and meta_row["value_json"]:
                try:
                    parsed = json.loads(meta_row["value_json"])
                    if isinstance(parsed, dict):
                        meta = parsed
                except ValueError:
                    pass
            stats = dict(meta.get("stats") or {})
            stats["needs_rescan"] = bool(flag)
            meta["stats"] = stats
            meta["updated_at"] = now
            conn.execute(
                """
                INSERT INTO library_meta(key, value_json, updated_at)
                VALUES ('snapshot', ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (json.dumps(meta, ensure_ascii=False), now),
            )
