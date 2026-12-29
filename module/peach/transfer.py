#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach 媒体库传输、查重索引、日志、探针、归档复核与回滚引擎（纯标准库）。"""

from __future__ import annotations

import csv
import errno
import hashlib
import json
import os
import posixpath
import shutil
import stat
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from uuid import uuid4


class ScanCancelled(Exception):
    """任务收到取消信号时抛出。"""


@dataclass
class ScanProgress:
    stage: str = "读取目录"
    directories: int = 0
    files: int = 0
    bytes_read: int = 0
    cache_hits: int = 0
    cancel_event: threading.Event | None = None
    # P0.3 实时移动与传输进度
    planned_files: int = 0
    skipped_files: int = 0
    succeeded_files: int = 0
    failed_files: int = 0
    total_bytes: int = 0
    archived_bytes: int = 0
    copied_bytes: int = 0
    current_index: int = 0
    current_name: str = ""
    current_bytes: int = 0
    current_total: int = 0
    move_mode: str = ""
    fast_moves: int = 0
    copy_moves: int = 0
    fallback_errors: Dict[str, int] = field(default_factory=dict)
    last_progress_at: float = field(default_factory=time.time)
    _speed_samples: deque = field(default_factory=lambda: deque(maxlen=60))

    def touch(self, copied_delta: int = 0) -> None:
        now = time.time()
        self.last_progress_at = now
        if copied_delta > 0:
            self._speed_samples.append((now, self.copied_bytes))

    def recent_speed_bps(self, window_seconds: float = 15.0) -> float:
        if len(self._speed_samples) < 2:
            return 0.0
        now = time.time()
        cutoff = now - window_seconds
        while len(self._speed_samples) > 2 and self._speed_samples[0][0] < cutoff:
            self._speed_samples.popleft()
        t0, b0 = self._speed_samples[0]
        t1, b1 = self._speed_samples[-1]
        dt = t1 - t0
        if dt < 1.0 or b1 <= b0:
            return 0.0
        return (b1 - b0) / dt

    def check_cancelled(self) -> None:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise ScanCancelled("任务已取消")

    def is_cancelled(self) -> bool:
        return self.cancel_event is not None and self.cancel_event.is_set()

    def snapshot(self) -> Dict[str, Any]:
        now = time.time()
        stall_seconds = max(0, int(now - self.last_progress_at))
        if stall_seconds >= 300:
            stall_state = "stalled"
        elif stall_seconds >= 60:
            stall_state = "waiting_disk"
        else:
            stall_state = ""

        recent_bps = self.recent_speed_bps()
        remaining_bytes = max(0, self.total_bytes - self.archived_bytes - self.current_bytes)
        eta_seconds: Optional[int] = None
        if self.copy_moves > 0 or self.move_mode == "copy":
            if recent_bps > 0 and not stall_state and remaining_bytes > 0:
                eta_seconds = int(remaining_bytes / recent_bps)

        return {
            "stage": self.stage,
            "directories": self.directories,
            "files": self.files,
            "bytes_read": self.bytes_read,
            "cache_hits": self.cache_hits,
            "cancel_requested": self.is_cancelled(),
            "planned_files": self.planned_files,
            "skipped_files": self.skipped_files,
            "succeeded_files": self.succeeded_files,
            "failed_files": self.failed_files,
            "total_bytes": self.total_bytes,
            "archived_bytes": self.archived_bytes,
            "copied_bytes": self.copied_bytes,
            "current_index": self.current_index,
            "current_name": self.current_name,
            "current_bytes": self.current_bytes,
            "current_total": self.current_total,
            "move_mode": self.move_mode,
            "fast_moves": self.fast_moves,
            "copy_moves": self.copy_moves,
            "fallback_errors": dict(self.fallback_errors),
            "recent_speed_bps": round(recent_bps, 1),
            "eta_seconds": eta_seconds,
            "last_progress_at": self.last_progress_at,
            "stall_seconds": stall_seconds,
            "stall_state": stall_state,
        }


@dataclass
class MovePlan:
    src: Path
    dst: Path
    category: str
    reason: str
    detected_code: str = ""
    status: str = "PLANNED"
    size: int = 0
    mtime_ns: int = 0
    review: bool = False
    video_group: str = ""
    manual_override: bool = False
    source_origin: str = ""
    source_hint: Optional[Dict[str, str]] = None


def file_sha256(
    path: Path,
    chunk_size: int = 1024 * 1024,
    *,
    progress: ScanProgress | None = None,
    file_index: Any = None,
    kind: str = "video",
    force_recheck: bool = False,
) -> str:
    if file_index is not None:
        return file_index.get_sha256(
            path,
            kind,
            force_recheck=force_recheck,
            progress=progress,
            chunk_size=chunk_size,
        )
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            if progress:
                progress.check_cancelled()
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
            if progress:
                progress.bytes_read += len(chunk)
    return h.hexdigest()


UNDO_CSV_FIELDS = (
    "current_path",
    "original_path",
    "dst_dev",
    "dst_ino",
    "dst_size",
    "dst_mtime_ns",
)


_UNDO_DEDUP_LOCK = threading.Lock()
_UNDO_DEDUP_CACHE: Dict[str, Tuple[Tuple[int, int, int, int], bool, Set[Tuple[str, str]]]] = {}


def _undo_state_path(undo_log_path: Path) -> Path:
    return undo_log_path.with_name(f"{undo_log_path.name}.state.json")


def _load_undo_state(undo_log_path: Path) -> Dict[str, Any]:
    state_path = _undo_state_path(undo_log_path)
    default: Dict[str, Any] = {
        "status": "ready",
        "completed": False,
        "restored_rows": [],
        "missing_rows": [],
        "needs_review_rows": [],
        "undone_at": None,
        "restored": 0,
        "failed": 0,
    }
    if not state_path.is_file():
        return default
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return default
        default.update(data)
        for list_key in ("restored_rows", "missing_rows", "needs_review_rows"):
            if not isinstance(default.get(list_key), list):
                default[list_key] = []
        # 兼容旧版未带 status 字段的状态文件
        if "status" not in data:
            default["status"] = "completed" if default.get("completed") else "ready"
        return default
    except (OSError, ValueError):
        return default


def _save_undo_state(undo_log_path: Path, state: Dict[str, Any]) -> None:
    state_path = _undo_state_path(undo_log_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_path.with_name(f".{state_path.name}.{uuid4().hex}.tmp")
    tmp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, state_path)


def _count_csv_rows(undo_log_path: Path) -> int:
    if not undo_log_path.is_file() or undo_log_path.stat().st_size == 0:
        return 0
    try:
        with undo_log_path.open("r", newline="", encoding="utf-8-sig") as f:
            return sum(1 for _ in csv.DictReader(f))
    except OSError:
        return 0


def derive_undo_batch_status(undo_log_path: Path, task_store: Any = None) -> Dict[str, Any]:
    """以 SQLite（undo_batches + undo_journal + move_journal）为权威来源推导批次状态，JSON 仅作缓存。"""
    cache_state = _load_undo_state(undo_log_path)
    if task_store is None or not hasattr(task_store, "get_undo_batch"):
        return cache_state

    log_name = undo_log_path.name
    db_batch = task_store.get_undo_batch(log_name)
    committed_keys = (
        task_store.get_committed_undo_row_keys(log_name)
        if hasattr(task_store, "get_committed_undo_row_keys")
        else []
    )
    incomplete_mj = (
        task_store.journal_incomplete_counts_for_undo_log(str(undo_log_path))
        if hasattr(task_store, "journal_incomplete_counts_for_undo_log")
        else {}
    )
    incomplete_uj = (
        task_store.list_incomplete_undo_groups_for_log(log_name)
        if hasattr(task_store, "list_incomplete_undo_groups_for_log")
        else 0
    )

    if db_batch is None and not committed_keys and not incomplete_mj and not incomplete_uj:
        return cache_state

    base = dict(cache_state)
    if db_batch is not None:
        base.update(db_batch)
    restored_set = {str(x) for x in base.get("restored_rows") or []} | {str(x) for x in committed_keys}
    base["restored_rows"] = sorted(restored_set, key=int)
    base["restored"] = max(int(base.get("restored") or 0), len(base["restored_rows"]))
    total_rows = _count_csv_rows(undo_log_path)

    if base.get("status") == "running":
        base["completed"] = False
    elif incomplete_mj or incomplete_uj:
        base["status"] = "needs_review"
        base["completed"] = False
    elif hasattr(task_store, "list_committed_journal_rows_for_undo_log") and (
        len({
            (str(r["dst"]), str(r["src"]))
            for r in (task_store.list_committed_journal_rows_for_undo_log(str(undo_log_path)) or [])
        }) > total_rows
    ):
        base["status"] = "needs_review"
        base["completed"] = False
    elif total_rows > 0 and len(base["restored_rows"]) >= total_rows and not base.get("missing_rows") and not base.get("needs_review_rows"):
        base["status"] = "completed"
        base["completed"] = True
    elif total_rows > 0 and len(base["restored_rows"]) < total_rows and (base.get("completed") or base.get("status") == "completed"):
        # 若此前误标已完成但 CSV 随后补齐了新行，立即撤销过期完成结论
        base["status"] = "ready"
        base["completed"] = False
    elif base.get("status") == "undoing":
        base["status"] = "ready"
        base["completed"] = False
    return base


def _extract_prev_meta_snapshot(raw_meta_json: str) -> str:
    text = str(raw_meta_json or "").strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
    except ValueError:
        return ""
    if not isinstance(parsed, dict) or not parsed.get("had_prev_meta"):
        return ""
    return json.dumps(
        {"has_snapshot": True, "prev_meta": parsed.get("prev_meta")},
        ensure_ascii=False,
    )


def _restore_archive_metadata_snapshot(
    task_store: Any,
    cur: Path,
    orig: Path,
    raw_prev_meta_json: str,
    *,
    code_review: bool,
) -> None:
    """回滚时恢复移动前的 archive_metadata（含 manual_override 标记）；若原无记录则删除新建记录。"""
    text = str(raw_prev_meta_json or "").strip()
    if text:
        try:
            snap = json.loads(text)
        except ValueError:
            snap = None
        if isinstance(snap, dict) and snap.get("has_snapshot"):
            prev_meta = snap.get("prev_meta")
            if isinstance(prev_meta, dict):
                o_dev, o_ino, o_size, o_mtime = _stat_identity(orig)
                if hasattr(task_store, "delete_archive_metadata"):
                    task_store.delete_archive_metadata(str(cur))
                task_store.record_archive_metadata(
                    current_path=str(orig),
                    original_path=str(prev_meta.get("original_path") or ""),
                    source_tag=str(prev_meta.get("source_tag") or ""),
                    channel_folder=str(prev_meta.get("channel_folder") or ""),
                    source_name=str(prev_meta.get("source_name") or ""),
                    extra_hint=str(prev_meta.get("extra_hint") or ""),
                    detected_code=str(prev_meta.get("detected_code") or ""),
                    category=str(prev_meta.get("category") or ""),
                    reason=str(prev_meta.get("reason") or ""),
                    manual_override=bool(prev_meta.get("manual_override")),
                    dst_dev=o_dev,
                    dst_ino=o_ino,
                    dst_size=o_size,
                    dst_mtime_ns=o_mtime,
                )
            else:
                task_store.delete_archive_metadata(str(cur))
            return

    if code_review:
        o_dev, o_ino, o_size, o_mtime = _stat_identity(orig)
        task_store.move_archive_metadata(
            str(cur),
            str(orig),
            dst_dev=o_dev,
            dst_ino=o_ino,
            dst_size=o_size,
            dst_mtime_ns=o_mtime,
        )
    else:
        task_store.delete_archive_metadata(str(cur))


def _persist_undo_batch_state(
    undo_log_path: Path,
    state: Dict[str, Any],
    task_store: Any = None,
    *,
    origin: Optional[str] = None,
) -> None:
    if origin:
        state["origin"] = origin
    if task_store is not None and hasattr(task_store, "upsert_undo_batch"):
        try:
            task_store.upsert_undo_batch(
                undo_log_path.name,
                status=str(state.get("status") or "ready"),
                completed=bool(state.get("completed")),
                restored_rows=[str(x) for x in state.get("restored_rows") or []],
                missing_rows=[str(x) for x in state.get("missing_rows") or []],
                needs_review_rows=[str(x) for x in state.get("needs_review_rows") or []],
                restored=int(state.get("restored") or 0),
                failed=int(state.get("failed") or 0),
                undone_at=state.get("undone_at"),
                origin=origin if origin is not None else (str(state.get("origin") or "") or None),
            )
        except Exception:
            pass
    try:
        _save_undo_state(undo_log_path, state)
    except OSError:
        pass


def mark_undo_batch_status(
    undo_log_path: Path,
    status: str,
    *,
    extra: Optional[Dict[str, Any]] = None,
    task_store: Any = None,
    origin: Optional[str] = None,
) -> None:
    """更新整理批次生命周期状态（SQLite 权威写入 + JSON 缓存刷新）。"""
    state = derive_undo_batch_status(undo_log_path, task_store)
    state["status"] = status
    state["updated_at"] = time.time()
    if status in {"running", "ready", "waiting_retry", "needs_review"}:
        state["completed"] = False
    elif status == "completed":
        state["completed"] = True
    if extra:
        state.update(extra)
    _persist_undo_batch_state(undo_log_path, state, task_store, origin=origin)


def read_undo_batch_status(undo_log_path: Path, task_store: Any = None) -> Dict[str, Any]:
    """读取整理批次生命周期与回滚状态（优先 SQLite 权威状态）。"""
    return derive_undo_batch_status(undo_log_path, task_store)


def verify_and_repair_undo_csv(undo_log_path: Path, task_store: Any = None) -> Dict[str, Any]:
    """核对回滚 CSV 与 SQLite 已提交 move_journal 集合；缺失/截断且身份完整时原子补写，否则阻止回滚。"""
    if task_store is None or not hasattr(task_store, "list_committed_journal_rows_for_undo_log"):
        return {"ok": True, "repaired": False, "error": ""}
    try:
        committed = task_store.list_committed_journal_rows_for_undo_log(str(undo_log_path)) or []
    except Exception as exc:
        return {"ok": False, "repaired": False, "error": f"读取已提交事务失败: {exc}"}
    if not committed:
        return {"ok": True, "repaired": False, "error": ""}

    # 去重 SQLite 已提交集合，要求每条都携带目标身份
    committed_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for r in committed:
        key = (str(r.get("dst") or ""), str(r.get("src") or ""))
        if not key[0] or not key[1]:
            continue
        committed_map[key] = r

    committed_keys: List[str] = []
    if hasattr(task_store, "get_committed_undo_row_keys"):
        try:
            committed_keys = task_store.get_committed_undo_row_keys(undo_log_path.name) or []
        except Exception:
            committed_keys = []
    if not undo_log_path.is_file():
        if committed_keys:
            return {"ok": False, "repaired": False, "error": "回滚日志缺失且已有部分回滚提交记录，无法安全重建行索引，已转人工核对"}
        existing_rows: List[Dict[str, str]] = []
        include_identity = True
        had_duplicates = False
    else:
        try:
            with undo_log_path.open("r", newline="", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                fieldnames = list(reader.fieldnames or [])
                include_identity = "dst_dev" in fieldnames
                existing_rows = list(reader)
        except OSError as exc:
            return {"ok": False, "repaired": False, "error": f"读取回滚日志失败: {exc}"}
        seen_pairs: Set[Tuple[str, str]] = set()
        had_duplicates = False
        for row in existing_rows:
            pair = (str(row.get("current_path") or ""), str(row.get("original_path") or ""))
            if pair in seen_pairs:
                had_duplicates = True
            seen_pairs.add(pair)

    existing_pairs: Set[Tuple[str, str]] = {
        (str(row.get("current_path") or ""), str(row.get("original_path") or ""))
        for row in existing_rows
    }
    missing_pairs = [k for k in committed_map.keys() if k not in existing_pairs]
    if not missing_pairs and not (had_duplicates and not committed_keys):
        return {"ok": True, "repaired": False, "error": ""}

    # 校验缺失行是否具备完整身份，禁止无身份盲补
    for key in missing_pairs:
        r = committed_map[key]
        if not str(r.get("dst_dev") or "").strip() or not str(r.get("dst_ino") or "").strip():
            return {"ok": False, "repaired": False, "error": "回滚日志缺行且 SQLite 缺少目标身份信息，已阻止回滚并转人工核对"}

    if had_duplicates and not committed_keys:
        deduped: List[Dict[str, str]] = []
        seen_d: Set[Tuple[str, str]] = set()
        for row in existing_rows:
            pair = (str(row.get("current_path") or ""), str(row.get("original_path") or ""))
            if pair in seen_d:
                continue
            seen_d.add(pair)
            deduped.append(row)
        existing_rows = deduped
    elif had_duplicates and committed_keys:
        return {"ok": False, "repaired": False, "error": "回滚日志存在重复行且已有部分回滚记录，已转人工核对"}

    rebuilt_rows: List[List[str]] = []
    for row in existing_rows:
        if include_identity:
            rebuilt_rows.append([
                str(row.get("current_path") or ""),
                str(row.get("original_path") or ""),
                str(row.get("dst_dev") or ""),
                str(row.get("dst_ino") or ""),
                str(row.get("dst_size") or ""),
                str(row.get("dst_mtime_ns") or ""),
            ])
        else:
            rebuilt_rows.append([
                str(row.get("current_path") or ""),
                str(row.get("original_path") or ""),
            ])
    for key in missing_pairs:
        r = committed_map[key]
        d_sz = r.get("dst_size") if r.get("dst_size") is not None else r.get("src_size")
        d_mt = r.get("dst_mtime_ns") if r.get("dst_mtime_ns") is not None else r.get("src_mtime_ns")
        if include_identity:
            rebuilt_rows.append([
                key[0],
                key[1],
                str(r.get("dst_dev") or ""),
                str(r.get("dst_ino") or ""),
                "" if d_sz is None else str(int(d_sz)),
                "" if d_mt is None else str(int(d_mt)),
            ])
        else:
            rebuilt_rows.append([key[0], key[1]])

    try:
        undo_log_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = undo_log_path.with_name(f".{undo_log_path.name}.{uuid4().hex}.tmp")
        with tmp_path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(UNDO_CSV_FIELDS if include_identity else ("current_path", "original_path"))
            writer.writerows(rebuilt_rows)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, undo_log_path)
        cache_key = os.path.normcase(os.path.abspath(str(undo_log_path)))
        with _UNDO_DEDUP_LOCK:
            _UNDO_DEDUP_CACHE.pop(cache_key, None)
    except OSError as exc:
        return {"ok": False, "repaired": False, "error": f"原子补写回滚日志失败: {exc}"}

    return {"ok": True, "repaired": True, "added": len(missing_pairs), "error": ""}


def recover_stale_undo_batches(data_dir: Path, task_store: Any = None) -> Dict[str, int]:
    """启动时基于 SQLite 权威状态恢复遗留 running/undoing 批次及缺失的 JSON 缓存。"""
    counts = {"ready": 0, "needs_review": 0, "completed": 0, "removed": 0}
    if not data_dir.is_dir():
        return counts
    log_names: Set[str] = set()
    for state_path in sorted(data_dir.glob("undo_log_*.csv.state.json")):
        log_names.add(state_path.name[: -len(".state.json")])
    for csv_path in sorted(data_dir.glob("undo_log_*.csv")):
        log_names.add(csv_path.name)
    if task_store is not None and hasattr(task_store, "list_undo_batch_names"):
        try:
            log_names.update(task_store.list_undo_batch_names())
        except Exception:
            pass

    for log_name in sorted(log_names):
        undo_log_path = data_dir / log_name
        state_path = _undo_state_path(undo_log_path)
        repair = verify_and_repair_undo_csv(undo_log_path, task_store)
        if not repair["ok"]:
            state = derive_undo_batch_status(undo_log_path, task_store)
            state["status"] = "needs_review"
            state["completed"] = False
            _persist_undo_batch_state(undo_log_path, state, task_store)
            counts["needs_review"] += 1
            continue
        state = derive_undo_batch_status(undo_log_path, task_store)
        incomplete_mj = {}
        if task_store is not None and hasattr(task_store, "journal_incomplete_counts_for_undo_log"):
            try:
                incomplete_mj = task_store.journal_incomplete_counts_for_undo_log(str(undo_log_path)) or {}
            except Exception:
                incomplete_mj = {}
        incomplete_uj = 0
        if task_store is not None and hasattr(task_store, "list_incomplete_undo_groups_for_log"):
            try:
                incomplete_uj = task_store.list_incomplete_undo_groups_for_log(log_name)
            except Exception:
                incomplete_uj = 0

        cur_status = str(state.get("status") or "ready")
        if cur_status == "completed":
            _persist_undo_batch_state(undo_log_path, state, task_store)
            counts["completed"] += 1
            continue
        if incomplete_mj or incomplete_uj:
            state["status"] = "needs_review"
            state["completed"] = False
            _persist_undo_batch_state(undo_log_path, state, task_store)
            counts["needs_review"] += 1
            continue
        if cur_status not in {"running", "undoing"}:
            if state_path.is_file() or (task_store is not None and hasattr(task_store, "get_undo_batch") and task_store.get_undo_batch(log_name) is not None):
                _persist_undo_batch_state(undo_log_path, state, task_store)
            continue

        total_rows = _count_csv_rows(undo_log_path)
        if total_rows > 0:
            state["status"] = "ready"
            state["completed"] = False
            _persist_undo_batch_state(undo_log_path, state, task_store)
            counts["ready"] += 1
        else:
            try:
                state_path.unlink(missing_ok=True)
            except OSError:
                pass
            if task_store is not None and hasattr(task_store, "delete_undo_batch"):
                try:
                    task_store.delete_undo_batch(log_name)
                except Exception:
                    pass
            counts["removed"] += 1
    return counts


def _stat_identity(path: Path) -> Tuple[str, str, int, int]:
    st = path.stat(follow_symlinks=False)
    return str(st.st_dev), str(st.st_ino), int(st.st_size), int(st.st_mtime_ns)


def _identity_matches(
    attrs: os.stat_result,
    *,
    dst_dev: str,
    dst_ino: str,
    dst_size: Optional[int],
    dst_mtime_ns: Optional[int],
) -> bool:
    if dst_dev and str(attrs.st_dev) != str(dst_dev):
        return False
    if dst_ino and str(attrs.st_ino) != str(dst_ino):
        return False
    if dst_size is not None and int(attrs.st_size) != int(dst_size):
        return False
    if dst_mtime_ns is not None and int(attrs.st_mtime_ns) != int(dst_mtime_ns):
        return False
    return True


def _parse_optional_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


class TargetNames:
    def __init__(self):
        self.reserved: Set[Path] = set()
        self.existing_dirs: Dict[Path, bool] = {}
        self.next_suffix: Dict[Path, int] = {}

    def _dir_exists(self, parent: Path) -> bool:
        if parent not in self.existing_dirs:
            self.existing_dirs[parent] = parent.exists()
        return self.existing_dirs[parent]

    def reserve(self, dst: Path) -> Path:
        check_disk = self._dir_exists(dst.parent)
        candidate = dst
        counter = self.next_suffix.get(dst, 1)
        while candidate in self.reserved or (check_disk and os.path.lexists(candidate)):
            candidate = dst.with_name(f"{dst.stem}_{counter}{dst.suffix}")
            counter += 1
        if counter > 1:
            self.next_suffix[dst] = counter
        self.reserved.add(candidate)
        return candidate

    def reserve_group(
        self,
        video_dst: Path,
        companion_suffixes: List[str],
    ) -> Tuple[Path, List[Path]]:
        """把主视频与全部配套文件作为完整文件组统一分配无冲突的新文件名。"""
        check_disk = self._dir_exists(video_dst.parent)
        counter = 0
        while True:
            cand_stem = video_dst.stem if counter == 0 else f"{video_dst.stem}_{counter}"
            cand_video = video_dst.with_name(f"{cand_stem}{video_dst.suffix}")
            cand_comps = [video_dst.with_name(f"{cand_stem}{sfx}") for sfx in companion_suffixes]
            group = [cand_video, *cand_comps]
            collision = any(
                item in self.reserved or (check_disk and os.path.lexists(item))
                for item in group
            )
            if not collision:
                self.reserved.update(group)
                if counter > 0:
                    self.next_suffix[video_dst] = max(self.next_suffix.get(video_dst, 1), counter + 1)
                return cand_video, cand_comps
            counter += 1


class DuplicateIndex:
    """按大小、文件头和完整 SHA-256 逐级比对，返回第一份相同文件。支持共享持久化索引缓存。"""

    def __init__(
        self,
        progress: ScanProgress,
        *,
        file_index: Any = None,
        kind: str = "video",
        force_recheck: bool = False,
    ):
        self.progress = progress
        self.file_index = file_index
        self.kind = kind
        self.force_recheck = force_recheck
        self.size_seen: Dict[int, Optional[Path]] = {}
        self.samples: Dict[Tuple[int, bytes], Path] = {}
        self.hashes: Dict[Tuple[int, bytes], Dict[str, Path]] = {}

    def sample_key(self, path: Path, size: int) -> Tuple[int, bytes]:
        self.progress.check_cancelled()
        if size < 2 * 1024 * 1024:
            return size, b""
        if self.file_index is not None:
            digest = self.file_index.get_head_hash(
                path,
                self.kind,
                force_recheck=self.force_recheck,
                progress=self.progress,
            )
            return size, digest
        with path.open("rb") as stream:
            prefix = stream.read(64 * 1024)
        self.progress.bytes_read += len(prefix)
        return size, hashlib.sha256(prefix).digest()

    def find(self, path: Path, size: int) -> Optional[Path]:
        self.progress.check_cancelled()
        if size not in self.size_seen:
            self.size_seen[size] = path
            return None
        first = self.size_seen[size]
        if first is not None:
            self.samples[self.sample_key(first, size)] = first
            self.size_seen[size] = None
        key = self.sample_key(path, size)
        if key not in self.samples:
            self.samples[key] = path
            return None
        stage = self.progress.stage
        self.progress.stage = "完整校验 SHA-256"
        try:
            if key not in self.hashes:
                candidate = self.samples[key]
                digest = file_sha256(
                    candidate,
                    progress=self.progress,
                    file_index=self.file_index,
                    kind=self.kind,
                    force_recheck=self.force_recheck,
                )
                self.hashes[key] = {digest: candidate}
            digest = file_sha256(
                path,
                progress=self.progress,
                file_index=self.file_index,
                kind=self.kind,
                force_recheck=self.force_recheck,
            )
        finally:
            self.progress.stage = stage
        if digest in self.hashes[key]:
            return self.hashes[key][digest]
        self.hashes[key][digest] = path
        return None


def move_exclusive(
    src: Path,
    dst: Path,
    *,
    expected: MovePlan | None = None,
    expected_dev: str = "",
    expected_ino: str = "",
    expected_size: Optional[int] = None,
    expected_mtime_ns: Optional[int] = None,
    progress: ScanProgress | None = None,
    journal_hook: Any = None,
) -> str:
    """同卷用硬链接，跨挂载点通过目标目录临时文件独占复制并原子发布，禁止覆盖同名文件。
    返回移动方式：'fast' 或 'copy'。
    """
    before = src.stat(follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("源文件已移动或是符号链接")
    if expected and expected.mtime_ns and (before.st_size, before.st_mtime_ns) != (expected.size, expected.mtime_ns):
        raise ValueError("扫描后文件发生变化，已跳过")
    if (expected_dev or expected_ino or expected_size is not None or expected_mtime_ns is not None) and not _identity_matches(
        before,
        dst_dev=str(expected_dev or ""),
        dst_ino=str(expected_ino or ""),
        dst_size=expected_size,
        dst_mtime_ns=expected_mtime_ns,
    ):
        raise ValueError("移动前文件身份发生变化，已跳过")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if progress:
        progress.current_bytes = 0
        progress.current_total = before.st_size
        progress.move_mode = "fast"
        progress.stage = "快速移动"
        progress.touch()

    move_mode = "fast"
    try:
        os.link(src, dst)
        dst_stat = dst.stat(follow_symlinks=False)
        if journal_hook:
            journal_hook(
                stage="published",
                move_mode="fast",
                dst_dev=str(dst_stat.st_dev),
                dst_ino=str(dst_stat.st_ino),
                dst_size=int(dst_stat.st_size),
                dst_mtime_ns=int(dst_stat.st_mtime_ns),
            )
    except FileExistsError:
        raise FileExistsError("目标已存在，已跳过") from None
    except OSError as exc:
        if exc.errno not in {errno.EXDEV, errno.EPERM, errno.ENOTSUP, errno.ENOSYS}:
            raise
        move_mode = "copy"
        err_name = errno.errorcode.get(exc.errno, str(exc.errno))
        if progress:
            progress.fallback_errors[err_name] = progress.fallback_errors.get(err_name, 0) + 1
            progress.move_mode = "copy"
            progress.stage = "正在复制"
            progress.touch()

        # 跨挂载回退复制前先检查目标可用空间
        try:
            free_bytes = shutil.disk_usage(dst.parent).free
            if free_bytes < before.st_size:
                raise OSError("目标磁盘可用空间不足，已保留源文件")
        except OSError as du_exc:
            if "可用空间不足" in str(du_exc):
                raise

        temp = dst.with_name(f".peach-move-{uuid4().hex}.tmp")
        if journal_hook:
            journal_hook(stage="copying", move_mode="copy", temp_path=str(temp))
        written = 0
        last_sample = time.monotonic()
        try:
            with src.open("rb") as reader, temp.open("xb") as output:
                while True:
                    chunk = reader.read(1024 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
                    n = len(chunk)
                    written += n
                    if progress:
                        progress.current_bytes = written
                        progress.copied_bytes += n
                        now_m = time.monotonic()
                        if now_m - last_sample >= 0.5:
                            progress.touch(copied_delta=n)
                            last_sample = now_m
                output.flush()
                os.fsync(output.fileno())
            if progress:
                progress.stage = "校验文件"
                progress.touch(copied_delta=1)
            if written != before.st_size:
                raise OSError("复制长度与源文件不符")
            after = src.stat(follow_symlinks=False)
            if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
                before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns
            ):
                raise OSError("复制期间源文件发生变化")
            shutil.copystat(src, temp)
            if progress:
                progress.stage = "提交目标"
                progress.touch()
            try:
                os.link(temp, dst)
            except FileExistsError:
                raise FileExistsError("目标已存在，已跳过") from None
            dst_stat = dst.stat(follow_symlinks=False)
            if journal_hook:
                journal_hook(
                    stage="published",
                    move_mode="copy",
                    dst_dev=str(dst_stat.st_dev),
                    dst_ino=str(dst_stat.st_ino),
                    dst_size=int(dst_stat.st_size),
                    dst_mtime_ns=int(dst_stat.st_mtime_ns),
                )
            temp.unlink(missing_ok=True)
        except Exception:
            temp.unlink(missing_ok=True)
            raise

    # 最终核对来源仍未变化后移除源文件
    after_src = src.stat(follow_symlinks=False)
    if (after_src.st_dev, after_src.st_ino, after_src.st_size, after_src.st_mtime_ns) != (
        before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns
    ):
        raise OSError("移除前源文件身份发生变化，保留双方待核对")
    src.unlink()
    if progress:
        if move_mode == "fast":
            progress.fast_moves += 1
        else:
            progress.copy_moves += 1
        progress.archived_bytes += before.st_size
        progress.current_bytes = before.st_size
        progress.touch()
    return move_mode


def execute_plans(
    plans: List[MovePlan],
    undo_log_path: Path,
    cleanup_empty_subdirs: bool = True,
    protected_roots: Optional[List[Path]] = None,
    progress: ScanProgress | None = None,
    file_index: Any = None,
    task_store: Any = None,
    task_id: str = "",
    undo_append: bool = False,
    batch_origin: str = "",
) -> Tuple[int, int, List[str], int]:
    moved = 0
    failed = 0
    errors: List[str] = []
    touched_parents: Set[Path] = set()

    planned_list = [p for p in plans if p.status == "PLANNED"]
    if not planned_list:
        return 0, 0, [], 0

    if progress:
        progress.planned_files = len(planned_list)
        progress.skipped_files = len(plans) - len(planned_list)
        progress.total_bytes = sum(p.size for p in planned_list)
        progress.succeeded_files = 0
        progress.failed_files = 0
        progress.archived_bytes = 0
        progress.copied_bytes = 0
        progress.touch()

    undo_log_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = True
    open_mode = "x"
    open_encoding = "utf-8-sig"
    include_identity = True
    if undo_append:
        if undo_log_path.exists():
            open_mode = "a"
            if undo_log_path.stat().st_size > 0:
                write_header = False
                open_encoding = "utf-8"
                with undo_log_path.open("r", newline="", encoding="utf-8-sig") as rf:
                    existing_header = next(csv.reader(rf), [])
                include_identity = "dst_dev" in existing_header

    is_code_review = undo_log_path.name.startswith("undo_log_codes_")
    effective_task_id = task_id or f"batch-{undo_log_path.stem}-{uuid4().hex[:8]}"
    from .classifier import VIDEO_EXTS

    # 按 video_group 聚合为原子文件组（未分组单文件自成一组）
    plan_groups: List[List[MovePlan]] = []
    group_index: Dict[str, List[MovePlan]] = {}
    for p in planned_list:
        if p.video_group:
            if p.video_group not in group_index:
                grp: List[MovePlan] = []
                group_index[p.video_group] = grp
                plan_groups.append(grp)
            group_index[p.video_group].append(p)
        else:
            plan_groups.append([p])

    effective_origin = batch_origin or (
        "library" if any(p.source_origin == "library" for p in planned_list)
        else ("inbox" if any(p.source_origin == "inbox" for p in planned_list) else "")
    )
    if not undo_append:
        mark_undo_batch_status(
            undo_log_path,
            "running",
            task_store=task_store,
            origin=effective_origin or None,
        )
    try:
        with undo_log_path.open(open_mode, newline="", encoding=open_encoding) as f:
            writer = csv.writer(f)
            if write_header:
                writer.writerow(UNDO_CSV_FIELDS)
            f.flush()
            seq_counter = 0
            for group in plan_groups:
                if progress and progress.is_cancelled():
                    break
                # 第一阶段：预写入整组移动意图日志（共享 group_key），确保任一成员中断都不会漏记同伴
                group_rows: List[Tuple[int, MovePlan, bool, Tuple[str, str, int, int]]] = []
                fwd_group_key = f"fwd-{effective_task_id}-{group[0].video_group or str(group[0].src)}"
                intent_error = ""
                for p in group:
                    seq_counter += 1
                    cur_seq = seq_counter
                    has_journal = False
                    src_id: Tuple[str, str, int, int] = ("", "", p.size, p.mtime_ns)
                    try:
                        st = p.src.stat(follow_symlinks=False)
                        src_id = (str(st.st_dev), str(st.st_ino), int(st.st_size), int(st.st_mtime_ns))
                    except OSError as exc:
                        intent_error = f"{p.src} -> {p.dst}: {exc}"
                        break
                    if task_store is not None:
                        try:
                            item_meta = None
                            if p.src.suffix.lower() in VIDEO_EXTS:
                                prev_meta = None
                                if is_code_review and hasattr(task_store, "get_archive_metadata"):
                                    try:
                                        prev_meta = task_store.get_archive_metadata(str(p.src))
                                    except Exception:
                                        prev_meta = None
                                src_hint = p.source_hint if isinstance(p.source_hint, dict) else {}
                                item_meta = {
                                    "detected_code": p.detected_code,
                                    "category": p.category,
                                    "reason": p.reason,
                                    "is_code_review": is_code_review,
                                    "manual_override": bool(p.manual_override),
                                    "source_origin": p.source_origin,
                                    "create_if_missing": bool(p.manual_override or p.source_origin in ("inbox", "library")),
                                    "source_tag": str(src_hint.get("source_tag") or ""),
                                    "channel_folder": str(src_hint.get("channel_folder") or ""),
                                    "source_name": str(src_hint.get("source_name") or ""),
                                    "extra_hint": str(src_hint.get("extra_hint") or ""),
                                    "had_prev_meta": is_code_review,
                                    "prev_meta": prev_meta,
                                }
                            task_store.journal_intent(
                                effective_task_id, cur_seq,
                                src=str(p.src), dst=str(p.dst),
                                src_dev=src_id[0], src_ino=src_id[1],
                                src_size=src_id[2], src_mtime_ns=src_id[3],
                                undo_log=str(undo_log_path),
                                group_key=fwd_group_key,
                                meta=item_meta,
                            )
                            has_journal = True
                        except OSError as exc:
                            intent_error = f"{p.src} -> {p.dst}: {exc}"
                            break
                    group_rows.append((cur_seq, p, has_journal, src_id))

                if intent_error:
                    if task_store is not None:
                        stage_updates = [(g_seq, "failed", intent_error) for g_seq, _, g_has, _ in group_rows if g_has]
                        if hasattr(task_store, "update_journal_stages_atomic"):
                            try:
                                task_store.update_journal_stages_atomic(effective_task_id, stage_updates)
                            except Exception:
                                pass
                        else:
                            for g_seq, st_name, st_err in stage_updates:
                                try:
                                    task_store.journal_update(effective_task_id, g_seq, stage=st_name, error=st_err)
                                except Exception:
                                    pass
                    failed += len(group)
                    errors.append(intent_error)
                    if progress:
                        progress.failed_files = failed
                        progress.files += len(group)
                        progress.touch()
                    continue

                # 第二阶段：成组移动；任一成员失败立即核验发布身份后反向撤回，原子结束未尝试成员
                moved_items: List[Tuple[int, MovePlan, bool, Dict[str, Any]]] = []
                published_ids: Dict[int, Dict[str, Any]] = {}
                failed_seq: Optional[int] = None
                group_move_error = ""
                for g_seq, p, g_has, src_id in group_rows:
                    if progress:
                        progress.current_index = g_seq
                        progress.current_name = p.src.name
                        progress.current_bytes = 0
                        progress.current_total = p.size
                        progress.touch()
                    def _make_hook(target_seq: int, write_db: bool):
                        def _hk(**kw: Any) -> None:
                            if kw.get("stage") == "published":
                                published_ids[target_seq] = {
                                    "dst_dev": str(kw.get("dst_dev") or ""),
                                    "dst_ino": str(kw.get("dst_ino") or ""),
                                    "dst_size": kw.get("dst_size"),
                                    "dst_mtime_ns": kw.get("dst_mtime_ns"),
                                }
                            if write_db and task_store is not None:
                                task_store.journal_update(effective_task_id, target_seq, **kw)
                        return _hk
                    hook = _make_hook(g_seq, g_has)
                    try:
                        move_exclusive(
                            p.src,
                            p.dst,
                            expected=p,
                            expected_dev=src_id[0],
                            expected_ino=src_id[1],
                            expected_size=src_id[2],
                            expected_mtime_ns=src_id[3],
                            progress=progress,
                            journal_hook=hook,
                        )
                        pub_id = published_ids.get(g_seq)
                        if pub_id and pub_id.get("dst_dev") and pub_id.get("dst_ino"):
                            m_id = dict(pub_id)
                        else:
                            d_dev = d_ino = ""
                            d_size: Optional[int] = None
                            d_mtime: Optional[int] = None
                            try:
                                d_dev, d_ino, d_size, d_mtime = _stat_identity(p.dst)
                            except OSError:
                                pass
                            m_id = {"dst_dev": d_dev, "dst_ino": d_ino, "dst_size": d_size, "dst_mtime_ns": d_mtime}
                        moved_items.append((g_seq, p, g_has, m_id))
                    except (OSError, ValueError) as exc:
                        failed_seq = g_seq
                        group_move_error = f"{p.src} -> {p.dst}: {exc}"
                        break

                if group_move_error:
                    revert_errors: List[str] = []
                    stage_map: Dict[int, Tuple[str, str]] = {}
                    for m_seq, mp, m_has, m_id in reversed(moved_items):
                        if not _item_matches_undo_dst_identity(mp.dst, m_id):
                            revert_errors.append(f"撤回前目标身份不符，保留现场 {mp.dst}")
                            if m_has:
                                stage_map[m_seq] = ("manual_review", "撤回前目标身份不符")
                            continue
                        try:
                            move_exclusive(
                                mp.dst,
                                mp.src,
                                expected_dev=str(m_id.get("dst_dev") or ""),
                                expected_ino=str(m_id.get("dst_ino") or ""),
                                expected_size=_parse_optional_int(m_id.get("dst_size")),
                                expected_mtime_ns=_parse_optional_int(m_id.get("dst_mtime_ns")),
                            )
                            if m_has:
                                stage_map[m_seq] = ("reverted", "同组其他文件失败，已自动撤回")
                        except Exception as rev_exc:
                            revert_errors.append(f"撤回失败 {mp.dst} -> {mp.src}: {rev_exc}")
                            if m_has:
                                stage_map[m_seq] = ("manual_review", str(rev_exc))
                    if task_store is not None:
                        updates = []
                        for g_seq, _, g_has, _ in group_rows:
                            if not g_has:
                                continue
                            if g_seq in stage_map:
                                updates.append((g_seq, stage_map[g_seq][0], stage_map[g_seq][1]))
                            elif g_seq == failed_seq:
                                updates.append((g_seq, "failed", group_move_error))
                            else:
                                updates.append((g_seq, "not_started", f"同组前序文件失败，未执行：{group_move_error}"))
                        if hasattr(task_store, "update_journal_stages_atomic"):
                            try:
                                task_store.update_journal_stages_atomic(effective_task_id, updates)
                            except Exception:
                                pass
                        else:
                            for g_seq, st_name, st_err in updates:
                                try:
                                    task_store.journal_update(effective_task_id, g_seq, stage=st_name, error=st_err)
                                except Exception:
                                    pass
                    failed += len(group)
                    err_msg = group_move_error
                    if revert_errors:
                        err_msg += "；" + "；".join(revert_errors)
                    errors.append(err_msg)
                    if progress:
                        progress.failed_files = failed
                        progress.files += len(group)
                        progress.touch()
                    continue

                # 第三阶段：整组移动成功后写入回滚 CSV，并原子提交 journal + archive_metadata
                for _, p, _, m_id in moved_items:
                    if include_identity:
                        writer.writerow([
                            str(p.dst),
                            str(p.src),
                            m_id["dst_dev"],
                            m_id["dst_ino"],
                            "" if m_id["dst_size"] is None else str(m_id["dst_size"]),
                            "" if m_id["dst_mtime_ns"] is None else str(m_id["dst_mtime_ns"]),
                        ])
                    else:
                        writer.writerow([str(p.dst), str(p.src)])
                f.flush()

                for g_seq, p, g_has, m_id in moved_items:
                    dst_dev = str(m_id["dst_dev"] or "")
                    dst_ino = str(m_id["dst_ino"] or "")
                    dst_size = m_id["dst_size"]
                    dst_mtime_ns = m_id["dst_mtime_ns"]
                    if task_store is not None:
                        is_vid = p.src.suffix.lower() in VIDEO_EXTS
                        try:
                            if hasattr(task_store, "commit_journal_and_metadata") and g_has:
                                if is_vid and is_code_review:
                                    meta_payload: Dict[str, Any] = {
                                        "detected_code": p.detected_code,
                                        "category": p.category,
                                        "reason": p.reason,
                                    }
                                    if p.manual_override or p.source_origin in ("inbox", "library"):
                                        src_hint = p.source_hint if isinstance(p.source_hint, dict) else {}
                                        meta_payload.update({
                                            "manual_override": bool(p.manual_override),
                                            "create_if_missing": True,
                                            "source_tag": str(src_hint.get("source_tag") or ""),
                                            "channel_folder": str(src_hint.get("channel_folder") or ""),
                                            "source_name": str(src_hint.get("source_name") or ""),
                                            "extra_hint": str(src_hint.get("extra_hint") or ""),
                                        })
                                    task_store.commit_journal_and_metadata(
                                        effective_task_id, g_seq,
                                        archive_meta=meta_payload,
                                        move_old_path=str(p.src),
                                        move_new_path=str(p.dst),
                                        dst_dev=dst_dev,
                                        dst_ino=dst_ino,
                                        dst_size=dst_size,
                                        dst_mtime_ns=dst_mtime_ns,
                                    )
                                elif is_vid:
                                    task_store.commit_journal_and_metadata(
                                        effective_task_id, g_seq,
                                        archive_meta={
                                            "current_path": str(p.dst),
                                            "original_path": str(p.src),
                                            "detected_code": p.detected_code,
                                            "category": p.category,
                                            "reason": p.reason,
                                        },
                                        dst_dev=dst_dev,
                                        dst_ino=dst_ino,
                                        dst_size=dst_size or 0,
                                        dst_mtime_ns=dst_mtime_ns or 0,
                                    )
                                else:
                                    task_store.commit_journal_and_metadata(effective_task_id, g_seq)
                            else:
                                if g_has:
                                    task_store.journal_update(effective_task_id, g_seq, stage="committed")
                                if is_vid and is_code_review:
                                    task_store.move_archive_metadata(
                                        str(p.src), str(p.dst),
                                        category=p.category, detected_code=p.detected_code, reason=p.reason,
                                        dst_dev=dst_dev, dst_ino=dst_ino, dst_size=dst_size, dst_mtime_ns=dst_mtime_ns,
                                    )
                                elif is_vid:
                                    task_store.record_archive_metadata(
                                        current_path=str(p.dst), original_path=str(p.src),
                                        detected_code=p.detected_code, category=p.category, reason=p.reason,
                                        dst_dev=dst_dev, dst_ino=dst_ino, dst_size=dst_size or 0, dst_mtime_ns=dst_mtime_ns or 0,
                                    )
                        except Exception as exc:
                            failed += 1
                            errors.append(f"{p.dst}: 分类元数据/事务提交失败（已保留恢复日志）：{exc}")
                            if progress:
                                progress.failed_files = failed
                            continue
                    if file_index is not None:
                        try:
                            file_index.record_move(p.src, p.dst)
                        except Exception:
                            pass
                    touched_parents.add(p.src.parent.resolve())
                    moved += 1
                    if progress:
                        progress.succeeded_files = moved
                        progress.files += 1
                        progress.touch()
    finally:
        if not undo_append:
            incomplete_mj = {}
            if task_store is not None and hasattr(task_store, "journal_incomplete_counts_for_undo_log"):
                try:
                    incomplete_mj = task_store.journal_incomplete_counts_for_undo_log(str(undo_log_path)) or {}
                except Exception:
                    incomplete_mj = {}
            if incomplete_mj:
                mark_undo_batch_status(undo_log_path, "needs_review", task_store=task_store, origin=effective_origin or None)
            elif moved > 0:
                mark_undo_batch_status(undo_log_path, "ready", task_store=task_store, origin=effective_origin or None)
            else:
                try:
                    _undo_state_path(undo_log_path).unlink(missing_ok=True)
                except OSError:
                    pass
                if task_store is not None and hasattr(task_store, "delete_undo_batch"):
                    try:
                        task_store.delete_undo_batch(undo_log_path.name)
                    except Exception:
                        pass

    removed_dirs = 0
    if cleanup_empty_subdirs and touched_parents:
        removed_dirs = _cleanup_empty_subdirs(touched_parents, protected_roots or [])

    return moved, failed, errors, removed_dirs


def append_undo_row_dedup(
    undo_log_path: Path,
    dst_str: str,
    src_str: str,
    *,
    dst_dev: str = "",
    dst_ino: str = "",
    dst_size: Optional[int] = None,
    dst_mtime_ns: Optional[int] = None,
) -> None:
    """均摊 O(1) 幂等追加回滚 CSV（含目标文件身份指纹），避免每行重读整个 CSV。"""
    cache_key = os.path.normcase(os.path.abspath(str(undo_log_path)))
    with _UNDO_DEDUP_LOCK:
        exists = False
        cur_sig: Optional[Tuple[int, int, int, int]] = None
        try:
            st = undo_log_path.stat()
            if st.st_size > 0:
                exists = True
                cur_sig = (int(st.st_dev), int(st.st_ino), int(st.st_size), int(st.st_mtime_ns))
        except OSError:
            exists = False

        include_identity = True
        existing: Set[Tuple[str, str]]
        cached = _UNDO_DEDUP_CACHE.get(cache_key)
        if exists and cached is not None and cached[0] == cur_sig:
            _, include_identity, existing = cached
        elif exists:
            existing = set()
            with undo_log_path.open("r", newline="", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                include_identity = "dst_dev" in (reader.fieldnames or [])
                for row in reader:
                    existing.add((row.get("current_path", ""), row.get("original_path", "")))
            if cur_sig is not None:
                _UNDO_DEDUP_CACHE[cache_key] = (cur_sig, include_identity, existing)
        else:
            existing = set()

        if (dst_str, src_str) in existing:
            return
        if include_identity and not dst_dev:
            try:
                dst_dev, dst_ino, dst_size, dst_mtime_ns = _stat_identity(Path(dst_str))
            except OSError:
                pass
        undo_log_path.parent.mkdir(parents=True, exist_ok=True)
        open_mode = "a" if exists else "w"
        open_encoding = "utf-8" if exists else "utf-8-sig"
        with undo_log_path.open(open_mode, newline="", encoding=open_encoding) as f:
            writer = csv.writer(f)
            if not exists:
                writer.writerow(UNDO_CSV_FIELDS)
            if include_identity:
                writer.writerow([
                    dst_str,
                    src_str,
                    str(dst_dev or ""),
                    str(dst_ino or ""),
                    "" if dst_size is None else str(int(dst_size)),
                    "" if dst_mtime_ns is None else str(int(dst_mtime_ns)),
                ])
            else:
                writer.writerow([dst_str, src_str])
            f.flush()
        existing.add((dst_str, src_str))
        try:
            new_st = undo_log_path.stat()
            new_sig = (int(new_st.st_dev), int(new_st.st_ino), int(new_st.st_size), int(new_st.st_mtime_ns))
            if len(_UNDO_DEDUP_CACHE) > 32 and cache_key not in _UNDO_DEDUP_CACHE:
                _UNDO_DEDUP_CACHE.pop(next(iter(_UNDO_DEDUP_CACHE)), None)
            _UNDO_DEDUP_CACHE[cache_key] = (new_sig, include_identity, existing)
        except OSError:
            _UNDO_DEDUP_CACHE.pop(cache_key, None)


_append_undo_row_dedup = append_undo_row_dedup


def _reconcile_forward_groups(task_store: Any, file_index: Any = None) -> Dict[str, int]:
    """整组恢复正向整理中断：若同组仅部分成员已移入库，则核验身份后整组撤回源目录，绝不拆散。"""
    counts = {"reverted": 0, "manual_review": 0}
    if not hasattr(task_store, "list_incomplete_journal_groups"):
        return counts
    incomplete_groups = task_store.list_incomplete_journal_groups()
    for (undo_log_name, group_key), items in incomplete_groups.items():
        if len(items) <= 1:
            continue
        moved_items: List[Dict[str, Any]] = []
        pending_items: List[Dict[str, Any]] = []
        conflict = False
        for row in items:
            src = Path(row["src"])
            dst = Path(row["dst"])
            s_ex = src.exists()
            d_ex = dst.exists()
            if s_ex and d_ex:
                conflict = True
            elif not s_ex and d_ex:
                moved_items.append(row)
            elif s_ex and not d_ex:
                pending_items.append(row)
            else:
                conflict = True

        # 全组都已到达目标（如仅 CSV 写入失败）交给后续单条 committed/补写逻辑统一提交
        if not conflict and moved_items and not pending_items:
            continue

        # 组内仅部分已移入目标：整组预校验身份后将已移成员撤回源目录
        if not conflict and moved_items and pending_items:
            pre_ok = True
            for row in moved_items:
                src = Path(row["src"])
                dst = Path(row["dst"])
                if dst.is_symlink() or not dst.is_file() or not src.parent.is_dir():
                    pre_ok = False
                    break
                try:
                    d_st = dst.stat(follow_symlinks=False)
                except OSError:
                    pre_ok = False
                    break
                exp_dev = str(row.get("dst_dev") or "")
                exp_ino = str(row.get("dst_ino") or "")
                raw_d_sz = _parse_optional_int(row.get("dst_size"))
                raw_d_mt = _parse_optional_int(row.get("dst_mtime_ns"))
                exp_sz = raw_d_sz if raw_d_sz is not None else _parse_optional_int(row.get("src_size"))
                exp_mt = raw_d_mt if raw_d_mt is not None else _parse_optional_int(row.get("src_mtime_ns"))
                if not exp_dev or not exp_ino or not _identity_matches(
                    d_st, dst_dev=exp_dev, dst_ino=exp_ino, dst_size=exp_sz, dst_mtime_ns=exp_mt
                ):
                    pre_ok = False
                    break
            if pre_ok:
                for row in pending_items:
                    src = Path(row["src"])
                    if src.is_symlink() or not src.is_file():
                        pre_ok = False
                        break
                    try:
                        s_st = src.stat(follow_symlinks=False)
                    except OSError:
                        pre_ok = False
                        break
                    if not _identity_matches(
                        s_st,
                        dst_dev=str(row.get("src_dev") or ""),
                        dst_ino=str(row.get("src_ino") or ""),
                        dst_size=_parse_optional_int(row.get("src_size")),
                        dst_mtime_ns=_parse_optional_int(row.get("src_mtime_ns")),
                    ):
                        pre_ok = False
                        break
            if pre_ok:
                revert_ok = True
                for row in reversed(moved_items):
                    src = Path(row["src"])
                    dst = Path(row["dst"])
                    try:
                        move_exclusive(dst, src)
                        if file_index is not None:
                            try:
                                file_index.record_move(dst, src)
                            except Exception:
                                pass
                    except Exception:
                        revert_ok = False
                        break
                if revert_ok:
                    for row in items:
                        temp = Path(row["temp_path"]) if row.get("temp_path") else None
                        if temp and temp.name.startswith(".peach-move-") and temp.exists():
                            temp.unlink(missing_ok=True)
                        task_store.journal_update(
                            row["task_id"], row["seq"], stage="reverted", error="正向整理中断，已整组撤回源目录"
                        )
                        if hasattr(task_store, "delete_archive_metadata") and row.get("dst"):
                            try:
                                task_store.delete_archive_metadata(str(row["dst"]))
                            except Exception:
                                pass
                    counts["reverted"] += 1
                    continue

        # 其余不确定/冲突/身份不符情况：整组冻结为 manual_review
        for row in items:
            task_store.journal_update(
                row["task_id"], row["seq"], stage="manual_review", error="正向整理组状态异常或身份不符，已冻结待人工核对"
            )
        if items and items[0].get("undo_log"):
            mark_undo_batch_status(Path(items[0]["undo_log"]), "needs_review", task_store=task_store)
        counts["manual_review"] += 1
    return counts


def reconcile_interrupted_moves(task_store: Any, file_index: Any = None) -> Dict[str, int]:
    """启动或手动核对未提交的正向移动日志（先整组恢复，再补齐全组已移入项的 CSV 与元数据，幂等）。"""
    counts = {"committed": 0, "cleaned_temp": 0, "both_exist_matched": 0, "reverted": 0, "manual_review": 0}
    grp_counts = _reconcile_forward_groups(task_store, file_index)
    counts["reverted"] += grp_counts["reverted"]
    counts["manual_review"] += grp_counts["manual_review"]
    touched_logs: Set[Path] = set()

    for row in task_store.list_incomplete_journal():
        task_id = row["task_id"]
        seq = row["seq"]
        src = Path(row["src"])
        dst = Path(row["dst"])
        temp = Path(row["temp_path"]) if row["temp_path"] else None
        src_exists = src.exists()
        dst_exists = dst.exists()

        # 情况 1：来源已移除且目标存在，核对目标身份与记录一致 -> 补齐回滚 CSV 与索引
        if not src_exists and dst_exists:
            try:
                dst_st = dst.stat(follow_symlinks=False)
                raw_d_sz = _parse_optional_int(row.get("dst_size"))
                raw_d_mt = _parse_optional_int(row.get("dst_mtime_ns"))
                exp_sz = raw_d_sz if raw_d_sz is not None else _parse_optional_int(row.get("src_size"))
                exp_mt = raw_d_mt if raw_d_mt is not None else _parse_optional_int(row.get("src_mtime_ns"))
                if (
                    row["dst_dev"]
                    and not dst.is_symlink()
                    and _identity_matches(
                        dst_st,
                        dst_dev=str(row["dst_dev"]),
                        dst_ino=str(row["dst_ino"]),
                        dst_size=exp_sz,
                        dst_mtime_ns=exp_mt,
                    )
                ):
                    if row["undo_log"]:
                        u_path = Path(row["undo_log"])
                        append_undo_row_dedup(
                            u_path,
                            str(dst),
                            str(src),
                            dst_dev=str(dst_st.st_dev),
                            dst_ino=str(dst_st.st_ino),
                            dst_size=int(dst_st.st_size),
                            dst_mtime_ns=int(dst_st.st_mtime_ns),
                        )
                        touched_logs.add(u_path)
                    raw_meta_json = str(row.get("meta_json") or "").strip()
                    meta_data: Optional[Dict[str, Any]] = None
                    if raw_meta_json:
                        try:
                            parsed_meta = json.loads(raw_meta_json)
                            if isinstance(parsed_meta, dict):
                                meta_data = parsed_meta
                        except ValueError:
                            meta_data = None
                    if hasattr(task_store, "commit_journal_and_metadata"):
                        if meta_data and meta_data.get("is_code_review"):
                            rec_meta: Dict[str, Any] = {
                                "detected_code": meta_data.get("detected_code"),
                                "category": meta_data.get("category"),
                                "reason": meta_data.get("reason"),
                            }
                            if meta_data.get("create_if_missing") or meta_data.get("manual_override") or meta_data.get("source_origin") in ("inbox", "library"):
                                rec_meta.update({
                                    "create_if_missing": True,
                                    "manual_override": bool(meta_data.get("manual_override")),
                                    "source_tag": str(meta_data.get("source_tag") or ""),
                                    "channel_folder": str(meta_data.get("channel_folder") or ""),
                                    "source_name": str(meta_data.get("source_name") or ""),
                                    "extra_hint": str(meta_data.get("extra_hint") or ""),
                                })
                            task_store.commit_journal_and_metadata(
                                task_id, seq,
                                archive_meta=rec_meta,
                                move_old_path=str(src),
                                move_new_path=str(dst),
                                dst_dev=str(dst_st.st_dev),
                                dst_ino=str(dst_st.st_ino),
                                dst_size=int(dst_st.st_size),
                                dst_mtime_ns=int(dst_st.st_mtime_ns),
                            )
                        elif meta_data:
                            task_store.commit_journal_and_metadata(
                                task_id, seq,
                                archive_meta={
                                    "current_path": str(dst),
                                    "original_path": str(src),
                                    "source_tag": str(meta_data.get("source_tag") or ""),
                                    "channel_folder": str(meta_data.get("channel_folder") or ""),
                                    "source_name": str(meta_data.get("source_name") or ""),
                                    "extra_hint": str(meta_data.get("extra_hint") or ""),
                                    "detected_code": str(meta_data.get("detected_code") or ""),
                                    "category": str(meta_data.get("category") or ""),
                                    "reason": str(meta_data.get("reason") or ""),
                                    "manual_override": bool(meta_data.get("manual_override")),
                                },
                                dst_dev=str(dst_st.st_dev),
                                dst_ino=str(dst_st.st_ino),
                                dst_size=int(dst_st.st_size),
                                dst_mtime_ns=int(dst_st.st_mtime_ns),
                            )
                        else:
                            task_store.commit_journal_and_metadata(task_id, seq)
                    else:
                        task_store.journal_update(task_id, seq, stage="committed", error="")
                    if file_index is not None:
                        file_index.record_move(src, dst)
                    counts["committed"] += 1
                    continue
            except OSError:
                pass
            task_store.journal_update(task_id, seq, stage="manual_review", error="目标身份与中断前记录不符，请人工核对")
            counts["manual_review"] += 1
            continue

        # 情况 2：来源仍存在，仅有本任务的部分临时文件 -> 清理孤立临时文件并标为可重试
        if src_exists and not dst_exists:
            try:
                src_st = src.stat(follow_symlinks=False)
                if (
                    str(src_st.st_dev) == row["src_dev"]
                    and str(src_st.st_ino) == row["src_ino"]
                    and src_st.st_size == row["src_size"]
                ):
                    if temp and temp.name.startswith(".peach-move-") and temp.exists():
                        temp.unlink(missing_ok=True)
                    task_store.journal_update(task_id, seq, stage="failed", error="中断时未发布，已清理临时文件，可重新预览继续")
                    counts["cleaned_temp"] += 1
                    continue
            except OSError:
                pass
            task_store.journal_update(task_id, seq, stage="manual_review", error="来源文件已变化，请人工核对")
            counts["manual_review"] += 1
            continue

        # 情况 3：来源与正式目标都存在 -> 硬链接核对 dev/ino，复制件核对完整 SHA-256
        if src_exists and dst_exists:
            try:
                src_st = src.stat(follow_symlinks=False)
                dst_st = dst.stat(follow_symlinks=False)
                same_inode = (src_st.st_dev, src_st.st_ino) == (dst_st.st_dev, dst_st.st_ino)
                same_content = same_inode or (
                    src_st.st_size == dst_st.st_size and file_sha256(src) == file_sha256(dst)
                )
                if same_content:
                    if temp and temp.name.startswith(".peach-move-") and temp.exists():
                        temp.unlink(missing_ok=True)
                    task_store.journal_update(task_id, seq, stage="both_exist_matched", error="源与目标内容一致，等待确认清理源件")
                    counts["both_exist_matched"] += 1
                    continue
            except OSError:
                pass
            task_store.journal_update(task_id, seq, stage="manual_review", error="源与目标均存在且内容不匹配，保留现场")
            counts["manual_review"] += 1
            continue

        # 情况 4：两端均缺失或无法确认
        task_store.journal_update(task_id, seq, stage="manual_review", error="源与目标均不可见，请核对挂载与文件状态")
        counts["manual_review"] += 1

    # 补写 CSV 并提交事务后，按 SQLite 权威状态刷新批次状态（使此前过期 completed / 可修复 needs_review 失效）
    for u_path in touched_logs:
        refreshed = derive_undo_batch_status(u_path, task_store)
        incomplete_mj = (
            task_store.journal_incomplete_counts_for_undo_log(str(u_path))
            if hasattr(task_store, "journal_incomplete_counts_for_undo_log")
            else {}
        )
        incomplete_uj = (
            task_store.list_incomplete_undo_groups_for_log(u_path.name)
            if hasattr(task_store, "list_incomplete_undo_groups_for_log")
            else 0
        )
        total_rows = _count_csv_rows(u_path)
        if (
            refreshed.get("status") == "needs_review"
            and not incomplete_mj
            and not incomplete_uj
            and not refreshed.get("needs_review_rows")
            and int(refreshed.get("failed") or 0) == 0
            and total_rows > 0
            and len(refreshed.get("restored_rows") or []) < total_rows
        ):
            refreshed["status"] = "ready"
            refreshed["completed"] = False
        _persist_undo_batch_state(u_path, refreshed, task_store)

    return counts


def probe_move_capability(sources_dir: Path, target_dir: Path) -> Dict[str, Any]:
    """用 16 字节隔离临时样本实测归档与回滚两个方向是否支持同卷硬链接，测完立即清理。"""
    result: Dict[str, Any] = {
        "sources_dir": str(sources_dir),
        "target_dir": str(target_dir),
        "same_device": False,
        "archive_fast": False,
        "archive_error": "",
        "undo_fast": False,
        "undo_error": "",
    }
    if not sources_dir.is_dir() or not target_dir.is_dir():
        result["archive_error"] = "目录不存在或离线"
        return result
    s_st = sources_dir.stat()
    t_st = target_dir.stat()
    result["sources_dev"] = str(s_st.st_dev)
    result["target_dev"] = str(t_st.st_dev)
    result["same_device"] = s_st.st_dev == t_st.st_dev

    tok = uuid4().hex
    p_src = sources_dir / f".peach-probe-{tok}.tmp"
    p_dst = target_dir / f".peach-probe-{tok}.tmp"
    p_back = sources_dir / f".peach-probe-back-{tok}.tmp"
    try:
        p_src.write_bytes(b"peach-tidy-probe")
        try:
            os.link(p_src, p_dst)
            result["archive_fast"] = True
        except OSError as exc:
            result["archive_error"] = errno.errorcode.get(exc.errno, str(exc))
            p_dst.write_bytes(b"peach-tidy-probe")

        try:
            os.link(p_dst, p_back)
            result["undo_fast"] = True
        except OSError as exc:
            result["undo_error"] = errno.errorcode.get(exc.errno, str(exc))
    finally:
        p_src.unlink(missing_ok=True)
        p_dst.unlink(missing_ok=True)
        p_back.unlink(missing_ok=True)
    return result


def _cleanup_empty_subdirs(touched_parents: Set[Path], protected_roots: List[Path]) -> int:
    """只删除变空的子分类目录，严格保留顶层源主目录以及 Peach 已挂载的受保护目录。"""
    protected_resolved = {p.resolve() for p in protected_roots}
    protected_rel_suffixes = {
        ("tg", "tg-v"),
        ("tg", "tg-i"),
        ("x", "x-v"),
        ("x", "x-i"),
    }

    def is_protected(d: Path) -> bool:
        d_res = d.resolve()
        if d_res in protected_resolved:
            return True
        if any(d_res in r.parents for r in protected_resolved):
            return True
        parts_low = tuple(p.lower() for p in d_res.parts[-2:])
        if parts_low in protected_rel_suffixes:
            return True
        return False

    removed = 0
    candidates: Set[Path] = set()
    for parent in touched_parents:
        cur = parent
        while True:
            if is_protected(cur):
                break
            candidates.add(cur)
            if cur.parent == cur:
                break
            cur = cur.parent

    for d in sorted(candidates, key=lambda x: len(x.parts), reverse=True):
        if is_protected(d) or not d.exists():
            continue
        try:
            if not any(d.iterdir()):
                d.rmdir()
                removed += 1
        except OSError:
            pass
    return removed


def remap_legacy_path(path: Path, old_root: Optional[Path], new_root: Path) -> Path:
    """切换挂载点时按路径组件将历史根目录安全转换为当前根目录。"""
    if old_root is None:
        return path
    try:
        rel = path.relative_to(old_root)
    except ValueError:
        return path
    if ".." in rel.parts:
        raise ValueError("历史路径包含非法越界组件")
    return new_root.joinpath(*rel.parts)


def review_archived_codes(
    logs: Path,
    source: Path,
    target: Path,
    progress: ScanProgress,
    legacy_source: Optional[Path] = None,
    legacy_target: Optional[Path] = None,
    *,
    task_store: Any = None,
) -> List[MovePlan]:
    """结合持久化分类依据、原来源和当前文件名复核三大类，同时处理待整理目录。"""
    from .classifier import (
        INBOX,
        SCRAPABLE,
        VIDEO_CATEGORIES,
        VIDEO_EXTS,
        clean_filename_stem,
        index_companions,
        video_folder,
        video_type,
    )
    from .scrape_codes import identify_code

    source, target = source.resolve(), target.resolve()
    originals: Dict[Path, Path] = {}
    archive_meta: Dict[Path, Dict[str, Any]] = {}
    incomplete_dsts: Set[Path] = set()
    progress.stage = "读取归档记录"
    if task_store is not None and hasattr(task_store, "list_incomplete_journal_dsts"):
        try:
            for d_str in task_store.list_incomplete_journal_dsts() or ():
                incomplete_dsts.add(remap_legacy_path(Path(d_str), legacy_target, target))
        except Exception:
            pass
    if task_store is not None and hasattr(task_store, "list_archive_metadata"):
        try:
            raw_meta = task_store.list_archive_metadata() or {}
        except Exception:
            raw_meta = {}
        for cur_str, item in raw_meta.items():
            progress.check_cancelled()
            cur_path = remap_legacy_path(Path(cur_str), legacy_target, target)
            if cur_path.suffix.lower() not in VIDEO_EXTS or not cur_path.is_relative_to(target):
                continue
            archive_meta[cur_path] = item
            orig_str = str(item.get("original_path") or "").strip()
            if orig_str:
                orig_path = remap_legacy_path(Path(orig_str), legacy_source, source)
                if orig_path.is_relative_to(source) and ".." not in orig_path.parts + cur_path.parts:
                    originals[cur_path] = orig_path

    for log in sorted(logs.glob("undo_log_*.csv")):
        if log.is_symlink() or log.name.startswith("undo_log_codes_"):
            continue
        with log.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                progress.check_cancelled()
                current = remap_legacy_path(Path(row["current_path"]), legacy_target, target)
                if current.suffix.lower() not in VIDEO_EXTS or not current.is_relative_to(target):
                    continue
                original = remap_legacy_path(Path(row["original_path"]), legacy_source, source)
                if not original.is_relative_to(source) or ".." in original.parts + current.parts:
                    continue
                parts = current.relative_to(target).parts
                if len(parts) >= 2 and parts[0] in VIDEO_CATEGORIES:
                    originals[current] = original

    plans: List[MovePlan] = []
    reserved: Set[Path] = set()
    progress.stage = "复核已归档分类"
    for category in sorted(VIDEO_CATEGORIES):
        root = target / category
        if root.is_symlink() or not root.is_dir():
            continue
        for directory, children, filenames in os.walk(root):
            progress.check_cancelled()
            children[:] = sorted(d for d in children if not d.startswith(".") and d != "@eaDir")
            parent = Path(directory)
            progress.directories += 1
            files = [parent / name for name in sorted(filenames) if not name.startswith(".")]
            videos = [p for p in files if p.suffix.lower() in VIDEO_EXTS]
            stems = Counter(p.stem.lower() for p in videos)
            companions = index_companions(videos, files)
            for video in videos:
                progress.check_cancelled()
                progress.files += 1
                if video.is_symlink() or not video.is_file() or video.resolve() != video:
                    continue
                if video in incomplete_dsts:
                    plans.append(MovePlan(
                        video, video, "待核对",
                        "该文件移动事务或分类元数据尚未提交恢复，暂不参与自动分类复核",
                        status="REVIEW", review=True,
                    ))
                    continue
                relative = parent.relative_to(root)
                original = originals.get(video)
                meta = archive_meta.get(video)
                if meta is not None and (meta.get("dst_dev") or meta.get("dst_ino")):
                    try:
                        v_attrs = video.stat(follow_symlinks=False)
                        if not _identity_matches(
                            v_attrs,
                            dst_dev=str(meta.get("dst_dev") or ""),
                            dst_ino=str(meta.get("dst_ino") or ""),
                            dst_size=_parse_optional_int(meta.get("dst_size")),
                            dst_mtime_ns=_parse_optional_int(meta.get("dst_mtime_ns")),
                        ):
                            meta = None
                    except OSError:
                        meta = None
                if meta is not None and meta.get("manual_override"):
                    continue

                directories = relative.parts
                if original:
                    directories += original.parent.relative_to(source).parts
                if meta is not None:
                    extra_dirs = tuple(
                        d
                        for d in (
                            str(meta.get("source_tag") or "").strip(),
                            str(meta.get("channel_folder") or "").strip(),
                            str(meta.get("source_name") or "").strip(),
                        )
                        if d
                    )
                    directories += extra_dirs
                extra_hint = str(meta.get("extra_hint") or "") if meta is not None else ""
                match = video_type(
                    video.stem,
                    directories,
                    archived_category=category,
                    extra_hint=extra_hint,
                )
                dest_category = match.category
                if dest_category == category:
                    continue
                if dest_category == INBOX and category != SCRAPABLE:
                    continue
                if original and not match.code and identify_code(clean_filename_stem(original.stem)).code:
                    plans.append(MovePlan(video, video, "待核对", "原始文件名含番号", status="REVIEW", review=True))
                    continue
                if dest_category == INBOX and category == SCRAPABLE:
                    if (
                        "多个番号" in match.reason
                        or "冲突" in match.reason
                        or (meta is not None and str(meta.get("detected_code") or "").strip())
                    ):
                        review_reason = match.reason or "历史分类含番号，待核对"
                        plans.append(MovePlan(video, video, "待核对", review_reason, status="REVIEW", review=True))
                        continue
                if meta is not None and str(meta.get("source_tag") or "").strip():
                    src_name = str(meta.get("source_name") or "").strip()
                    folder = video_folder(
                        target,
                        dest_category,
                        src_name,
                        Path("."),
                        source_tag=str(meta.get("source_tag") or "").strip(),
                        by_author=bool(src_name),
                    )
                elif original:
                    origin = original.relative_to(source)
                    origin_root = source / origin.parts[0] if len(origin.parts) > 1 else source
                    folder = video_folder(target, dest_category, origin_root.name, original.parent.relative_to(origin_root))
                elif dest_category == SCRAPABLE:
                    folder = target / SCRAPABLE
                else:
                    folder = target / dest_category / relative

                stem = video.stem.lower()
                group = [video, *companions[stem]]
                destinations = [folder / item.name for item in group]
                if folder.resolve() != folder or not folder.is_relative_to(target):
                    raise ValueError("归档复核目标目录存在路径冲突")
                conflict = ""
                if stems[stem] > 1 or any(p.is_symlink() or not p.is_file() for p in group):
                    conflict = "同名视频或配套文件归属待核对"
                elif any(dst in reserved or os.path.lexists(dst) for dst in destinations):
                    conflict = "目标已有同名文件，待核对"
                if conflict:
                    plans.append(MovePlan(video, video, "待核对", conflict, status="REVIEW", review=True))
                    continue
                reserved.update(destinations)
                for item, dst in zip(group, destinations):
                    attrs = item.stat(follow_symlinks=False)
                    plans.append(MovePlan(
                        item, dst, dest_category, match.reason if item == video else "随影片调整分类",
                        detected_code=match.code, size=attrs.st_size, mtime_ns=attrs.st_mtime_ns,
                        video_group=str(video),
                    ))
    return plans


def _group_undo_entries(
    entries: List[Tuple[int, Dict[str, str], Path, Path, Path, Path]],
) -> List[List[Tuple[int, Dict[str, str], Path, Path, Path, Path]]]:
    """按目标目录把主视频与其配套文件（.nfo/字幕/封面）聚合为原子回滚组，避免视频与 NFO 分离。"""
    from .classifier import VIDEO_EXTS, index_companions

    by_parent: Dict[Path, List[Tuple[int, Dict[str, str], Path, Path, Path, Path]]] = {}
    for item in entries:
        by_parent.setdefault(item[4].parent, []).append(item)

    groups: List[List[Tuple[int, Dict[str, str], Path, Path, Path, Path]]] = []
    for parent_items in by_parent.values():
        video_items = [it for it in parent_items if it[4].suffix.lower() in VIDEO_EXTS]
        other_items = [it for it in parent_items if it[4].suffix.lower() not in VIDEO_EXTS]
        video_paths = [it[4] for it in video_items]
        comp_map = index_companions(video_paths, [it[4] for it in other_items]) if video_paths else {}
        other_by_path: Dict[Path, List[Tuple[int, Dict[str, str], Path, Path, Path, Path]]] = {}
        for it in other_items:
            other_by_path.setdefault(it[4], []).append(it)

        claimed_paths: Set[Path] = set()
        for vit in video_items:
            group = [vit]
            for cp in comp_map.get(vit[4].stem.lower(), []):
                if cp not in claimed_paths:
                    claimed_paths.add(cp)
                    group.extend(other_by_path.get(cp, []))
            groups.append(sorted(group, key=lambda x: x[0], reverse=True))
        for oit in other_items:
            if oit[4] not in claimed_paths:
                groups.append([oit])

    groups.sort(key=lambda g: max(x[0] for x in g), reverse=True)
    return groups


def _item_matches_undo_dst_identity(path: Path, it: Dict[str, Any]) -> bool:
    """校验已回滚到 dst_orig 的文件身份（优先使用复制/发布后记录的 dst_*，否则退回 src_*，缺失身份一律拒绝）。"""
    if path.is_symlink() or not path.is_file():
        return False
    try:
        attrs = path.stat(follow_symlinks=False)
    except OSError:
        return False
    dst_dev = str(it.get("dst_dev") or "").strip()
    dst_ino = str(it.get("dst_ino") or "").strip()
    if dst_dev and dst_ino:
        return _identity_matches(
            attrs,
            dst_dev=dst_dev,
            dst_ino=dst_ino,
            dst_size=_parse_optional_int(it.get("dst_size")),
            dst_mtime_ns=_parse_optional_int(it.get("dst_mtime_ns")),
        )
    src_dev = str(it.get("src_dev") or "").strip()
    src_ino = str(it.get("src_ino") or "").strip()
    if src_dev and src_ino:
        return _identity_matches(
            attrs,
            dst_dev=src_dev,
            dst_ino=src_ino,
            dst_size=_parse_optional_int(it.get("src_size")),
            dst_mtime_ns=_parse_optional_int(it.get("src_mtime_ns")),
        )
    return False


def _item_matches_undo_src_identity(path: Path, it: Dict[str, Any]) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    src_dev = str(it.get("src_dev") or "").strip()
    src_ino = str(it.get("src_ino") or "").strip()
    if not src_dev or not src_ino:
        return False
    try:
        attrs = path.stat(follow_symlinks=False)
    except OSError:
        return False
    return _identity_matches(
        attrs,
        dst_dev=src_dev,
        dst_ino=src_ino,
        dst_size=_parse_optional_int(it.get("src_size")),
        dst_mtime_ns=_parse_optional_int(it.get("src_mtime_ns")),
    )


def reconcile_interrupted_undos(
    data_dir: Path,
    task_store: Any = None,
    file_index: Any = None,
) -> Dict[str, int]:
    """启动或重试回滚前恢复中断的 undo_journal 组：强制校验每个成员身份，身份不符绝不自动移动。"""
    counts = {"completed": 0, "reverted": 0, "manual_review": 0}
    if task_store is None or not hasattr(task_store, "list_incomplete_undo_groups"):
        return counts
    try:
        incomplete_groups = task_store.list_incomplete_undo_groups()
    except Exception:
        return counts

    for (undo_log_name, group_key), items in incomplete_groups.items():
        undo_log_path = data_dir / undo_log_name
        total_csv_rows = _count_csv_rows(undo_log_path)
        all_at_orig = True
        any_conflict = False
        moved_to_revert: List[Dict[str, Any]] = []
        still_at_src: List[Dict[str, Any]] = []
        for it in items:
            src_cur = Path(it["src_cur"])
            dst_orig = Path(it["dst_orig"])
            s_exists = src_cur.exists()
            d_exists = dst_orig.exists()
            if s_exists and d_exists:
                any_conflict = True
                all_at_orig = False
            elif not s_exists and d_exists:
                moved_to_revert.append(it)
            elif s_exists and not d_exists:
                still_at_src.append(it)
                all_at_orig = False
            else:
                any_conflict = True
                all_at_orig = False

        if all_at_orig and not any_conflict:
            identities_ok = all(_item_matches_undo_dst_identity(Path(it["dst_orig"]), it) for it in items)
            if not identities_ok:
                task_store.finalize_undo_group(
                    undo_log_name, group_key, "manual_review", "中断回滚目标身份不符，已冻结待人工核对"
                )
                mark_undo_batch_status(undo_log_path, "needs_review", task_store=task_store)
                counts["manual_review"] += 1
                continue
            row_keys = [str(it.get("row_key") or "") for it in items if str(it.get("row_key") or "")]
            task_store.finalize_undo_group(
                undo_log_name, group_key, "committed",
                row_keys=row_keys, total_csv_rows=total_csv_rows,
            )
            state = derive_undo_batch_status(undo_log_path, task_store)
            for it in items:
                if file_index is not None:
                    try:
                        file_index.record_move(Path(it["src_cur"]), Path(it["dst_orig"]))
                    except Exception:
                        pass
                if it.get("is_video"):
                    try:
                        _restore_archive_metadata_snapshot(
                            task_store,
                            Path(it["src_cur"]),
                            Path(it["dst_orig"]),
                            str(it.get("prev_meta_json") or ""),
                            code_review=bool(it.get("code_review")),
                        )
                    except Exception:
                        pass
            _persist_undo_batch_state(undo_log_path, state, task_store)
            counts["completed"] += 1
            continue

        # 组内未全部回滚：整组预校验所有成员身份后，才允许把已移成员撤回 src_cur
        pre_ok = not any_conflict
        if pre_ok:
            for it in moved_to_revert:
                src_cur = Path(it["src_cur"])
                dst_orig = Path(it["dst_orig"])
                if not src_cur.parent.is_dir() or not _item_matches_undo_dst_identity(dst_orig, it):
                    pre_ok = False
                    break
        if pre_ok:
            for it in still_at_src:
                if not _item_matches_undo_src_identity(Path(it["src_cur"]), it):
                    pre_ok = False
                    break

        if not pre_ok:
            task_store.finalize_undo_group(
                undo_log_name, group_key, "manual_review",
                "中断回滚检测到文件被替换、冲突或缺失身份，已冻结待人工核对",
            )
            mark_undo_batch_status(undo_log_path, "needs_review", task_store=task_store)
            counts["manual_review"] += 1
            continue

        revert_ok = True
        for it in reversed(moved_to_revert):
            src_cur = Path(it["src_cur"])
            dst_orig = Path(it["dst_orig"])
            try:
                move_exclusive(dst_orig, src_cur)
            except Exception:
                revert_ok = False
                break

        if revert_ok:
            task_store.finalize_undo_group(undo_log_name, group_key, "reverted")
            state = derive_undo_batch_status(undo_log_path, task_store)
            if state.get("status") in {"undoing", "running", "waiting_retry"}:
                state["status"] = "ready"
                state["completed"] = False
            _persist_undo_batch_state(undo_log_path, state, task_store)
            counts["reverted"] += 1
        else:
            task_store.finalize_undo_group(undo_log_name, group_key, "manual_review", "中断回滚撤回失败，请人工核对")
            mark_undo_batch_status(undo_log_path, "needs_review", task_store=task_store)
            counts["manual_review"] += 1

    return counts


def _owning_allowed_root(path: Path, allowed_roots: List[Path]) -> Optional[Path]:
    """查找路径所属的最长允许根目录（用于精确判断该独立挂载点是否在线，不误重建离线根目录）。"""
    matched: List[Path] = []
    for root in allowed_roots:
        try:
            path.relative_to(root)
            matched.append(root)
        except ValueError:
            continue
    if not matched:
        return None
    return max(matched, key=lambda r: len(r.parts))


def _read_undo_state_readonly(csv_path: Path) -> Dict[str, Any]:
    state_path = _undo_state_path(csv_path)
    try:
        if state_path.is_symlink() or not state_path.is_file():
            return {}
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _undo_ident_tuple(
    dev: Any,
    ino: Any,
    size: Any,
    mtime_ns: Any,
) -> Optional[Tuple[str, str, int, int]]:
    d = str(dev if dev is not None else "").strip()
    i = str(ino if ino is not None else "").strip()
    s = _parse_optional_int(size)
    m = _parse_optional_int(mtime_ns)
    if not d or not i or s is None or m is None or s < 0 or m <= 0:
        return None
    return (d, i, s, m)


def find_undo_dependent_batches(
    undo_log_path: Path,
    target_root: Path,
    task_store: Any = None,
    *,
    legacy_target_root: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """核查是否存在尚未回滚的后续批次依赖于当前批次 ``undo_log_path`` 的目标文件。

    若批次 A 的未回滚 ``current_path`` 被批次 B 的未回滚 ``move_journal.src`` 移动走，
    且文件身份一致（或任一方缺失身份时路径键一致且另一方无冲突记录），则返回依赖批次列表，
    防止直接逆序回滚 A 破坏批次依赖链。
    """
    if (
        task_store is None
        or not hasattr(task_store, "list_committed_move_journal_rows")
        or not undo_log_path.exists()
    ):
        return []

    def _cmp_key(raw_path: str) -> str:
        raw = str(raw_path or "").strip()
        if not raw:
            return ""
        remapped = remap_legacy_path(Path(raw), legacy_target_root, target_root)
        norm = str(remapped).replace("\\", "/")
        if len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha():
            drive, rest = norm[:2].lower(), norm[2:]
            rest = rest if rest.startswith("/") else "/" + rest
            norm = drive + posixpath.normpath(rest)
        elif norm.startswith("//"):
            norm = "/" + posixpath.normpath(norm[1:])
        else:
            norm = posixpath.normpath(norm)
        return norm.lower() if os.name == "nt" else norm

    a_name = undo_log_path.name
    try:
        with undo_log_path.open("r", newline="", encoding="utf-8-sig") as f:
            a_rows = list(csv.DictReader(f))
    except (OSError, csv.Error, UnicodeError):
        return []
    if not a_rows:
        return []

    try:
        committed_rows = list(task_store.list_committed_move_journal_rows() or [])
    except Exception:
        return []
    if not committed_rows:
        return []

    undo_batches_map: Dict[str, Dict[str, Any]] = {}
    if hasattr(task_store, "list_undo_batches_map"):
        try:
            undo_batches_map = dict(task_store.list_undo_batches_map() or {})
        except Exception:
            undo_batches_map = {}

    uj_committed_map: Dict[str, Set[str]] = {}
    if hasattr(task_store, "list_committed_undo_row_keys_map"):
        try:
            uj_committed_map = {
                str(k): {str(rk) for rk in (v or set())}
                for k, v in (task_store.list_committed_undo_row_keys_map() or {}).items()
            }
        except Exception:
            uj_committed_map = {}

    # 合并批次 A 的已回滚行索引
    a_state = derive_undo_batch_status(undo_log_path, task_store)
    a_restored_set: Set[str] = {str(x) for x in (a_state.get("restored_rows") or []) if str(x) != ""}

    # 从 committed move_journal 补充批次 A 缺失的目标身份
    a_mj_ident: Dict[Tuple[str, str], Tuple[str, str, int, int]] = {}
    for row in committed_rows:
        b_name = str(
            row.get("undo_log_name")
            or (Path(str(row.get("undo_log") or "")).name if row.get("undo_log") else "")
        )
        if b_name != a_name:
            continue
        dst_k = _cmp_key(str(row.get("dst") or ""))
        src_k = _cmp_key(str(row.get("src") or ""))
        d_sz = row.get("dst_size") if _parse_optional_int(row.get("dst_size")) not in (None, 0) else row.get("src_size")
        d_mt = row.get("dst_mtime_ns") if _parse_optional_int(row.get("dst_mtime_ns")) not in (None, 0) else row.get("src_mtime_ns")
        ident = _undo_ident_tuple(row.get("dst_dev"), row.get("dst_ino"), d_sz, d_mt)
        if dst_k and src_k and ident is not None:
            a_mj_ident[(dst_k, src_k)] = ident

    a_active_by_dst: Dict[str, List[Optional[Tuple[str, str, int, int]]]] = {}
    for idx, row in enumerate(a_rows):
        if str(idx) in a_restored_set:
            continue
        raw_cur = str(row.get("current_path") or "").strip()
        raw_orig = str(row.get("original_path") or "").strip()
        if not raw_cur:
            continue
        dst_k = _cmp_key(raw_cur)
        src_k = _cmp_key(raw_orig)
        ident = _undo_ident_tuple(
            row.get("dst_dev"),
            row.get("dst_ino"),
            row.get("dst_size"),
            row.get("dst_mtime_ns"),
        )
        if ident is None:
            ident = a_mj_ident.get((dst_k, src_k))
        a_active_by_dst.setdefault(dst_k, []).append(ident)

    if not a_active_by_dst:
        return []

    # 按需缓存每个候选后续批次 B 的状态与已回滚 (dst, src) 边集合
    b_info_cache: Dict[str, Tuple[bool, str, Set[Tuple[str, str]]]] = {}

    def _get_b_info(b_name: str) -> Tuple[bool, str, Set[Tuple[str, str]]]:
        cached = b_info_cache.get(b_name)
        if cached is not None:
            return cached
        db_batch = undo_batches_map.get(b_name)
        if db_batch is None and hasattr(task_store, "get_undo_batch"):
            try:
                db_batch = task_store.get_undo_batch(b_name)
            except Exception:
                db_batch = None
        db_batch = db_batch or {}

        b_csv_path = undo_log_path.parent / b_name
        b_state = _read_undo_state_readonly(b_csv_path) if b_csv_path.parent.is_dir() else {}

        restored_set: Set[str] = set()
        for src_list in (
            db_batch.get("restored_rows") or [],
            b_state.get("restored_rows") or [],
        ):
            if isinstance(src_list, (list, set, tuple)):
                restored_set.update(str(x) for x in src_list if str(x) != "")
        if b_name in uj_committed_map:
            restored_set.update(uj_committed_map[b_name])
        elif hasattr(task_store, "get_committed_undo_row_keys"):
            try:
                restored_set.update(str(x) for x in (task_store.get_committed_undo_row_keys(b_name) or []) if str(x) != "")
            except Exception:
                pass

        reverted_edges: Set[Tuple[str, str]] = set()
        b_rows: List[Dict[str, str]] = []
        try:
            if b_csv_path.is_file() and not b_csv_path.is_symlink():
                with b_csv_path.open("r", newline="", encoding="utf-8-sig") as bf:
                    b_rows = list(csv.DictReader(bf))
        except (OSError, csv.Error, UnicodeError):
            b_rows = []

        for idx, br in enumerate(b_rows):
            if str(idx) in restored_set:
                reverted_edges.add((
                    _cmp_key(str(br.get("current_path") or "")),
                    _cmp_key(str(br.get("original_path") or "")),
                ))

        fully_reverted = bool(db_batch.get("completed")) or (
            bool(b_rows) and all(str(idx) in restored_set for idx in range(len(b_rows)))
        )
        if not db_batch and not b_rows and bool(b_state.get("completed")):
            fully_reverted = True
        b_origin = str(db_batch.get("origin") or b_state.get("origin") or "").strip()
        info = (fully_reverted, b_origin, reverted_edges)
        b_info_cache[b_name] = info
        return info

    # 预先收集每个 b_src_key 在活跃批次中的所有身份记录，用于缺失身份时的冲突判定
    active_b_rows: List[Tuple[str, str, str, str, Optional[Tuple[str, str, int, int]]]] = []
    b_src_ident_counts: Dict[str, Set[Optional[Tuple[str, str, int, int]]]] = {}
    for row in committed_rows:
        b_name = str(
            row.get("undo_log_name")
            or (Path(str(row.get("undo_log") or "")).name if row.get("undo_log") else "")
        )
        if not b_name or b_name == a_name:
            continue
        fully_reverted, _b_origin, reverted_edges = _get_b_info(b_name)
        if fully_reverted:
            continue
        raw_src = str(row.get("src") or "").strip()
        raw_dst = str(row.get("dst") or "").strip()
        b_src_k = _cmp_key(raw_src)
        b_dst_k = _cmp_key(raw_dst)
        if not b_src_k or b_src_k not in a_active_by_dst:
            continue
        if (b_dst_k, b_src_k) in reverted_edges:
            continue
        b_src_ident = _undo_ident_tuple(
            row.get("src_dev"),
            row.get("src_ino"),
            row.get("src_size"),
            row.get("src_mtime_ns"),
        )
        active_b_rows.append((b_name, b_src_k, raw_src, b_dst_k, b_src_ident))
        b_src_ident_counts.setdefault(b_src_k, set()).add(b_src_ident)

    deps_by_batch: Dict[str, Dict[str, Any]] = {}
    for b_name, b_src_k, raw_src, _b_dst_k, b_src_ident in active_b_rows:
        a_idents = a_active_by_dst.get(b_src_k, [])
        if not a_idents:
            continue
        matched = False
        if b_src_ident is not None:
            if any(aid == b_src_ident for aid in a_idents if aid is not None):
                matched = True
            elif all(aid is None for aid in a_idents) and len(a_idents) == 1:
                # A 侧缺身份且路径唯一无冲突时提示依赖，避免静默漏拦
                known_b_idents = {x for x in b_src_ident_counts.get(b_src_k, set()) if x is not None}
                if len(known_b_idents) <= 1:
                    matched = True
        else:
            # B 侧缺身份时，仅在路径唯一且 A 侧无冲突身份记录时提示依赖
            distinct_a_idents = {aid for aid in a_idents if aid is not None}
            if len(a_idents) == 1 and len(distinct_a_idents) <= 1:
                known_b_idents = {x for x in b_src_ident_counts.get(b_src_k, set()) if x is not None}
                if not known_b_idents:
                    matched = True

        if not matched:
            continue
        _, b_origin, _ = _get_b_info(b_name)
        entry = deps_by_batch.get(b_name)
        if entry is None:
            entry = {
                "batch_name": b_name,
                "origin": b_origin,
                "keys": set(),
                "sample_paths": [],
            }
            deps_by_batch[b_name] = entry
        if b_src_k not in entry["keys"]:
            entry["keys"].add(b_src_k)
            if len(entry["sample_paths"]) < 3:
                entry["sample_paths"].append(raw_src)

    out: List[Dict[str, Any]] = []
    for b_name in sorted(deps_by_batch.keys()):
        entry = deps_by_batch[b_name]
        out.append({
            "batch_name": b_name,
            "origin": entry["origin"],
            "count": len(entry["keys"]),
            "sample_paths": entry["sample_paths"],
        })
    return out


def run_undo(
    undo_log_path: Path,
    source_root: Path,
    target_root: Path,
    *,
    file_index: Any = None,
    legacy_source_root: Optional[Path] = None,
    legacy_target_root: Optional[Path] = None,
    allowed_source_roots: Optional[List[Path]] = None,
    task_store: Any = None,
    allow_unverified_legacy: bool = False,
) -> Tuple[int, int, List[str]]:
    from .classifier import VIDEO_CATEGORIES, VIDEO_EXTS

    if not undo_log_path.exists() and not (
        task_store is not None and hasattr(task_store, "list_committed_journal_rows_for_undo_log")
        and task_store.list_committed_journal_rows_for_undo_log(str(undo_log_path))
    ):
        return 0, 1, [f"找不到撤销日志: {undo_log_path}"]

    state = derive_undo_batch_status(undo_log_path, task_store)
    if state.get("status") == "running":
        return 0, 1, ["该整理批次仍在执行中，请等待批次结束后再回滚"]
    if task_store is not None and hasattr(task_store, "list_incomplete_undo_groups"):
        reconcile_interrupted_undos(undo_log_path.parent, task_store, file_index)
        state = derive_undo_batch_status(undo_log_path, task_store)
    if state.get("completed") or state.get("status") == "completed":
        return 0, 1, ["该回滚批次已执行完成，禁止重复回滚"]

    # 回滚前再次核验该批次不存在未提交的正向事务（防止 CSV 仅写入一半时误回滚）
    if task_store is not None and hasattr(task_store, "journal_incomplete_counts_for_undo_log"):
        incomplete_mj = task_store.journal_incomplete_counts_for_undo_log(str(undo_log_path)) or {}
        if incomplete_mj:
            mark_undo_batch_status(undo_log_path, "needs_review", task_store=task_store)
            return 0, 1, ["该批次存在未提交或未完整写入回滚日志的事务，请先恢复或人工核对"]

    # 核对回滚 CSV 与 SQLite 已提交事务集合是否一致，缺失/截断且身份完整时先原子补写
    csv_check = verify_and_repair_undo_csv(undo_log_path, task_store)
    if not csv_check["ok"]:
        mark_undo_batch_status(undo_log_path, "needs_review", task_store=task_store)
        return 0, 1, [csv_check["error"]]
    if csv_check.get("repaired"):
        state = derive_undo_batch_status(undo_log_path, task_store)

    source_root = source_root.resolve()
    target_root = target_root.resolve()

    # 逆序回滚依赖守卫：在移动任何文件或改动批次状态之前阻断已被后续批次移动的回滚请求
    dependents = find_undo_dependent_batches(
        undo_log_path,
        target_root,
        task_store,
        legacy_target_root=legacy_target_root,
    )
    if dependents:
        names = "、".join(str(d["batch_name"]) for d in dependents[:5])
        total_cnt = sum(int(d["count"]) for d in dependents)
        msg = (
            f"无法直接整批回滚 {undo_log_path.name}：其中 {total_cnt} 个文件已被后续批次移动"
            f"（请先撤回：{names}），再重试回滚本批"
        )
        return 0, total_cnt or 1, [msg]

    restored = 0
    failed = 0
    errors: List[str] = []

    with undo_log_path.open("r", newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    allowed_roots: List[Path] = []
    for candidate in (allowed_source_roots or []):
        try:
            resolved = Path(candidate).resolve()
        except OSError:
            continue
        if resolved not in allowed_roots:
            allowed_roots.append(resolved)
    if not allowed_roots or (
        source_root.name != "_no_sources" and source_root not in allowed_roots
    ):
        allowed_roots.append(source_root)

    code_review = undo_log_path.name.startswith("undo_log_codes_")
    if not target_root.is_dir():
        state["status"] = "waiting_retry"
        state["completed"] = False
        state["failed"] = 1
        state["undone_at"] = time.time()
        try:
            _save_undo_state(undo_log_path, state)
        except OSError:
            pass
        return 0, 1, ["媒体库根目录暂不可用，请检查挂载后重试"]

    restored_rows: Set[str] = {str(x) for x in state.get("restored_rows") or []}
    missing_rows: Set[str] = set()
    needs_review_rows: Set[str] = set()

    pending_entries: List[Tuple[int, Dict[str, str], Path, Path, Path, Path]] = []
    for idx, row in enumerate(rows):
        row_key = str(idx)
        if row_key in restored_rows:
            continue
        raw_cur = Path(row["current_path"])
        raw_orig = Path(row["original_path"])
        if ".." in raw_cur.parts or ".." in raw_orig.parts:
            failed += 1
            needs_review_rows.add(row_key)
            errors.append(f"{raw_cur} -> {raw_orig}: 路径包含非法越界组件")
            continue
        cur = remap_legacy_path(raw_cur, legacy_target_root, target_root)
        orig = remap_legacy_path(
            raw_orig,
            legacy_target_root if code_review else legacy_source_root,
            target_root if code_review else source_root,
        )
        pending_entries.append((idx, row, raw_cur, raw_orig, cur, orig))

    groups = _group_undo_entries(pending_entries)
    try:
        for group in groups:
            # 第一阶段：整组预校验（任一文件缺失、根目录离线、越界、冲突或身份不符，整组都不移动）
            group_missing: List[str] = []
            group_errors: List[Tuple[str, str]] = []
            group_plans: List[Tuple[str, Path, Path, Tuple[str, str, int, int]]] = []
            prev_meta_snapshots: Dict[str, str] = {}
            extra_moves: List[Tuple[Path, Path, Tuple[str, str, int, int]]] = []
            extra_seen: Set[Path] = set()
            group_cur_paths: Set[Path] = {item[4] for item in group}

            for idx, row, raw_cur, raw_orig, cur, orig in group:
                row_key = str(idx)
                if not cur.exists():
                    group_missing.append(row_key)
                    continue
                if not code_review:
                    orig_resolved_check = orig.resolve()
                    owning = _owning_allowed_root(orig_resolved_check, allowed_roots)
                    if owning is None:
                        group_errors.append((row_key, f"{cur} -> {orig}: 原始路径超出允许的回滚目录"))
                        continue
                    # 优先使用本批次不可覆盖的卷身份快照，防止后续批次覆盖旧批次根身份
                    if not owning.is_dir():
                        group_missing.append(row_key)
                        continue
                    if task_store is not None:
                        rec_root = None
                        if hasattr(task_store, "get_batch_root_identity"):
                            rec_root = task_store.get_batch_root_identity(undo_log_path.name, str(owning))
                        if rec_root is None and hasattr(task_store, "get_root_identity"):
                            rec_root = task_store.get_root_identity(str(owning))
                        if rec_root:
                            o_st = owning.stat(follow_symlinks=False)
                            if str(o_st.st_dev) != str(rec_root.get("dev")) or str(o_st.st_ino) != str(rec_root.get("ino")):
                                group_missing.append(row_key)
                                continue
                            sentinel = str(rec_root.get("sentinel") or "").strip()
                            if sentinel and not (owning / sentinel).exists():
                                group_missing.append(row_key)
                                continue
                try:
                    orig_resolved = orig.resolve()
                    cur_resolved = cur.resolve()
                    if code_review:
                        for item in (orig, cur):
                            parts = item.resolve().relative_to(target_root).parts
                            if len(parts) < 2 or parts[0] not in VIDEO_CATEGORIES or item.resolve() != item:
                                raise ValueError("路径超出归档复核范围")
                    else:
                        if target_root not in cur_resolved.parents:
                            raise ValueError("目标路径超出媒体库挂载目录")
                        if not any(root in orig_resolved.parents for root in allowed_roots):
                            raise ValueError("原始路径超出允许的回滚目录")

                    if os.path.lexists(orig):
                        raise ValueError("原始位置已存在同名文件，已拒绝覆盖")

                    dst_dev = str(row.get("dst_dev") or "").strip()
                    dst_ino = str(row.get("dst_ino") or "").strip()
                    dst_size = _parse_optional_int(row.get("dst_size"))
                    dst_mtime_ns = _parse_optional_int(row.get("dst_mtime_ns"))
                    has_identity = bool(dst_dev or dst_ino or dst_size is not None or dst_mtime_ns is not None)
                    if not has_identity and task_store is not None and hasattr(task_store, "lookup_journal_identity"):
                        journal_id = task_store.lookup_journal_identity(
                            str(undo_log_path),
                            str(cur),
                            str(orig),
                            raw_dst=str(raw_cur),
                            raw_src=str(raw_orig),
                        )
                        if journal_id:
                            j_mtime = _parse_optional_int(journal_id.get("src_mtime_ns"))
                            if j_mtime is not None and j_mtime > 0:
                                dst_dev = str(journal_id.get("dst_dev") or "")
                                dst_ino = str(journal_id.get("dst_ino") or "")
                                dst_size = _parse_optional_int(journal_id.get("src_size"))
                                dst_mtime_ns = j_mtime
                                has_identity = bool(dst_dev or dst_ino or dst_size is not None)

                    matched_mutations: List[Dict[str, Any]] = []
                    cur_attrs = cur.stat(follow_symlinks=False)
                    if not has_identity:
                        if not allow_unverified_legacy:
                            raise ValueError("历史回滚记录缺少完整文件身份信息（含修改时间）且未在移动日志中匹配到记录，已转入人工核对，禁止自动移出")
                    else:
                        if not _identity_matches(
                            cur_attrs,
                            dst_dev=dst_dev,
                            dst_ino=dst_ino,
                            dst_size=dst_size,
                            dst_mtime_ns=dst_mtime_ns,
                        ):
                            trusted = False
                            if task_store is not None and hasattr(task_store, "resolve_trusted_identity"):
                                trusted, matched_mutations = task_store.resolve_trusted_identity(
                                    str(cur),
                                    cur_dev=str(cur_attrs.st_dev),
                                    cur_ino=str(cur_attrs.st_ino),
                                    cur_size=int(cur_attrs.st_size),
                                    cur_mtime_ns=int(cur_attrs.st_mtime_ns),
                                    expected_dev=dst_dev,
                                    expected_ino=dst_ino,
                                    expected_size=dst_size,
                                    expected_mtime_ns=dst_mtime_ns,
                                )
                            if not trusted:
                                raise ValueError("当前文件身份与回滚记录不符（可能为后续新文件或被外部修改），已拒绝移出")

                    verified_cur_id = (
                        str(cur_attrs.st_dev),
                        str(cur_attrs.st_ino),
                        int(cur_attrs.st_size),
                        int(cur_attrs.st_mtime_ns),
                    )

                    # 保留标签清洗生成的原始 .nfo.bak，随视频与 NFO 一起恢复，绝不删除
                    for mut in matched_mutations:
                        bp_str = str(mut.get("backup_path") or "").strip()
                        if not bp_str:
                            continue
                        bp = Path(bp_str)
                        if bp in group_cur_paths or bp in extra_seen or not bp.exists() or bp.is_symlink():
                            continue
                        b_attrs = bp.stat(follow_symlinks=False)
                        if not _identity_matches(
                            b_attrs,
                            dst_dev=str(mut.get("backup_dev") or ""),
                            dst_ino=str(mut.get("backup_ino") or ""),
                            dst_size=_parse_optional_int(mut.get("backup_size")),
                            dst_mtime_ns=_parse_optional_int(mut.get("backup_mtime_ns")),
                        ):
                            raise ValueError(f"原始备份 {bp.name} 身份变化，已保留现场待人工核对")
                        orig_bp = orig.with_name(bp.name)
                        if os.path.lexists(orig_bp):
                            raise ValueError(f"原始备份恢复位置已存在同名文件: {orig_bp.name}")
                        extra_seen.add(bp)
                        extra_moves.append((
                            bp,
                            orig_bp,
                            (str(b_attrs.st_dev), str(b_attrs.st_ino), int(b_attrs.st_size), int(b_attrs.st_mtime_ns)),
                        ))

                    # 原本无 NFO 的视频经一次或多次洗标后生成的 .nfo（及其后续洗标 .nfo.bak）一并追踪移回
                    if cur.suffix.lower() in VIDEO_EXTS and task_store is not None and hasattr(task_store, "lookup_created_file_mutation"):
                        auto_nfo = cur.with_suffix(".nfo")
                        if auto_nfo not in group_cur_paths and auto_nfo not in extra_seen and auto_nfo.is_file() and not auto_nfo.is_symlink():
                            a_attrs = auto_nfo.stat(follow_symlinks=False)
                            created_res = task_store.lookup_created_file_mutation(
                                str(auto_nfo),
                                cur_dev=str(a_attrs.st_dev),
                                cur_ino=str(a_attrs.st_ino),
                                cur_size=int(a_attrs.st_size),
                                cur_mtime_ns=int(a_attrs.st_mtime_ns),
                            )
                            is_created = bool(created_res[0]) if isinstance(created_res, tuple) else bool(created_res)
                            created_chain = created_res[1] if isinstance(created_res, tuple) else []
                            if is_created:
                                orig_auto_nfo = orig.with_suffix(".nfo")
                                if os.path.lexists(orig_auto_nfo):
                                    raise ValueError(f"自动生成的 NFO 恢复位置已存在同名文件: {orig_auto_nfo.name}")
                                extra_seen.add(auto_nfo)
                                extra_moves.append((
                                    auto_nfo,
                                    orig_auto_nfo,
                                    (str(a_attrs.st_dev), str(a_attrs.st_ino), int(a_attrs.st_size), int(a_attrs.st_mtime_ns)),
                                ))
                                for cmut in created_chain:
                                    cbp_str = str(cmut.get("backup_path") or "").strip()
                                    if not cbp_str:
                                        continue
                                    cbp = Path(cbp_str)
                                    if cbp in group_cur_paths or cbp in extra_seen or not cbp.exists() or cbp.is_symlink():
                                        continue
                                    cb_attrs = cbp.stat(follow_symlinks=False)
                                    if not _identity_matches(
                                        cb_attrs,
                                        dst_dev=str(cmut.get("backup_dev") or ""),
                                        dst_ino=str(cmut.get("backup_ino") or ""),
                                        dst_size=_parse_optional_int(cmut.get("backup_size")),
                                        dst_mtime_ns=_parse_optional_int(cmut.get("backup_mtime_ns")),
                                    ):
                                        raise ValueError(f"自动生成 NFO 的备份 {cbp.name} 身份变化，已保留现场待人工核对")
                                    orig_cbp = orig.with_name(cbp.name)
                                    if os.path.lexists(orig_cbp):
                                        raise ValueError(f"自动生成 NFO 备份恢复位置已存在同名文件: {orig_cbp.name}")
                                    extra_seen.add(cbp)
                                    extra_moves.append((
                                        cbp,
                                        orig_cbp,
                                        (str(cb_attrs.st_dev), str(cb_attrs.st_ino), int(cb_attrs.st_size), int(cb_attrs.st_mtime_ns)),
                                    ))

                    group_plans.append((row_key, cur, orig, verified_cur_id))
                    if (
                        code_review
                        and cur.suffix.lower() in VIDEO_EXTS
                        and task_store is not None
                        and hasattr(task_store, "lookup_journal_identity")
                    ):
                        try:
                            j_row = task_store.lookup_journal_identity(
                                str(undo_log_path),
                                str(cur),
                                str(orig),
                                raw_dst=str(raw_cur),
                                raw_src=str(raw_orig),
                            )
                            if j_row and j_row.get("meta_json"):
                                prev_meta_snapshots[row_key] = _extract_prev_meta_snapshot(str(j_row["meta_json"]))
                        except Exception:
                            pass
                except Exception as exc:
                    group_errors.append((row_key, f"{cur} -> {orig}: {exc}"))

            if group_errors:
                for rk, msg in group_errors:
                    needs_review_rows.add(rk)
                    failed += 1
                    errors.append(msg)
                continue

            if group_missing:
                missing_rows.update(group_missing)
                for rk, _, _, _ in group_plans:
                    missing_rows.add(rk)
                continue

            # 第二阶段：持久化回滚组事务（直接复用预检锁定的身份）-> 逐项带身份约束移动 -> 失败核验后撤回 -> 原子提交
            all_group_moves: List[Tuple[Optional[str], Path, Path, Tuple[str, str, int, int]]] = [
                (rk, cur, orig, src_id) for rk, cur, orig, src_id in group_plans
            ] + [(None, cur, orig, src_id) for cur, orig, src_id in extra_moves]
            group_key = f"g-{group_plans[0][0]}" if group_plans else f"g-{uuid4().hex[:8]}"
            has_undo_journal = task_store is not None and hasattr(task_store, "record_undo_group_plan")
            if has_undo_journal:
                task_store.record_undo_group_plan(
                    undo_log_path.name,
                    group_key,
                    [
                        {
                            "row_key": rk or "",
                            "src_cur": str(cur),
                            "dst_orig": str(orig),
                            "src_dev": src_id[0],
                            "src_ino": src_id[1],
                            "src_size": src_id[2],
                            "src_mtime_ns": src_id[3],
                            "is_video": cur.suffix.lower() in VIDEO_EXTS,
                            "code_review": code_review,
                            "prev_meta_json": prev_meta_snapshots.get(rk or "", ""),
                        }
                        for rk, cur, orig, src_id in all_group_moves
                    ],
                )

            moved_in_group: List[Tuple[int, Path, Path, Dict[str, Any]]] = []
            group_exec_error = ""
            for item_seq, (rk, cur, orig, src_id) in enumerate(all_group_moves):
                undo_published: Dict[str, Any] = {}
                undo_hook = None
                if has_undo_journal:
                    def _make_undo_hook(target_item_seq: int, pub_holder: Dict[str, Any]):
                        def _uh(**kw: Any) -> None:
                            if kw.get("stage") == "published":
                                pub_holder.update({
                                    "dst_dev": str(kw.get("dst_dev") or ""),
                                    "dst_ino": str(kw.get("dst_ino") or ""),
                                    "dst_size": kw.get("dst_size"),
                                    "dst_mtime_ns": kw.get("dst_mtime_ns"),
                                })
                                task_store.update_undo_item_stage(
                                    undo_log_path.name,
                                    group_key,
                                    target_item_seq,
                                    "moved",
                                    dst_dev=pub_holder["dst_dev"],
                                    dst_ino=pub_holder["dst_ino"],
                                    dst_size=pub_holder["dst_size"],
                                    dst_mtime_ns=pub_holder["dst_mtime_ns"],
                                )
                        return _uh
                    undo_hook = _make_undo_hook(item_seq, undo_published)
                try:
                    # 移动前再次确认来源根卷身份未变且目标仍无同名文件，并以预检锁定的身份约束源文件
                    if not code_review:
                        owning = _owning_allowed_root(orig.resolve(), allowed_roots)
                        if owning is None or not owning.is_dir():
                            raise ValueError("原始根目录在回滚过程中离线或变更")
                        if task_store is not None:
                            rec_root = (
                                task_store.get_batch_root_identity(undo_log_path.name, str(owning))
                                if hasattr(task_store, "get_batch_root_identity")
                                else None
                            ) or (task_store.get_root_identity(str(owning)) if hasattr(task_store, "get_root_identity") else None)
                            if rec_root:
                                o_st = owning.stat(follow_symlinks=False)
                                if str(o_st.st_dev) != str(rec_root.get("dev")) or str(o_st.st_ino) != str(rec_root.get("ino")):
                                    raise ValueError("原始根目录卷身份在回滚过程中发生变化")
                    if os.path.lexists(orig):
                        raise ValueError("原始位置在预检后出现同名文件，已拒绝覆盖")
                    move_exclusive(
                        cur,
                        orig,
                        expected_dev=src_id[0],
                        expected_ino=src_id[1],
                        expected_size=src_id[2],
                        expected_mtime_ns=src_id[3],
                        journal_hook=undo_hook,
                    )
                    if undo_published.get("dst_dev") and undo_published.get("dst_ino"):
                        d_dev = undo_published["dst_dev"]
                        d_ino = undo_published["dst_ino"]
                        d_size = undo_published["dst_size"]
                        d_mtime = undo_published["dst_mtime_ns"]
                    else:
                        d_dev = d_ino = ""
                        d_size = None
                        d_mtime = None
                        try:
                            d_dev, d_ino, d_size, d_mtime = _stat_identity(orig)
                        except OSError:
                            pass
                    moved_in_group.append((
                        item_seq, orig, cur,
                        {"dst_dev": d_dev, "dst_ino": d_ino, "dst_size": d_size, "dst_mtime_ns": d_mtime},
                    ))
                    if has_undo_journal:
                        task_store.update_undo_item_stage(
                            undo_log_path.name, group_key, item_seq, "moved",
                            dst_dev=d_dev, dst_ino=d_ino, dst_size=d_size, dst_mtime_ns=d_mtime,
                        )
                except Exception as exc:
                    group_exec_error = f"{cur} -> {orig}: {exc}"
                    if has_undo_journal:
                        task_store.update_undo_item_stage(undo_log_path.name, group_key, item_seq, "failed", str(exc))
                    break

            if group_exec_error:
                revert_errors: List[str] = []
                for m_seq, m_orig, m_cur, m_id in reversed(moved_in_group):
                    if not _item_matches_undo_dst_identity(m_orig, m_id):
                        revert_errors.append(f"撤回前目标身份不符，已保留现场 {m_orig}")
                        if has_undo_journal:
                            task_store.update_undo_item_stage(
                                undo_log_path.name, group_key, m_seq, "manual_review", "撤回前身份不符"
                            )
                        continue
                    try:
                        move_exclusive(
                            m_orig,
                            m_cur,
                            expected_dev=str(m_id.get("dst_dev") or ""),
                            expected_ino=str(m_id.get("dst_ino") or ""),
                            expected_size=_parse_optional_int(m_id.get("dst_size")),
                            expected_mtime_ns=_parse_optional_int(m_id.get("dst_mtime_ns")),
                        )
                        if has_undo_journal:
                            task_store.update_undo_item_stage(undo_log_path.name, group_key, m_seq, "reverted")
                    except Exception as rev_exc:
                        revert_errors.append(f"补偿回退失败 {m_orig} -> {m_cur}: {rev_exc}")
                        if has_undo_journal:
                            task_store.update_undo_item_stage(
                                undo_log_path.name, group_key, m_seq, "manual_review", str(rev_exc)
                            )
                if has_undo_journal:
                    task_store.finalize_undo_group(
                        undo_log_path.name,
                        group_key,
                        "manual_review" if revert_errors else "reverted",
                        group_exec_error,
                    )
                for rk, _, _, _ in group_plans:
                    needs_review_rows.add(rk)
                    failed += 1
                msg = group_exec_error
                if moved_in_group and not revert_errors:
                    msg += "（已自动撤回同组已移动文件，保留现场一致）"
                elif revert_errors:
                    msg += "；" + "；".join(revert_errors)
                errors.append(msg)
                continue

            # 整组全部移动成功后，在同一 SQLite 事务内原子提交回滚事务与权威批次状态
            if has_undo_journal:
                committed_rks = [rk for rk, _, _, _ in all_group_moves if rk is not None]
                task_store.finalize_undo_group(
                    undo_log_path.name,
                    group_key,
                    "committed",
                    row_keys=committed_rks,
                    total_csv_rows=len(rows),
                )
            for rk, cur, orig, _ in all_group_moves:
                if rk is not None:
                    restored_rows.add(rk)
                    restored += 1
                if file_index is not None:
                    try:
                        file_index.record_move(cur, orig)
                    except Exception:
                        pass
                if rk is not None and task_store is not None and cur.suffix.lower() in VIDEO_EXTS:
                    try:
                        _restore_archive_metadata_snapshot(
                            task_store,
                            cur,
                            orig,
                            prev_meta_snapshots.get(rk, ""),
                            code_review=code_review,
                        )
                    except Exception:
                        pass
    finally:
        state["restored_rows"] = sorted(restored_rows, key=int)
        state["missing_rows"] = sorted(missing_rows, key=int)
        state["needs_review_rows"] = sorted(needs_review_rows, key=int)
        state["restored"] = int(state.get("restored") or 0) + restored
        state["failed"] = failed
        all_restored = len(rows) > 0 and len(restored_rows) >= len(rows)
        if failed > 0:
            state["status"] = "needs_review"
            state["completed"] = False
        elif missing_rows:
            state["status"] = "waiting_retry"
            state["completed"] = False
        elif all_restored:
            state["status"] = "completed"
            state["completed"] = True
        else:
            state["status"] = "waiting_retry"
            state["completed"] = False
        state["undone_at"] = time.time()
        _persist_undo_batch_state(undo_log_path, state, task_store)

    return restored, failed, errors
