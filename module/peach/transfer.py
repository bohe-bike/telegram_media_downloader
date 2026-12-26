#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach 媒体库传输、查重索引、日志、探针、归档复核与回滚引擎（纯标准库）。"""

from __future__ import annotations

import csv
import errno
import hashlib
import os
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


class TargetNames:
    def __init__(self):
        self.reserved: Set[Path] = set()
        self.existing_dirs: Dict[Path, bool] = {}
        self.next_suffix: Dict[Path, int] = {}

    def reserve(self, dst: Path) -> Path:
        parent = dst.parent
        if parent not in self.existing_dirs:
            self.existing_dirs[parent] = parent.exists()
        check_disk = self.existing_dirs[parent]
        candidate = dst
        counter = self.next_suffix.get(dst, 1)
        while candidate in self.reserved or (check_disk and candidate.exists()):
            candidate = dst.with_name(f"{dst.stem}_{counter}{dst.suffix}")
            counter += 1
        if counter > 1:
            self.next_suffix[dst] = counter
        self.reserved.add(candidate)
        return candidate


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
            journal_hook(stage="published", move_mode="fast", dst_dev=str(dst_stat.st_dev), dst_ino=str(dst_stat.st_ino))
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
            if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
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
                journal_hook(stage="published", move_mode="copy", dst_dev=str(dst_stat.st_dev), dst_ino=str(dst_stat.st_ino))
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
    if undo_append:
        if undo_log_path.exists():
            open_mode = "a"
            if undo_log_path.stat().st_size > 0:
                write_header = False
                open_encoding = "utf-8"

    with undo_log_path.open(open_mode, newline="", encoding=open_encoding) as f:
        writer = csv.writer(f)
        if write_header:
            writer.writerow(["current_path", "original_path"])
        f.flush()
        failed_video = None
        for seq, p in enumerate(planned_list, start=1):
            is_companion = bool(p.video_group) and p.video_group != str(p.src)
            if progress and progress.is_cancelled() and not is_companion:
                break
            if is_companion and p.video_group == failed_video:
                failed += 1
                errors.append(f"{p.src}：主视频移动失败，保留配套文件")
                if progress:
                    progress.failed_files = failed
                    progress.files += 1
                continue
            if progress:
                progress.current_index = seq
                progress.current_name = p.src.name
                progress.current_bytes = 0
                progress.current_total = p.size
                progress.touch()

            hook = None
            if task_store is not None and task_id:
                try:
                    st = p.src.stat(follow_symlinks=False)
                    task_store.journal_intent(
                        task_id, seq,
                        src=str(p.src), dst=str(p.dst),
                        src_dev=str(st.st_dev), src_ino=str(st.st_ino),
                        src_size=st.st_size, src_mtime_ns=st.st_mtime_ns,
                        undo_log=str(undo_log_path),
                    )
                    hook = lambda **kw: task_store.journal_update(task_id, seq, **kw)
                except OSError:
                    hook = None

            try:
                move_exclusive(p.src, p.dst, expected=p, progress=progress, journal_hook=hook)
            except (OSError, ValueError) as exc:
                if p.video_group and not is_companion:
                    failed_video = p.video_group
                failed += 1
                errors.append(f"{p.src} -> {p.dst}: {exc}")
                if task_store is not None and task_id and hook is not None:
                    task_store.journal_update(task_id, seq, stage="failed", error=str(exc))
                if progress:
                    progress.failed_files = failed
                    progress.files += 1
                    progress.touch()
                continue

            writer.writerow([str(p.dst), str(p.src)])
            f.flush()
            if task_store is not None and task_id and hook is not None:
                task_store.journal_update(task_id, seq, stage="committed")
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

    removed_dirs = 0
    if cleanup_empty_subdirs and touched_parents:
        removed_dirs = _cleanup_empty_subdirs(touched_parents, protected_roots or [])

    return moved, failed, errors, removed_dirs


def append_undo_row_dedup(undo_log_path: Path, dst_str: str, src_str: str) -> None:
    """幂等补写回滚 CSV，避免重复恢复同一项产生多条记录。"""
    existing: Set[Tuple[str, str]] = set()
    exists = undo_log_path.exists() and undo_log_path.stat().st_size > 0
    if exists:
        with undo_log_path.open("r", newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                existing.add((row.get("current_path", ""), row.get("original_path", "")))
    if (dst_str, src_str) in existing:
        return
    undo_log_path.parent.mkdir(parents=True, exist_ok=True)
    open_mode = "a" if exists else "w"
    open_encoding = "utf-8" if exists else "utf-8-sig"
    with undo_log_path.open(open_mode, newline="", encoding=open_encoding) as f:
        writer = csv.writer(f)
        if not exists:
            writer.writerow(["current_path", "original_path"])
        writer.writerow([dst_str, src_str])


_append_undo_row_dedup = append_undo_row_dedup


def reconcile_interrupted_moves(task_store: Any, file_index: Any = None) -> Dict[str, int]:
    """启动或手动核对未提交的逐项移动日志（幂等）。"""
    counts = {"committed": 0, "cleaned_temp": 0, "both_exist_matched": 0, "manual_review": 0}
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
                if (
                    row["dst_dev"]
                    and str(dst_st.st_dev) == row["dst_dev"]
                    and str(dst_st.st_ino) == row["dst_ino"]
                    and dst_st.st_size == row["src_size"]
                ):
                    if row["undo_log"]:
                        append_undo_row_dedup(Path(row["undo_log"]), str(dst), str(src))
                    if file_index is not None:
                        file_index.record_move(src, dst)
                    task_store.journal_update(task_id, seq, stage="committed", error="")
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
) -> List[MovePlan]:
    """结合原来源和当前文件名复核三大类，同时处理待整理目录。"""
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
    progress.stage = "读取归档记录"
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
                relative = parent.relative_to(root)
                original = originals.get(video)
                directories = relative.parts
                if original:
                    directories += original.parent.relative_to(source).parts
                match = video_type(video.stem, directories, archived_category=category)
                dest_category = match.category
                if dest_category == category:
                    continue
                if dest_category == INBOX and category != SCRAPABLE:
                    continue
                if video.is_symlink() or not video.is_file() or video.resolve() != video:
                    continue
                if original and not match.code and identify_code(clean_filename_stem(original.stem)).code:
                    plans.append(MovePlan(video, video, "待核对", "原始文件名含番号", status="REVIEW", review=True))
                    continue
                if original:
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


def run_undo(
    undo_log_path: Path,
    source_root: Path,
    target_root: Path,
    *,
    file_index: Any = None,
    legacy_source_root: Optional[Path] = None,
    legacy_target_root: Optional[Path] = None,
    allowed_source_roots: Optional[List[Path]] = None,
) -> Tuple[int, int, List[str]]:
    from .classifier import VIDEO_CATEGORIES

    if not undo_log_path.exists():
        return 0, 1, [f"找不到撤销日志: {undo_log_path}"]

    restored = 0
    failed = 0
    errors: List[str] = []

    with undo_log_path.open("r", newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))

    source_root = source_root.resolve()
    target_root = target_root.resolve()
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
    for row in reversed(rows):
        raw_cur = Path(row["current_path"])
        raw_orig = Path(row["original_path"])
        if ".." in raw_cur.parts or ".." in raw_orig.parts:
            failed += 1
            errors.append(f"{raw_cur} -> {raw_orig}: 路径包含非法越界组件")
            continue
        cur = remap_legacy_path(raw_cur, legacy_target_root, target_root)
        if code_review:
            orig = remap_legacy_path(raw_orig, legacy_target_root, target_root)
        else:
            orig = remap_legacy_path(raw_orig, legacy_source_root, source_root)
        if not cur.exists():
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
            move_exclusive(cur, orig)
            if file_index is not None:
                try:
                    file_index.record_move(cur, orig)
                except Exception:
                    pass
            restored += 1
        except Exception as exc:
            failed += 1
            errors.append(f"{cur} -> {orig}: {exc}")

    return restored, failed, errors
