#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach 媒体库后台核心服务（纯标准库，无 HTTP 框架依赖）。"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
from uuid import uuid4

from .classifier import (
    IMAGE_EXTS,
    INBOX,
    VIDEO_CATEGORIES,
    VIDEO_EXTS,
    build_plans,
    summarize_plans,
    write_csv_report,
)
from .cleanup import Cleanup, GRACE, RETENTION, duplicate_analysis
from .config import PeachConfig, resolve_mounts
from .file_index import FileIndex
from .inbox import (
    VALID_ANIME_SUBCATEGORIES,
    VALID_CONFLICT_POLICIES,
    VALID_TARGET_MODES,
    VALID_VIEWS,
    _group_key_for_item,
    _prune_stale_inbox_draft,
    _scan_dir_files,
    anonymous_item_id,
    build_inbox_groups_payload,
    build_inbox_move_plans,
    extract_inbox_thumbnail,
    rescan_inbox_dirs,
    resolve_group_item_ids,
    resolve_inbox_item_file,
    resolve_selected_item_ids,
    scan_inbox as run_inbox_scan,
    suggest_target_rel_path,
)
from .library import (
    LIBRARY_CATEGORIES,
    LIBRARY_VALID_REVIEW_STATUSES,
    LIBRARY_VALID_VIEWS,
    _extract_rel_under_root,
    build_library_groups_payload,
    build_library_move_plans,
    extract_library_thumbnail,
    filter_library_items,
    group_key_for_library_item,
    prune_stale_library_draft,
    rescan_library_dirs,
    resolve_library_group_item_ids,
    resolve_library_item_file,
    scan_library as run_library_scan,
)
from .maintenance import inspect_library, peach_base_url, read_cache_report
from .tag_cleaner import (
    load_rules,
    process_library_tags,
    rules_fingerprint,
    save_rules as write_rules_file,
    write_atomic,
)
from .task_store import TaskStore, preview_slot
from .transfer import (
    MovePlan,
    ScanCancelled,
    ScanProgress,
    execute_plans,
    find_undo_dependent_batches,
    probe_move_capability,
    read_undo_batch_status,
    reconcile_interrupted_moves,
    reconcile_interrupted_undos,
    recover_stale_undo_batches,
    review_archived_codes,
    run_undo,
)

LOGGER = logging.getLogger(__name__)

IGNORE_SOURCE_DIRS = {
    "peach-tidy", "peachvault", "logs", "config",
    "asmr", "mp3", "game", "images",
    "$recycle.bin", "system volume information", "@eadir",
}

DEFAULT_RULES_PATH = Path(__file__).resolve().parent / "default_tag_rules.json"


class PreviewChanged(ValueError):
    """预览结果与当前磁盘状态或规则不一致时抛出。"""


def _plan_digest(plans: List[MovePlan]) -> str:
    digest = hashlib.sha256()
    for plan in plans:
        digest.update(f"{plan.src}\0{plan.dst}\0{plan.status}\0{plan.size}\0{plan.mtime_ns}\0".encode("utf-8"))
    return digest.hexdigest()


class ScanTask:
    """后台扫描/执行任务状态封装。"""

    def __init__(
        self,
        service: "PeachService",
        task_id: str,
        kind: str,
        mode: str,
        execute: bool,
        scope_key: str,
        action: Callable[..., Dict[str, Any]],
    ):
        self.service = service
        self.id = task_id
        self.kind = kind
        self.mode = mode
        self.execute = execute
        self.scope_key = scope_key
        self.action = action
        self.cancel_event = threading.Event()
        self.progress = ScanProgress(cancel_event=self.cancel_event)
        self.started = time.monotonic()
        self.started_at = time.time()
        self.status = "running"
        self.outcome: Dict[str, Any] | None = None

    def request_cancel(self) -> None:
        self.cancel_event.set()
        if self.execute:
            self.progress.stage = "等待当前文件完成后停止"
        else:
            self.progress.stage = "正在取消扫描"

    def snapshot(self) -> Dict[str, Any]:
        if self.outcome is not None:
            return self.outcome
        elapsed = max(0.001, time.monotonic() - self.started)
        snap = self.progress.snapshot()
        snap["speed_mbps"] = round((self.progress.bytes_read / 1048576) / elapsed, 1) if self.progress.bytes_read else 0.0
        return {
            "id": self.id,
            "kind": self.kind,
            "mode": self.mode,
            "execute": self.execute,
            "status": self.status,
            "progress": snap,
            "elapsed": int(elapsed),
        }

    def _persist_progress_loop(self, done_event: threading.Event) -> None:
        while not done_event.wait(2.0):
            try:
                self.service.task_store.update_progress(
                    self.id,
                    stage=self.progress.stage,
                    directories=self.progress.directories,
                    files=self.progress.files,
                    bytes_read=self.progress.bytes_read,
                    cache_hits=self.progress.cache_hits,
                )
            except Exception:
                pass

    def run(self, body: Dict[str, Any]) -> None:
        done_event = threading.Event()
        hb = threading.Thread(target=self._persist_progress_loop, args=(done_event,), daemon=True)
        hb.start()
        final_status = "failed"
        outcome: Dict[str, Any] = {"id": self.id, "status": "failed", "error": "任务执行失败"}
        try:
            result = self.action(body, self.progress, task_id=self.id)
            final_status = "cancelled" if (self.execute and result.get("stopped_early")) else "completed"
            outcome = {"id": self.id, "status": final_status, "result": result}
            self.service.task_store.finish_task(
                self.id,
                status=final_status,
                stage=self.progress.stage,
                directories=self.progress.directories,
                files=self.progress.files,
                bytes_read=self.progress.bytes_read,
                cache_hits=self.progress.cache_hits,
                result=result,
            )
        except ScanCancelled:
            final_status = "cancelled"
            outcome = {"id": self.id, "status": "cancelled", "cancelled": True, "error": "任务已取消"}
            self.service.task_store.finish_task(
                self.id,
                status="cancelled",
                stage="已取消",
                directories=self.progress.directories,
                files=self.progress.files,
                bytes_read=self.progress.bytes_read,
                cache_hits=self.progress.cache_hits,
                error="任务已取消",
            )
            self.service.record_log(f"[任务取消] {self.kind} 已取消并释放任务锁")
        except Exception as exc:
            final_status = "failed"
            msg = str(exc) or "任务执行失败"
            outcome = {"id": self.id, "status": "failed", "error": msg}
            self.service.task_store.finish_task(
                self.id,
                status="failed",
                stage=self.progress.stage,
                directories=self.progress.directories,
                files=self.progress.files,
                bytes_read=self.progress.bytes_read,
                cache_hits=self.progress.cache_hits,
                error=msg,
            )
        finally:
            done_event.set()
            hb.join(timeout=2.0)
            self.service.task_lock.release()
            with self.service._scans_lock:
                self.status = final_status
                self.outcome = outcome


class PeachService:
    """Peach Tidy 核心业务逻辑服务容器，可在任意进程/Web 框架中直接调用。"""

    def __init__(self, config: Optional[PeachConfig] = None):
        self.task_lock = threading.Lock()
        self.TASK_LOCK = self.task_lock
        self._scans_lock = threading.Lock()
        self._scans: Dict[str, ScanTask] = {}
        self._scheduler_stop = threading.Event()
        self._scheduler_thread: Optional[threading.Thread] = None
        self._nfo_metadata_provider: Optional[Callable[[Path], Optional[Dict[str, Any]]]] = None
        self._extra_source_roots_provider: Optional[Callable[[], List[str]]] = None
        self._notify_callback: Optional[Callable[[str], Any]] = None
        self._initialized = False
        self.sync_status: Dict[str, Any] = {
            "checked_at": None,
            "pending": 0,
            "skipped": 0,
            "ready": 0,
            "error": False,
        }
        self.scheduler_log: List[str] = []
        self.default_rules_path = DEFAULT_RULES_PATH
        self.configure(config or PeachConfig())

    @staticmethod
    def _structural_key(config: PeachConfig) -> Tuple[Any, ...]:
        return (
            str(config.library_root or "").strip(),
            str(config.data_dir or "log/peach").strip(),
            str(config.external_sources_dir or "").strip(),
            tuple(str(p).strip() for p in (config.external_sources or []) if str(p).strip()),
            tuple(str(p).strip() for p in (config.rollback_roots or []) if str(p).strip()),
            str(config.peach_config_path or "").strip(),
            str(config.peach_db_path or "").strip(),
            tuple(sorted((str(k).strip(), str(v).strip()) for k, v in (config.mounts or {}).items())),
            str(config.legacy_sources_dir or "").strip(),
            str(config.legacy_target_dir or "").strip(),
        )

    def _has_running_task(self) -> bool:
        return self.active_scan() is not None or self.task_lock.locked()

    def configure(self, config: PeachConfig) -> None:
        """应用或热更新 PeachConfig；任务运行中禁止变更路径、挂载或数据库配置。"""
        if self._initialized and self._structural_key(config) != self._structural_key(self.config):
            if self._has_running_task():
                raise RuntimeError("当前有 Peach 任务正在运行，禁止修改路径、挂载或数据库配置，请等待完成或先取消")
        rebuild_storage = (not self._initialized) or (
            self._structural_key(config) != self._structural_key(self.config)
        )
        self.config = config
        if not rebuild_storage:
            return
        self.data_dir = Path(config.data_dir or "log/peach")
        self.rules_path = self.data_dir / "tag_rules.json"
        self.latest_preview_path = self.data_dir / "latest_organize.json"
        self.workbench_steps_path = self.data_dir / "workbench_steps.json"
        self.library_root = Path(config.library_root) if config.library_root and config.library_root.strip() else None
        self.sources_dir = (
            Path(config.external_sources_dir)
            if config.external_sources_dir and config.external_sources_dir.strip()
            else None
        )
        self.legacy_sources_dir = (
            Path(config.legacy_sources_dir)
            if config.legacy_sources_dir and config.legacy_sources_dir.strip()
            else None
        )
        self.legacy_target_dir = (
            Path(config.legacy_target_dir)
            if config.legacy_target_dir and config.legacy_target_dir.strip()
            else None
        )
        self.mounts = resolve_mounts(config)
        self.file_index = FileIndex(self.data_dir / "file_index.sqlite3", list(self.mounts.values()))
        self.task_store = TaskStore(self.data_dir / "tasks.sqlite3")
        peach_db = Path(config.peach_db_path) if config.peach_db_path and config.peach_db_path.strip() else (
            self.data_dir / "_unconfigured_ledger.db"
        )
        peach_cfg = Path(config.peach_config_path) if config.peach_config_path and config.peach_config_path.strip() else (
            self.data_dir / "_unconfigured_config.toml"
        )
        self.cleanup = Cleanup(
            self.mounts,
            peach_db,
            peach_cfg,
            self.data_dir / "cleanup.sqlite3",
            file_index=self.file_index,
            extra_roots_provider=self.allowed_rollback_roots,
        )
        self._scan_actions: Dict[str, Callable[..., Dict[str, Any]]] = {
            "maintenance": self.check_maintenance,
            "organize": self.organize,
            "clean-tags": self.clean_tags,
            "cleanup": self.clean_media,
            "inbox": self.scan_inbox,
            "inbox-execute": self.execute_inbox,
            "library": self.scan_library,
            "library-execute": self.execute_library,
        }
        self._initialized = True

    def register_extra_source_roots_provider(
        self,
        provider: Optional[Callable[[], List[str]]],
    ) -> None:
        self._extra_source_roots_provider = provider

    def allowed_rollback_roots(self) -> List[Path]:
        """汇总所有允许回滚的源目录（TG/X/MeTube 下载目录与历史外部源）。"""
        raw_candidates: List[str] = []
        if self.sources_dir is not None:
            raw_candidates.append(str(self.sources_dir))
        raw_candidates.extend(self.config.external_sources or [])
        raw_candidates.extend(self.config.rollback_roots or [])
        if self._extra_source_roots_provider is not None:
            try:
                provided = self._extra_source_roots_provider() or []
                raw_candidates.extend(str(p) for p in provided if p)
            except Exception:
                pass
        roots: List[Path] = []
        seen = set()
        for raw in raw_candidates:
            text = str(raw or "").strip()
            if not text:
                continue
            try:
                resolved = Path(text).resolve()
            except OSError:
                continue
            key = os.path.normcase(str(resolved))
            if key not in seen:
                seen.add(key)
                roots.append(resolved)
        return roots

    def register_nfo_metadata_provider(
        self,
        provider: Optional[Callable[[Path], Optional[Dict[str, Any]]]],
    ) -> None:
        self._nfo_metadata_provider = provider

    def register_notify_callback(self, cb: Optional[Callable[[str], Any]]) -> None:
        self._notify_callback = cb

    def _peach_configured(self) -> bool:
        return (
            bool(self.config.peach_db_path and self.config.peach_config_path)
            and self.cleanup.database.is_file()
            and self.cleanup.config.is_file()
        )

    def _safe_peach_url(self) -> str:
        raw = self.config.peach_url or ""
        if not raw.strip():
            return ""
        try:
            return peach_base_url(raw)
        except ValueError:
            return ""

    def _require_library_root(self) -> Path:
        if self.library_root is None:
            raise ValueError("未配置媒体库根目录 (library_root)")
        return self.library_root

    def _fallback_source_root(self) -> Path:
        if self.sources_dir is not None:
            return self.sources_dir
        ext_dirs = [Path(p) for p in self.config.external_sources if p and Path(p).exists()]
        if len(ext_dirs) == 1:
            return ext_dirs[0]
        if len(ext_dirs) > 1:
            try:
                return Path(os.path.commonpath([str(p.resolve()) for p in ext_dirs]))
            except ValueError:
                return ext_dirs[0]
        return self.data_dir / "_no_sources"

    def ensure_rules_file(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if not self.rules_path.exists() and self.default_rules_path.exists():
            self.rules_path.write_text(
                self.default_rules_path.read_text(encoding="utf-8"),
                encoding="utf-8",
            )

    def ensure_initialized(self) -> None:
        """热更新/运行时安全初始化：仅补齐默认规则文件与点踩基准，不干扰运行中任务。"""
        self.ensure_rules_file()
        if self.config.auto_dislike_seconds > 0 and os.access(self.data_dir, os.W_OK):
            try:
                self.cleanup.enable_sync(time.time())
            except (OSError, sqlite3.Error) as exc:
                self.record_log(f"[点踩同步基准初始化失败] {type(exc).__name__}: {exc}")

    def startup(self) -> Dict[str, Any]:
        """仅在进程启动时调用：初始化默认规则文件、恢复中断任务、核对中断移动日志与回收站状态。"""
        self.ensure_rules_file()
        interrupted = self.task_store.recover_on_startup()
        if interrupted:
            self.record_log(f"[启动恢复] 检测到 {interrupted} 个上次重启中断的任务，已标记为 interrupted")
        reconciled = reconcile_interrupted_moves(self.task_store, self.file_index)
        if any(reconciled.values()):
            self.record_log(f"[中断移动核对] {reconciled}")
        reconciled_undos = reconcile_interrupted_undos(self.data_dir, self.task_store, self.file_index)
        if any(reconciled_undos.values()):
            self.record_log(f"[中断回滚恢复] {reconciled_undos}")
        recovered_batches = recover_stale_undo_batches(self.data_dir, self.task_store)
        if any(recovered_batches.values()):
            self.record_log(f"[中断批次状态恢复] {recovered_batches}")
        try:
            self.cleanup.recover()
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.record_log(f"[回收站恢复跳过] {type(exc).__name__}: {exc}")
        if self.config.auto_dislike_seconds > 0 and os.access(self.data_dir, os.W_OK):
            try:
                self.cleanup.enable_sync(time.time())
            except (OSError, sqlite3.Error) as exc:
                self.record_log(f"[点踩同步基准初始化失败] {type(exc).__name__}: {exc}")
        return {
            "interrupted": interrupted,
            "reconciled": reconciled,
            "reconciled_undos": reconciled_undos,
            "batches": recovered_batches,
        }

    def record_log(self, msg: str) -> None:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] {msg}"
        LOGGER.info(line)
        self.scheduler_log.append(line)
        if len(self.scheduler_log) > 100:
            del self.scheduler_log[:-100]
        if self._notify_callback is not None:
            try:
                self._notify_callback(line)
            except Exception:
                pass

    def start_scheduler(self) -> None:
        if self._scheduler_thread is not None and self._scheduler_thread.is_alive():
            return
        self._scheduler_stop = threading.Event()
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            name="peach-scheduler",
            daemon=True,
        )
        self._scheduler_thread.start()

    def stop_scheduler(self, timeout: float = 5.0) -> None:
        self._scheduler_stop.set()
        thread = self._scheduler_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._scheduler_thread = None

    def _scheduler_loop(self) -> None:
        last_org = 0.0
        last_tag = 0.0
        last_dislike = 0.0
        last_purge = 0.0
        next_check = 0.0
        while not self._scheduler_stop.wait(15):
            now = time.time()
            if now - last_purge >= 3600:
                last_purge = now
                if self.task_lock.acquire(blocking=False):
                    try:
                        self.cleanup.purge(time.time())
                    except Exception as exc:
                        self.record_log(f"[回收站清理失败] {type(exc).__name__}")
                    finally:
                        self.task_lock.release()

            dislike_interval = self.config.auto_dislike_seconds
            if dislike_interval > 0 and self._peach_configured() and now - last_dislike >= dislike_interval:
                last_dislike = now
                try:
                    probe_progress = ScanProgress()
                    items, pending, skipped = self.cleanup.dislikes(probe_progress, time.time(), automatic=True)
                    self.sync_status.update(
                        checked_at=time.time(),
                        error=False,
                        pending=pending,
                        skipped=skipped,
                        ready=len(items),
                    )
                    if items and self.task_lock.acquire(blocking=False):
                        try:
                            exec_progress = ScanProgress()
                            fresh_items, pending, skipped = self.cleanup.dislikes(
                                exec_progress, time.time(), automatic=True
                            )
                            if fresh_items:
                                result = self.cleanup.process(fresh_items, exec_progress, execute=True, automatic=True)
                                self.task_store.mark_stale(
                                    ["cleanup:dislike", "cleanup:duplicate", "organize", "maintenance"]
                                )
                                self.sync_status.update(
                                    checked_at=time.time(),
                                    error=False,
                                    pending=pending,
                                    skipped=skipped + result["failed"],
                                    ready=0,
                                )
                                self.record_log(
                                    f"[Peach 点踩] 已移入回收站 {result['removed']} 个，失败 {result['failed']} 个"
                                )
                        finally:
                            self.task_lock.release()
                except Exception as exc:
                    if not self.sync_status["error"]:
                        self.record_log(f"[Peach 同步失败] {type(exc).__name__}")
                    self.sync_status.update(checked_at=time.time(), error=True)

            org_minutes = self.config.auto_organize_minutes
            if org_minutes > 0 and self.library_root is not None and (now - last_org) >= org_minutes * 60:
                last_org = now
                if self.task_lock.acquire(blocking=False):
                    try:
                        sources = self.list_source_subdirs()
                        if sources:
                            plans = self.plan_files(sources, clean_names=True, skip_exact_dups=True)
                            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                            if any(p.status == "PLANNED" for p in plans):
                                undo_path = self.data_dir / f"undo_log_{ts}.csv"
                                self._record_batch_roots(undo_path.name, [p.src for p in plans if p.status == "PLANNED"])
                                protected = ([self.sources_dir] if self.sources_dir else []) + sources
                                moved, failed, _, removed_dirs = execute_plans(
                                    plans,
                                    undo_path,
                                    cleanup_empty_subdirs=True,
                                    protected_roots=protected,
                                    file_index=self.file_index,
                                    task_store=self.task_store,
                                    task_id=f"auto-organize-{ts}",
                                )
                                if moved > 0 and self.library_root is not None:
                                    self._refresh_library_paths(
                                        self.library_root,
                                        [p for plan in plans if plan.status == "PLANNED" for p in (plan.src, plan.dst)],
                                    )
                                self.task_store.mark_stale(["organize", "cleanup:duplicate", "clean-tags", "maintenance", "library"])
                                self.record_log(
                                    f"[定时整理] 移动 {moved} 个文件，清理空子目录 {removed_dirs} 个，失败 {failed} 个"
                                )
                            else:
                                self.record_log("[定时整理] 未发现需要整理的新文件")
                    except Exception as exc:
                        self.record_log(f"[定时整理异常] {exc}")
                    finally:
                        self.task_lock.release()

            tag_minutes = self.config.auto_clean_tags_minutes
            if tag_minutes > 0 and self.library_root is not None and (now - last_tag) >= tag_minutes * 60:
                last_tag = now
                if self.task_lock.acquire(blocking=False):
                    try:
                        rules = self.get_rules()
                        res = process_library_tags(
                            self.library_root,
                            rules,
                            create_missing_nfo=True,
                            execute=True,
                            backup_nfo=True,
                            file_index=self.file_index,
                            metadata_provider=self._nfo_metadata_provider,
                            task_store=self.task_store,
                        )
                        self.task_store.mark_stale(["clean-tags"])
                        st = res["stats"]
                        self.record_log(
                            f"[定时清洗标签] 扫描 {st['scanned_nfo']}，更新 {st['updated_nfo']}，新建 {st['created_nfo']}"
                        )
                    except Exception as exc:
                        self.record_log(f"[定时清洗异常] {exc}")
                    finally:
                        self.task_lock.release()

            maint_hours = self.config.maintenance_hours
            if maint_hours > 0 and self._peach_configured() and now >= next_check:
                next_check = now + 60
                try:
                    latest = self.task_store.get_preview("maintenance")
                    if latest and now < latest["created_at"] + maint_hours * 3600:
                        next_check = latest["created_at"] + maint_hours * 3600
                    else:
                        task_id, _ = self.start_scan("maintenance", self.check_maintenance, {})
                        if task_id:
                            next_check = now + maint_hours * 3600
                except (OSError, sqlite3.Error) as exc:
                    self.record_log(f"[维护检查启动失败] {type(exc).__name__}")

    def list_source_subdirs(self) -> List[Path]:
        target_resolved = self.library_root.resolve() if self.library_root is not None else None
        app_root = Path(__file__).resolve().parent

        if self.config.external_sources:
            dirs: List[Path] = []
            seen: set[Path] = set()
            for raw in self.config.external_sources:
                p = Path(raw)
                if not raw.strip() or p.is_symlink() or not p.is_dir():
                    continue
                p_res = p.resolve()
                if target_resolved is not None and (p_res == target_resolved or target_resolved in p_res.parents):
                    continue
                if p_res in seen:
                    continue
                seen.add(p_res)
                dirs.append(p)
            return dirs

        if self.sources_dir is None or not self.sources_dir.is_dir():
            return []

        subdirs: List[Path] = []
        has_loose_media = False
        for p in sorted(self.sources_dir.iterdir()):
            if p.is_symlink() or p.name.startswith("."):
                continue
            if not p.is_dir():
                has_loose_media |= p.suffix.lower() in VIDEO_EXTS or p.suffix.lower() in IMAGE_EXTS
                continue
            if p.name.lower() in IGNORE_SOURCE_DIRS:
                continue
            p_res = p.resolve()
            if target_resolved is not None and (p_res == target_resolved or target_resolved in p_res.parents):
                continue
            if p_res == app_root:
                continue
            subdirs.append(p)
        if not subdirs and has_loose_media:
            return [self.sources_dir]
        return subdirs

    def plan_files(
        self,
        sources: List[Path],
        clean_names: bool = True,
        skip_exact_dups: bool = True,
        progress: ScanProgress | None = None,
        *,
        force_recheck: bool = False,
    ) -> List[MovePlan]:
        target_dir = self._require_library_root()
        plans = build_plans(
            sources,
            target_dir,
            clean_names,
            skip_exact_dups,
            root_files_only=(self.sources_dir is not None and sources == [self.sources_dir]),
            progress=progress,
            file_index=self.file_index,
            force_recheck=force_recheck,
        )
        target = target_dir.resolve()
        parents = {plan.dst.parent for plan in plans if plan.status == "PLANNED"}
        for parent in parents:
            if not parent.resolve().is_relative_to(target):
                raise ValueError("目标路径超出媒体库，请检查符号链接")
        return plans

    def make_scope_key(self, kind: str, body: Dict[str, Any]) -> str:
        if kind == "maintenance":
            return "local"
        if kind == "organize":
            if body.get("review_codes"):
                return json.dumps({
                    "review_codes": True,
                    "selected_videos": body.get("selected_videos") if body.get("execute") else None,
                }, ensure_ascii=False)
            names = sorted(body.get("selected_sources") or [p.name for p in self.list_source_subdirs()])
            payload: Dict[str, Any] = {
                "selected_sources": names,
                "clean_names": bool(body.get("clean_names", True)),
                "skip_exact_dups": bool(body.get("skip_exact_dups", True)),
                "cleanup_empty_subdirs": bool(body.get("cleanup_empty_subdirs", True)),
            }
        elif kind == "cleanup":
            keep_ov = body.get("keep_overrides") if isinstance(body.get("keep_overrides"), dict) else {}
            skip_g = sorted(body.get("skip_groups")) if isinstance(body.get("skip_groups"), list) else []
            payload = {"mode": str(body.get("mode", "")), "keep_overrides": keep_ov, "skip_groups": skip_g}
        elif kind == "library-execute":
            payload = {"preview_id": str(body.get("preview_id") or "")}
        else:
            payload = {
                "create_missing_nfo": bool(body.get("create_missing_nfo", True)),
                "backup_nfo": bool(body.get("backup_nfo", True)),
            }
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)

    def organize(
        self,
        body: Dict[str, Any],
        progress: ScanProgress | None = None,
        *,
        task_id: str = "",
    ) -> Dict[str, Any]:
        progress = progress or ScanProgress()
        target_dir = self._require_library_root()
        execute = bool(body.get("execute", False))
        clean_names = bool(body.get("clean_names", True))
        skip_exact_dups = bool(body.get("skip_exact_dups", True))
        cleanup_empty = bool(body.get("cleanup_empty_subdirs", True))
        force_recheck = bool(body.get("force_recheck", False))
        review_codes = bool(body.get("review_codes", False))

        if review_codes:
            if not target_dir.is_dir():
                raise ValueError("媒体库不可用，请检查挂载")
            sources: List[Path] = []
            cleanup_empty = False
            plans = review_archived_codes(
                self.data_dir,
                self._fallback_source_root(),
                target_dir,
                progress,
                self.legacy_sources_dir,
                self.legacy_target_dir,
                task_store=self.task_store,
            )
        else:
            all_sources = self.list_source_subdirs()
            selected_names = body.get("selected_sources", [p.name for p in all_sources])
            if not isinstance(selected_names, list) or not selected_names or not all(isinstance(n, str) for n in selected_names):
                raise ValueError("请至少选择一个来源目录")
            allowed = set(selected_names)
            sources = [p for p in all_sources if p.name in allowed]
            if len(sources) != len(allowed):
                raise ValueError("来源目录已变化，请刷新后重试")
            plans = self.plan_files(sources, clean_names, skip_exact_dups, progress, force_recheck=force_recheck)

        progress.stage = "生成整理计划"
        digest = _plan_digest(plans)
        if review_codes:
            digest = "codes-" + digest
            if execute and not body.get("preview_id"):
                raise PreviewChanged("请先预览已归档影片的分类复核结果")
        if execute and body.get("preview_id", digest) != digest:
            raise PreviewChanged("文件或目标路径已变化，请重新预览")
        if review_codes and execute:
            chosen = body.get("selected_videos")
            if not isinstance(chosen, list) or not chosen or not all(isinstance(v, str) and v for v in chosen):
                raise ValueError("请勾选要调整分类的影片")
            selected = set(chosen)
            if not selected.issubset({p.video_group for p in plans if p.status == "PLANNED"}):
                raise PreviewChanged("勾选的影片已变化，请重新预览")
            plans = [p for p in plans if p.video_group in selected]

        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        report_path = self.data_dir / f"preview_plan_{ts}.csv"
        write_csv_report(report_path, plans)

        all_items = [
            {
                "status": p.status,
                "category": p.category,
                "code": p.detected_code,
                "reason": p.reason,
                "video_group": p.video_group,
                "src": str(p.src),
                "dst": str(p.dst),
            }
            for p in sorted(plans, key=lambda p: not p.review)
        ]
        options = {
            "review_codes": review_codes,
            "selected_sources": [p.name for p in sources],
            "clean_names": clean_names,
            "skip_exact_dups": skip_exact_dups,
            "cleanup_empty_subdirs": cleanup_empty,
        }
        video_counts = Counter(
            p.category for p in plans if p.status == "PLANNED" and p.src.suffix.lower() in VIDEO_EXTS
        )
        now = time.time()
        resp: Dict[str, Any] = {
            "mode": "EXECUTE" if execute else "DRY_RUN",
            "preview_id": digest,
            "video_counts": {category: video_counts[category] for category in VIDEO_CATEGORIES},
            "created_at": now,
            "options": options,
            "total": len(plans),
            "review_count": sum(p.review for p in plans),
            "checked_videos": progress.files if review_codes else None,
            "candidate_videos": sum(p.video_group == str(p.src) for p in plans) if review_codes else None,
            "planned": sum(p.status == "PLANNED" for p in plans),
            "summary": summarize_plans(plans),
            "csv_report": str(report_path),
            "cache_hits": progress.cache_hits,
            "bytes_read": progress.bytes_read,
            "sample_items": all_items[:100],
        }

        if execute:
            self.latest_preview_path.unlink(missing_ok=True)
            undo_path = self.data_dir / (f"undo_log_codes_{ts}.csv" if review_codes else f"undo_log_{ts}.csv")
            if not review_codes:
                self._record_batch_roots(undo_path.name, [p.src for p in plans if p.status == "PLANNED"])
            progress.stage = "移动文件"
            progress.files = 0
            protected = ([self.sources_dir] if self.sources_dir else []) + sources
            moved, failed, errors, removed_dirs = execute_plans(
                plans,
                undo_path,
                cleanup_empty_subdirs=cleanup_empty,
                protected_roots=protected,
                progress=progress,
                file_index=self.file_index,
                task_store=self.task_store,
                task_id=task_id,
            )
            stopped_early = progress.is_cancelled()
            resp.update({
                "moved": moved,
                "failed": failed,
                "removed_empty_dirs": removed_dirs,
                "undo_log": str(undo_path),
                "errors": errors[:50],
                "fast_moves": progress.fast_moves,
                "copy_moves": progress.copy_moves,
                "fallback_errors": dict(progress.fallback_errors),
                "archived_bytes": progress.archived_bytes,
                "copied_bytes": progress.copied_bytes,
            })
            if stopped_early:
                resp["stopped_early"] = True
                resp["unprocessed"] = max(0, resp["planned"] - moved - failed)
            if moved > 0:
                self._refresh_library_paths(
                    target_dir,
                    [p for plan in plans if plan.status == "PLANNED" for p in (plan.src, plan.dst)],
                )
            self.task_store.mark_stale(["organize", "cleanup:duplicate", "clean-tags", "maintenance", "library"])
            self.record_log(
                f"[手动整理] 移动 {moved} 个，清理空子目录 {removed_dirs} 个，失败 {failed} 个"
                + ("（已按请求提前停止）" if stopped_early else "")
            )
        else:
            if not review_codes:
                if self.sources_dir is not None:
                    self.file_index.mark_root_verified(self.sources_dir)
                else:
                    for src in sources:
                        self.file_index.mark_root_verified(src)
            self.task_store.save_preview(
                slot="organize",
                task_id=task_id,
                preview_id=digest,
                scope_key=self.make_scope_key("organize", body),
                options=options,
                index_versions=self.file_index.get_root_versions(),
                rules_version="",
                summary=resp,
                items=all_items,
            )
            try:
                self.data_dir.mkdir(parents=True, exist_ok=True)
                write_atomic(self.latest_preview_path, json.dumps(resp, ensure_ascii=False).encode("utf-8"))
            except OSError:
                pass
        return resp

    def clean_tags(
        self,
        body: Dict[str, Any],
        progress: ScanProgress | None = None,
        *,
        task_id: str = "",
    ) -> Dict[str, Any]:
        progress = progress or ScanProgress()
        target_dir = self._require_library_root()
        execute = bool(body.get("execute", False))
        create_missing_nfo = bool(body.get("create_missing_nfo", True))
        backup_nfo = bool(body.get("backup_nfo", True))
        force_recheck = bool(body.get("force_recheck", False))
        rules = self.get_rules()
        try:
            res = process_library_tags(
                target_dir,
                rules,
                create_missing_nfo=create_missing_nfo,
                execute=execute,
                backup_nfo=backup_nfo,
                progress=progress,
                file_index=self.file_index,
                force_recheck=force_recheck,
                collect_all=not execute,
                expected_preview_id=body.get("preview_id") if execute else None,
                metadata_provider=self._nfo_metadata_provider,
                task_store=self.task_store,
            )
        except ValueError as exc:
            if "重新预览" in str(exc):
                raise PreviewChanged(str(exc)) from exc
            raise

        all_changes = res.pop("_all_changes", res.get("changes", []))
        res["created_at"] = time.time()
        res["cache_hits"] = progress.cache_hits
        res["options"] = {"create_missing_nfo": create_missing_nfo, "backup_nfo": backup_nfo}

        if execute:
            self.task_store.mark_stale(["clean-tags"])
            st = res["stats"]
            self.record_log(
                f"[手动洗标] 更新 {st['updated_nfo']} 个 NFO，新建 {st['created_nfo']} 个 NFO"
                + ("（已按请求提前停止）" if res.get("stopped_early") else "")
            )
        else:
            self.file_index.mark_root_verified(target_dir)
            self.task_store.save_preview(
                slot="clean-tags",
                task_id=task_id,
                preview_id=res.get("preview_id", ""),
                scope_key=self.make_scope_key("clean-tags", body),
                options=res["options"],
                index_versions=self.file_index.get_root_versions([target_dir]),
                rules_version=res.get("rules_version", rules_fingerprint(rules)),
                summary=res,
                items=all_changes,
            )
        return res

    def clean_media(
        self,
        body: Dict[str, Any],
        progress: ScanProgress | None = None,
        *,
        task_id: str = "",
    ) -> Dict[str, Any]:
        progress = progress or ScanProgress()
        mode = body.get("mode")
        force_recheck = bool(body.get("force_recheck", False))
        keep_overrides = body.get("keep_overrides") if isinstance(body.get("keep_overrides"), dict) else {}
        raw_skip = body.get("skip_groups") if isinstance(body.get("skip_groups"), list) else []
        skip_groups = {str(g) for g in raw_skip if isinstance(g, str)}
        pending = skipped = 0
        groups_summary: List[Dict[str, Any]] = []
        space: Dict[str, Any] | None = None

        if mode == "duplicate":
            target_dir = self._require_library_root()
            folders = [target_dir.resolve(), *(p.resolve() for p in self.list_source_subdirs())]
            loose_root = (
                self.sources_dir.resolve()
                if self.sources_dir is not None
                else (self.data_dir.resolve() / "_no_loose_root")
            )
            items, groups_summary, space = duplicate_analysis(
                folders,
                progress,
                loose_root,
                target_root=target_dir,
                file_index=self.file_index,
                force_recheck=force_recheck,
                keep_overrides=keep_overrides,
                skip_groups=skip_groups,
            )
        elif mode == "dislike":
            if not self._peach_configured():
                raise ValueError("未配置 Peach 数据库或配置文件路径")
            items, pending, skipped = self.cleanup.dislikes(progress, time.time())
        else:
            raise ValueError("请选择清理类型")

        execute = bool(body.get("execute", False))
        result = self.cleanup.process(items, progress, execute=execute, preview_id=body.get("preview_id"))
        result.update(
            mode=mode,
            pending=pending,
            skipped=skipped,
            created_at=time.time(),
            cache_hits=progress.cache_hits,
            bytes_read=progress.bytes_read,
            options={"mode": mode, "keep_overrides": keep_overrides, "skip_groups": sorted(skip_groups)},
        )
        if mode == "duplicate":
            result["groups"] = groups_summary[:100]
            result["total_groups"] = len(groups_summary)
            result["space"] = space

        if execute:
            self.latest_preview_path.unlink(missing_ok=True)
            if self.library_root is not None and result.get("removed", 0) > 0:
                removed_paths = [Path(i.path) for i in items if getattr(i, "path", None) is not None]
                self._refresh_inbox_paths(self.library_root, removed_paths)
                self._refresh_library_paths(self.library_root, removed_paths)
            self.task_store.mark_stale(["cleanup:duplicate", "cleanup:dislike", "organize", "clean-tags", "maintenance", "inbox", "library"])
            self.record_log(
                f"[媒体清理] 已移入回收站 {result['removed']} 个，失败 {result['failed']} 个"
                + ("（已按请求提前停止）" if result.get("stopped_early") else "")
            )
        else:
            full_items = (
                groups_summary
                if mode == "duplicate"
                else [{"path": str(i.path), "keep": str(i.keeper) if i.keeper else None, "size": i.size} for i in items]
            )
            self.task_store.save_preview(
                slot=preview_slot("cleanup", mode),
                task_id=task_id,
                preview_id=result.get("preview_id", ""),
                scope_key=self.make_scope_key("cleanup", body),
                options=result["options"],
                index_versions=self.file_index.get_root_versions(),
                rules_version="",
                summary=result,
                items=full_items,
            )
        return result

    def check_maintenance(
        self,
        body: Optional[Dict[str, Any]] = None,
        progress: ScanProgress | None = None,
        *,
        task_id: str = "",
    ) -> Dict[str, Any]:
        progress = progress or ScanProgress()
        if not self._peach_configured():
            raise ValueError("未配置 Peach 数据库或配置文件路径")
        result = inspect_library(self.cleanup.database, self.cleanup.config, self.cleanup.mounts, progress)
        progress.check_cancelled()
        self.task_store.save_preview(
            slot="maintenance",
            task_id=task_id,
            preview_id=task_id,
            scope_key="local",
            options={},
            index_versions={},
            rules_version="",
            summary=result,
            items=[],
        )
        return result

    def start_scan(
        self,
        kind: str,
        action: Optional[Callable[..., Dict[str, Any]]],
        body: Dict[str, Any],
    ) -> Tuple[Optional[str], bool]:
        """返回 (task_id, reused_existing)。相同活动任务直接复用原 task_id。"""
        resolved_action = action or self._scan_actions.get(kind)
        if resolved_action is None:
            raise ValueError(f"未知任务类型: {kind}")
        mode = str(body.get("mode", "")) if kind == "cleanup" else ""
        execute = bool(body.get("execute", False))
        scope_key = self.make_scope_key(kind, body)

        with self._scans_lock:
            for existing in reversed(self._scans.values()):
                if existing.outcome is None:
                    if (
                        existing.kind == kind
                        and existing.mode == mode
                        and existing.execute == execute
                        and existing.scope_key == scope_key
                    ):
                        return existing.id, True
                    break

        if not self.task_lock.acquire(blocking=False):
            return None, False

        task_id = uuid4().hex
        task = ScanTask(self, task_id, kind, mode, execute, scope_key, resolved_action)
        try:
            self.task_store.create_task(
                task_id,
                kind=kind,
                mode=mode,
                execute=execute,
                scope_key=scope_key,
                options=body,
            )
            with self._scans_lock:
                self._scans[task_id] = task
                while len(self._scans) > 12:
                    oldest = next(iter(self._scans))
                    if self._scans[oldest].outcome is None:
                        break
                    del self._scans[oldest]
            threading.Thread(target=task.run, args=(body,), daemon=False).start()
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            self.task_lock.release()
            with self._scans_lock:
                registered = self._scans.pop(task_id, None)
            if registered:
                self.task_store.finish_task(task_id, status="failed", error="无法启动后台任务")
            raise OSError("无法启动后台任务") from exc
        return task_id, False

    def active_scan(self) -> ScanTask | None:
        with self._scans_lock:
            for task in reversed(self._scans.values()):
                if task.outcome is None:
                    return task
        return None

    def cancel_task(self, task_id: str) -> bool:
        with self._scans_lock:
            task = self._scans.get(task_id)
            if task and task.outcome is None:
                task.request_cancel()
                return True
        return False

    def get_task_snapshot(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._scans_lock:
            task = self._scans.get(task_id)
            snapshot = task.snapshot() if task else None
        if snapshot is not None:
            return snapshot
        persisted = self.task_store.get_task(task_id)
        if persisted is None:
            return None
        if persisted["status"] == "completed":
            return {"id": task_id, "status": "completed", "result": persisted.get("result")}
        return {
            "id": task_id,
            "status": persisted["status"],
            "cancelled": persisted["status"] == "cancelled",
            "error": persisted.get("error") or "任务已结束",
        }

    def list_tasks(self) -> Dict[str, Any]:
        current = self.active_scan()
        return {
            "active": current.snapshot() if current else None,
            "recent": self.task_store.list_recent_tasks(20),
            "previews": self.task_store.list_previews(),
            "index": self.file_index.stats(),
        }

    def get_preview_items(
        self,
        slot: str,
        offset: int = 0,
        limit: int = 100,
        category: str = "",
    ) -> Dict[str, Any]:
        return self.task_store.get_preview_items(
            slot,
            offset=offset,
            limit=limit,
            category=category if slot == "organize" else "",
        )

    def get_preview_video_groups(self, slot: str, category: str = "") -> Dict[str, Any]:
        return self.task_store.get_preview_video_groups(slot, category=category)

    def get_latest_organize(self) -> Dict[str, Any]:
        with self._scans_lock:
            active = next(
                (key for key, task in reversed(self._scans.items()) if task.kind == "organize" and task.outcome is None),
                None,
            )
        if active:
            return {"task_id": active}
        saved = self.task_store.get_preview("organize")
        if saved:
            res = dict(saved["summary"])
            res["stale"] = saved["stale"]
            return {"result": res}
        try:
            result = json.loads(self.latest_preview_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            result = None
        except (OSError, ValueError) as exc:
            raise RuntimeError("无法读取上次整理预览，请重新预览") from exc
        return {"result": result}

    def _load_workbench_steps(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.workbench_steps_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (FileNotFoundError, OSError, ValueError):
            return {}

    def _save_workbench_steps(self, steps: Dict[str, Any]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        write_atomic(
            self.workbench_steps_path,
            json.dumps(steps, ensure_ascii=False, indent=2).encode("utf-8"),
        )

    def mark_workbench_step(self, step: str) -> Dict[str, Any]:
        step_name = str(step or "")
        if step_name not in ("peach_scrape", "peach_refresh"):
            raise ValueError("未知外部步骤")
        steps = self._load_workbench_steps()
        steps[f"{step_name}_at"] = time.time()
        self._save_workbench_steps(steps)
        return {"ok": True, "external_steps": steps}

    def build_workbench_payload(self) -> Dict[str, Any]:
        current = self.active_scan()
        active_snap = current.snapshot() if current else None
        previews = self.task_store.list_previews()
        recent_tasks = self.task_store.list_recent_tasks(10)
        trash_items = self.cleanup.trash()
        undo_logs = sorted(
            [p.name for p in self.data_dir.glob("undo_log_*.csv")],
            reverse=True,
        ) if self.data_dir.exists() else []
        ext_steps = self._load_workbench_steps()

        org_preview = previews.get("organize")
        dup_preview = previews.get("cleanup:duplicate")
        tag_preview = previews.get("clean-tags")
        maint_preview = previews.get("maintenance")

        latest_org_exec = next((t for t in recent_tasks if t["kind"] == "organize" and t["execute"]), None)
        latest_org_time = (latest_org_exec or {}).get("finished_at") or 0
        org_preview_time = (org_preview or {}).get("created_at") or 0

        if active_snap:
            next_step = {
                "id": "running",
                "title": "后台任务正在运行",
                "detail": f"{active_snap.get('progress', {}).get('stage', '处理中')}",
                "target_page": {
                    "organize": "organize",
                    "cleanup": "cleanup",
                    "clean-tags": "tags",
                    "maintenance": "maintenance",
                }.get(active_snap.get("kind"), "organize"),
                "action_label": "查看任务进度",
                "external_step": None,
            }
        elif not org_preview and not latest_org_exec:
            next_step = {
                "id": "organize_preview",
                "title": "1. 先预览文件整理",
                "detail": "勾选需要整理的来源目录，核对分类和去向后再执行归档。",
                "target_page": "organize",
                "action_label": "前往文件整理",
                "external_step": None,
            }
        elif (
            org_preview
            and not org_preview.get("stale")
            and org_preview["result"].get("mode") == "DRY_RUN"
            and (org_preview["result"].get("planned") or 0) > 0
        ):
            next_step = {
                "id": "organize_execute",
                "title": "确认并执行文件整理",
                "detail": f"最近预览待移动 {org_preview['result'].get('planned', 0)} 个文件，核对无误后可执行归档。",
                "target_page": "organize",
                "action_label": "查看整理计划",
                "external_step": None,
            }
        elif not dup_preview or dup_preview.get("stale"):
            next_step = {
                "id": "cleanup_duplicate",
                "title": "2. 核对全库重复文件",
                "detail": "对比目标库与来源目录，按完整 SHA-256 分组确认保留项并将多余副本移入回收站。",
                "target_page": "cleanup",
                "action_label": "前往媒体清理",
                "external_step": None,
            }
        elif (dup_preview["result"].get("planned") or 0) > 0:
            next_step = {
                "id": "cleanup_execute",
                "title": "确认清理重复副本",
                "detail": f"发现 {dup_preview['result'].get('planned', 0)} 个重复副本待移入 7 天回收站。",
                "target_page": "cleanup",
                "action_label": "核对重复分组",
                "external_step": None,
            }
        elif (ext_steps.get("peach_scrape_at") or 0) < max(latest_org_time, org_preview_time):
            next_step = {
                "id": "peach_scrape",
                "title": "3. 前往 Peach 扫描与刮削（等待确认）",
                "detail": "在 Peach 扫描新库并等待需要刮削的视频生成 NFO；如果本批次无需刮削，可直接标记已完成。",
                "target_page": "maintenance",
                "action_label": "打开馆藏维护",
                "external_step": "peach_scrape",
            }
        elif not tag_preview or tag_preview.get("stale") or (
            tag_preview["result"].get("stats", {}).get("updated_nfo", 0)
            + tag_preview["result"].get("stats", {}).get("created_nfo", 0)
        ) > 0:
            next_step = {
                "id": "clean_tags",
                "title": "4. 预览并清洗 NFO 标签",
                "detail": "按规则过滤刮削噪音、合并同义词并补齐基础前缀标签。",
                "target_page": "tags",
                "action_label": "前往标签清洗",
                "external_step": None,
            }
        elif (ext_steps.get("peach_refresh_at") or 0) < (tag_preview.get("created_at") or 0):
            next_step = {
                "id": "peach_refresh",
                "title": "5. 在 Peach 刷新本地元数据（等待确认）",
                "detail": "标签已清洗完成，请在 Peach 刷新元数据并抽查分类、标签和播放路径。",
                "target_page": "maintenance",
                "action_label": "打开馆藏维护",
                "external_step": "peach_refresh",
            }
        else:
            next_step = {
                "id": "all_done",
                "title": "当前批次已全部完成",
                "detail": "有新增文件时从「文件整理」开始，或定期在「馆藏维护」核对 Peach 索引。",
                "target_page": "organize",
                "action_label": "开始新批次",
                "external_step": None,
            }

        earliest_expiry = min((item["created"] + RETENTION for item in trash_items), default=None)
        return {
            "active_task": active_snap,
            "latest_batch": {
                "preview": org_preview,
                "last_execute": latest_org_exec,
                "undo_count": len(undo_logs),
                "latest_undo": undo_logs[0] if undo_logs else None,
            },
            "next_step": next_step,
            "external_steps": ext_steps,
            "daily": {
                "sync": self.sync_status.copy(),
                "interval": self.config.auto_dislike_seconds,
                "configured": self._peach_configured(),
                "trash_count": len(trash_items),
                "earliest_expiry": earliest_expiry,
                "maintenance": maint_preview,
            },
            "index": self.file_index.stats(),
            "journal": self.task_store.journal_summary(),
        }

    def get_status_payload(self) -> Dict[str, Any]:
        subdirs = self.list_source_subdirs()
        current = self.active_scan()
        return {
            "enable": bool(self.config.enable),
            "sources": [str(p) for p in subdirs],
            "source_items": [{"name": p.name, "path": str(p)} for p in subdirs],
            "target": str(self.library_root) if self.library_root is not None else "",
            "external_sources_dir": str(self.sources_dir) if self.sources_dir is not None else "",
            "external_sources": list(self.config.external_sources),
            "auto_organize_minutes": self.config.auto_organize_minutes,
            "auto_clean_tags_minutes": self.config.auto_clean_tags_minutes,
            "auto_dislike_seconds": self.config.auto_dislike_seconds,
            "maintenance_hours": self.config.maintenance_hours,
            "recent_logs": self.scheduler_log[-20:],
            "active_task": current.snapshot() if current else None,
        }

    def get_maintenance_payload(self) -> Dict[str, Any]:
        configured = self._peach_configured()
        url = self._safe_peach_url()
        return {
            "configured": configured,
            "hours": self.config.maintenance_hours,
            "url": url,
            "latest": self.task_store.get_preview("maintenance"),
            "cache": read_cache_report(url, self.config.peach_token_file) if configured else {"status": "unconfigured"},
        }

    def get_trash_payload(self) -> Dict[str, Any]:
        return {
            "items": self.cleanup.trash(),
            "retention": RETENTION,
            "grace": GRACE,
            "interval": self.config.auto_dislike_seconds,
            "sync": self.sync_status.copy(),
            "configured": self._peach_configured(),
        }

    def _refresh_inbox_paths(self, target_dir: Path, paths: List[Path]) -> bool:
        """清理/恢复涉及 ``04_待整理_Inbox`` 时，仅增量刷新受影响目录并清理已失效草稿。"""
        if not paths:
            return False
        inbox_root = (target_dir.resolve() / INBOX).resolve()
        affected_parents: Set[str] = set()
        for raw_p in paths:
            try:
                p_res = Path(raw_p).resolve()
                rel = p_res.relative_to(inbox_root)
            except (OSError, ValueError):
                continue
            parent_rel = "." if len(rel.parts) <= 1 else "/".join(rel.parts[:-1])
            affected_parents.add(parent_rel)
        if not affected_parents:
            return False
        try:
            _, _, _, prior_items = self.task_store.load_inbox_snapshot()
            prior_in_scope = {
                str(r["rel_path"]): r
                for r in prior_items
                if str(r.get("parent_rel") or ".") in affected_parents
            }
            rescan_inbox_dirs(
                target_dir,
                affected_parents,
                file_index=self.file_index,
                task_store=self.task_store,
            )
            _, _, _, cur_items = self.task_store.load_inbox_snapshot()
            cur_by_rel = {str(r["rel_path"]): r for r in cur_items}
            stale_ids: Set[str] = set()
            for rel_path, prev_it in prior_in_scope.items():
                iid = str(prev_it.get("item_id") or "")
                if not iid:
                    continue
                cur_it = cur_by_rel.get(rel_path)
                if (
                    cur_it is None
                    or str(cur_it.get("dev")) != str(prev_it.get("dev"))
                    or str(cur_it.get("ino")) != str(prev_it.get("ino"))
                    or int(cur_it.get("size") or 0) != int(prev_it.get("size") or 0)
                    or int(cur_it.get("mtime_ns") or 0) != int(prev_it.get("mtime_ns") or 0)
                ):
                    stale_ids.add(iid)
            if stale_ids:
                _prune_stale_inbox_draft(self.task_store, stale_ids, cur_items)
            return True
        except Exception as exc:
            LOGGER.warning("局部刷新待整理目录失败: %s", exc)
            if hasattr(self.task_store, "set_inbox_needs_rescan"):
                self.task_store.set_inbox_needs_rescan(True)
            return False

    def _refresh_library_paths(self, target_dir: Path, paths: Iterable[Path]) -> Tuple[bool, bool]:
        """对位于 ``01``～``03`` 内的受影响路径执行局部增量库内刷新，返回 ``(refreshed, needs_rescan)``。"""
        lib_root = target_dir.resolve()
        roots = [lib_root]
        if self.legacy_target_dir is not None:
            roots.append(self.legacy_target_dir.resolve())
        affected_dirs: Set[Path] = set()
        for raw_p in paths:
            if raw_p is None:
                continue
            p_str = str(raw_p)
            for root in roots:
                rel = _extract_rel_under_root(p_str, root)
                if rel and rel.split("/", 1)[0] in LIBRARY_CATEGORIES:
                    affected_dirs.add((lib_root / rel).parent)
                    break
        if not affected_dirs:
            return False, False
        try:
            rescan_library_dirs(
                lib_root,
                self.data_dir,
                self.task_store,
                affected_dirs,
            )
            return True, False
        except Exception as exc:
            LOGGER.warning("局部刷新库内清单失败: %s", exc)
            if hasattr(self.task_store, "set_library_needs_rescan"):
                self.task_store.set_library_needs_rescan(True)
            return False, True

    def restore_trash(self, token: str) -> Dict[str, Any]:
        with self.task_lock:
            self.latest_preview_path.unlink(missing_ok=True)
            orig_path: Optional[Path] = None
            try:
                for entry in self.cleanup.trash():
                    if str(entry.get("id") or "") == str(token):
                        raw_orig = str(entry.get("original") or "").strip()
                        if raw_orig:
                            orig_path = Path(raw_orig)
                        break
            except Exception:
                orig_path = None
            self.cleanup.restore(str(token))
            if self.library_root is not None and orig_path is not None:
                self._refresh_inbox_paths(self.library_root, [orig_path])
                self._refresh_library_paths(self.library_root, [orig_path])
            self.task_store.mark_stale(["cleanup:duplicate", "cleanup:dislike", "organize", "clean-tags", "maintenance", "inbox", "library"])
        return {"ok": True}

    def _record_batch_roots(self, undo_log_name: str, src_paths: List[Path]) -> None:
        if not hasattr(self.task_store, "record_batch_root_identity"):
            return
        allowed = self.allowed_rollback_roots()
        seen_roots: set[Path] = set()
        for src in src_paths:
            try:
                src_res = Path(src).resolve()
            except OSError:
                continue
            matched = []
            for r in allowed:
                try:
                    src_res.relative_to(r)
                    matched.append(r)
                except ValueError:
                    continue
            if not matched:
                continue
            owning = max(matched, key=lambda r: len(r.parts))
            if owning in seen_roots or not owning.is_dir():
                continue
            seen_roots.add(owning)
            try:
                rst = owning.stat(follow_symlinks=False)
                self.task_store.record_batch_root_identity(
                    undo_log_name, str(owning), dev=str(rst.st_dev), ino=str(rst.st_ino)
                )
            except OSError:
                pass

    def get_undo_logs(self) -> Dict[str, Any]:
        logs = sorted(
            [p.name for p in self.data_dir.glob("undo_log_*.csv")],
            reverse=True,
        ) if self.data_dir.exists() else []
        statuses: Dict[str, Dict[str, Any]] = {}
        for name in logs:
            statuses[name] = read_undo_batch_status(self.data_dir / name, task_store=self.task_store)
        return {"logs": logs, "statuses": statuses}

    def run_undo_log(self, log_name: str) -> Dict[str, Any]:
        safe_name = Path(str(log_name or "")).name
        if not safe_name.startswith("undo_log_") or not safe_name.endswith(".csv"):
            raise ValueError("非法日志文件名")
        target_dir = self._require_library_root()
        with self.task_lock:
            log_path = self.data_dir / safe_name
            before_state = read_undo_batch_status(log_path, task_store=self.task_store)
            before_status = str(before_state.get("status") or "")
            if before_status == "running":
                return {
                    "restored": 0,
                    "failed": 1,
                    "batch_running": True,
                    "status": "running",
                    "errors": ["该整理批次仍在执行中，请等待批次结束后再回滚"],
                }
            if before_status != "completed" and log_path.exists():
                dependents = find_undo_dependent_batches(
                    log_path,
                    target_dir,
                    self.task_store,
                    legacy_target_root=self.legacy_target_dir,
                )
                if dependents:
                    total_cnt = sum(int(d["count"]) for d in dependents) or 1
                    names = "、".join(str(d["batch_name"]) for d in dependents)
                    return {
                        "restored": 0,
                        "failed": total_cnt,
                        "status": before_status,
                        "blocked_by": [str(d["batch_name"]) for d in dependents],
                        "blocked_by_details": dependents,
                        "errors": [
                            f"无法直接整批回滚 {safe_name}：其中 {total_cnt} 个文件已被后续批次移动（请先撤回：{names}），再重试回滚本批"
                        ],
                    }
            self.latest_preview_path.unlink(missing_ok=True)
            was_completed = bool(before_state.get("completed")) or before_status == "completed"
            restored, failed, errors = run_undo(
                log_path,
                self._fallback_source_root(),
                target_dir,
                file_index=self.file_index,
                legacy_source_root=self.legacy_sources_dir,
                legacy_target_root=self.legacy_target_dir,
                allowed_source_roots=self.allowed_rollback_roots(),
                task_store=self.task_store,
            )
            after_state = read_undo_batch_status(log_path, task_store=self.task_store)
            is_inbox_batch = (
                str(before_state.get("origin") or "") == "inbox"
                or str(after_state.get("origin") or "") == "inbox"
            )
            is_library_batch = (
                str(before_state.get("origin") or "") == "library"
                or str(after_state.get("origin") or "") == "library"
            )
            inbox_refreshed = False
            inbox_needs_rescan = False
            library_refreshed = False
            library_needs_rescan = False
            if restored > 0 and log_path.is_file():
                affected_parents: Set[str] = set()
                inbox_root = (target_dir / INBOX).resolve()
                try:
                    with log_path.open("r", encoding="utf-8-sig", newline="") as fh:
                        for row in csv.DictReader(fh):
                            src_val = str(row.get("original_path") or row.get("src") or "").strip()
                            if not src_val:
                                continue
                            src_p = Path(src_val)
                            if not src_p.is_absolute():
                                continue
                            try:
                                rel = src_p.resolve().relative_to(inbox_root)
                            except (OSError, ValueError):
                                continue
                            parent_rel = "." if len(rel.parts) <= 1 else "/".join(rel.parts[:-1])
                            affected_parents.add(parent_rel)
                    if affected_parents:
                        rescan_inbox_dirs(
                            target_dir,
                            affected_parents,
                            file_index=self.file_index,
                            task_store=self.task_store,
                        )
                        inbox_refreshed = True
                except Exception as exc:
                    LOGGER.warning("回滚后局部刷新待整理目录失败: %s", exc)
                    if is_inbox_batch or affected_parents:
                        inbox_needs_rescan = True
                        if hasattr(self.task_store, "set_inbox_needs_rescan"):
                            self.task_store.set_inbox_needs_rescan(True)
            if restored > 0 and log_path.is_file():
                before_rows = {str(x) for x in (before_state.get("restored_rows") or [])}
                after_rows = {str(x) for x in (after_state.get("restored_rows") or [])}
                newly_restored = after_rows - before_rows
                # 若 mock/旧状态未填充 restored_rows，则回退解析全部 CSV 行
                target_row_keys: Optional[Set[str]] = (
                    newly_restored if newly_restored else (None if not after_rows else set())
                )
                reopen_ids: List[str] = []
                moved_back_cur_ids: List[str] = []
                affected_lib_dirs: Set[Path] = set()
                lib_roots = [target_dir.resolve()]
                if self.legacy_target_dir is not None:
                    lib_roots.append(self.legacy_target_dir.resolve())

                def _lib_rel_path(raw_path: str) -> str:
                    for root in lib_roots:
                        rel = _extract_rel_under_root(raw_path, root)
                        if rel and rel.split("/", 1)[0] in LIBRARY_CATEGORIES:
                            return rel
                    return ""

                try:
                    with log_path.open("r", encoding="utf-8-sig", newline="") as fh:
                        for idx, row in enumerate(csv.DictReader(fh)):
                            if target_row_keys is not None and str(idx) not in target_row_keys:
                                continue
                            src_val = str(row.get("original_path") or row.get("src") or "").strip()
                            cur_val = str(row.get("current_path") or row.get("dst") or "").strip()
                            orig_rel = _lib_rel_path(src_val)
                            cur_rel = _lib_rel_path(cur_val)
                            if orig_rel:
                                reopen_ids.append(anonymous_item_id(orig_rel))
                                affected_lib_dirs.add((target_dir / orig_rel).parent)
                            if cur_rel:
                                cur_id = anonymous_item_id(cur_rel)
                                moved_back_cur_ids.append(cur_id)
                                reopen_ids.append(cur_id)
                                affected_lib_dirs.add((target_dir / cur_rel).parent)
                except Exception as exc:
                    LOGGER.warning("回滚后解析库内恢复清单失败: %s", exc)
                if is_library_batch or affected_lib_dirs or moved_back_cur_ids:
                    reopen_ids = list(dict.fromkeys(reopen_ids))
                    moved_back_cur_ids = list(dict.fromkeys(moved_back_cur_ids))
                    if is_library_batch and reopen_ids:
                        self.task_store.delete_library_review_decisions(reopen_ids)
                    elif moved_back_cur_ids:
                        self.task_store.delete_library_review_decisions(moved_back_cur_ids)
                    if affected_lib_dirs:
                        try:
                            rescan_library_dirs(
                                target_dir,
                                self.data_dir,
                                self.task_store,
                                affected_lib_dirs,
                            )
                            library_refreshed = True
                            library_needs_rescan = False
                        except Exception as exc:
                            LOGGER.warning("回滚后局部刷新库内清单失败: %s", exc)
                            if moved_back_cur_ids:
                                self.task_store.remove_library_items(moved_back_cur_ids)
                            self.task_store.set_library_needs_rescan(True)
                            library_needs_rescan = True
                    elif is_library_batch:
                        if moved_back_cur_ids:
                            self.task_store.remove_library_items(moved_back_cur_ids)
                        self.task_store.set_library_needs_rescan(True)
                        library_needs_rescan = True
            self.task_store.mark_stale(["organize", "cleanup:duplicate", "clean-tags", "maintenance", "inbox", "library"])
            self.record_log(f"[撤销回滚] {safe_name}: 恢复 {restored} 个，失败 {failed} 个")
            out: Dict[str, Any] = {
                "restored": restored,
                "failed": failed,
                "status": after_state.get("status", ""),
                "errors": errors[:50],
            }
            if inbox_refreshed:
                out["inbox_refreshed"] = True
            if inbox_needs_rescan:
                out["inbox_needs_rescan"] = True
            if library_refreshed:
                out["library_refreshed"] = True
            if library_needs_rescan:
                out["library_needs_rescan"] = True
            if was_completed and after_state.get("status") == "completed":
                out["already_undone"] = True
            return out

    # ==================== 待整理工作台（P0-A 只读分拣） ====================

    def scan_inbox(
        self,
        body: Dict[str, Any],
        progress: ScanProgress | None = None,
        *,
        task_id: str = "",
    ) -> Dict[str, Any]:
        del task_id
        progress = progress or ScanProgress()
        target_dir = self._require_library_root()
        force_full = bool(body.get("force_recheck", False))
        res = run_inbox_scan(
            target_dir,
            file_index=self.file_index,
            task_store=self.task_store,
            progress=progress,
            force_full=force_full,
        )
        stats = res["stats"]
        self.record_log(
            f"[待整理分组] 共 {stats['total_videos']} 部视频（复用 {stats['reused_items']}，"
            f"重读NFO {stats['nfo_parsed']}，缓存命中 {stats['nfo_cache_hits']}，冲突 {stats['conflict_items']}）"
        )
        return {
            "version": res["version"],
            "stats": stats,
            "total": stats["total_videos"],
            "read_only": True,
        }

    @staticmethod
    def _decorate_inbox_draft(draft: Dict[str, Any]) -> Dict[str, Any]:
        safe = {k: v for k, v in draft.items() if k != "history"}
        tc = safe.get("target_choice") if isinstance(safe.get("target_choice"), dict) else {}
        cat = str(tc.get("category") or "").strip()
        confirmed = bool(tc.get("confirmed", False)) and bool(cat)
        safe["target_choice"] = {**tc, "category": cat, "confirmed": confirmed}
        safe["needs_target_confirm"] = not confirmed
        safe["can_undo"] = bool(draft.get("history"))
        return safe

    def get_inbox_groups(
        self,
        *,
        view: str = "dir",
        dir_filter: str = "",
        status_filter: str = "",
        sample_seed: int = 0,
    ) -> Dict[str, Any]:
        version, updated_at, stats, items = self.task_store.load_inbox_snapshot()
        draft = self.task_store.get_inbox_draft()
        safe_draft = self._decorate_inbox_draft(draft)
        return build_inbox_groups_payload(
            items,
            view=view,
            dir_filter=dir_filter,
            status_filter=status_filter,
            draft=safe_draft,
            version=version,
            updated_at=updated_at,
            stats=stats,
            sample_seed=sample_seed,
        )

    def get_inbox_items(
        self,
        *,
        view: str = "dir",
        dir_filter: str = "",
        group_key: str = "",
        status_filter: str = "",
        offset: int = 0,
        limit: int = 100,
    ) -> Dict[str, Any]:
        safe_view = view if view in VALID_VIEWS else "dir"
        version, _, _, items = self.task_store.load_inbox_snapshot()
        draft = self.task_store.get_inbox_draft()
        selected_item_ids = resolve_selected_item_ids(items, draft)
        excluded_items = set(str(x) for x in (draft.get("excluded_items") or []))
        deferred_items = set(str(x) for x in (draft.get("deferred_items") or []))
        item_overrides = dict(draft.get("item_overrides") or {})

        matched: List[Dict[str, Any]] = []
        for it in items:
            iid = str(it["item_id"])
            g_key, g_label, _ = _group_key_for_item(it, safe_view)
            top = "." if str(it.get("parent_rel") or ".") == "." else str(it["parent_rel"]).split("/", 1)[0]
            if dir_filter and dir_filter != "all" and top != dir_filter:
                continue
            if group_key and g_key != group_key:
                continue
            is_def = iid in deferred_items
            is_conf = bool(it.get("is_conflict"))
            is_sel = iid in selected_item_ids and iid not in excluded_items and not is_def
            if status_filter == "conflict" and not is_conf:
                continue
            if status_filter == "deferred" and not is_def:
                continue
            if status_filter == "pending" and is_def:
                continue
            if status_filter == "selected" and not is_sel:
                continue

            nfo_raw = it.get("nfo") or {}
            matched.append({
                "item_id": iid,
                "group_key": g_key,
                "group_label": g_label,
                "rel_path": it.get("rel_path", ""),
                "parent_rel": it.get("parent_rel", "."),
                "filename": it.get("filename", ""),
                "size": int(it.get("size") or 0),
                "companions": list(it.get("companions") or []),
                "shared_companions": list(it.get("shared_companions") or []),
                "accounts": list(it.get("accounts") or []),
                "platform_hint": it.get("platform_hint", ""),
                "account_notes": list(it.get("account_notes") or []),
                "actors": list(it.get("actors") or []),
                "nfo": {
                    "title": nfo_raw.get("title", ""),
                    "actors": list(nfo_raw.get("actors") or []),
                    "tags": list(nfo_raw.get("tags") or []),
                    "num": nfo_raw.get("num", ""),
                    "error": nfo_raw.get("error", ""),
                },
                "classifier_category": it.get("classifier_category", ""),
                "classifier_reason": it.get("classifier_reason", ""),
                "detected_code": it.get("detected_code", ""),
                "source_hint": dict(it.get("source_hint") or {}),
                "conflict_reason": it.get("conflict_reason", ""),
                "is_conflict": is_conf,
                "is_loose": bool(it.get("is_loose")),
                "selected": is_sel,
                "excluded": iid in excluded_items,
                "deferred": is_def,
                "override": item_overrides.get(iid),
            })

        total = len(matched)
        page = matched[offset : offset + limit]
        return {
            "version": version,
            "total": total,
            "offset": offset,
            "limit": limit,
            "items": page,
        }

    def save_inbox_draft(self, body: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("草稿请求体应为 JSON 对象")
        current = self.task_store.get_inbox_draft()
        history = list(current.get("history") or [])

        if body.get("action") == "undo":
            if not history:
                safe = self._decorate_inbox_draft(current)
                safe["can_undo"] = False
                return {"ok": True, "undone": False, "draft": safe}
            prev = history.pop()
            prev["history"] = history
            saved = self.task_store.save_inbox_draft(prev)
            self.task_store.mark_stale(["inbox"])
            safe = self._decorate_inbox_draft(saved)
            safe["can_undo"] = bool(history)
            return {"ok": True, "undone": True, "draft": safe}

        version, _, _, items = self.task_store.load_inbox_snapshot()
        valid_ids = {str(it["item_id"]) for it in items}
        if body.get("version") is not None:
            try:
                req_ver = int(body.get("version") or 0)
            except (TypeError, ValueError) as exc:
                raise ValueError("清单版本号无效") from exc
            if req_ver > 0 and version > 0 and req_ver != version:
                raise ValueError("待整理清单已更新，请刷新后重新选择")

        raw_dir_filter = str(body.get("dir_filter") or "").strip()
        dir_filter = "" if raw_dir_filter in ("", "all") else raw_dir_filter
        status_filter = str(body.get("status_filter") or "").strip()

        def _clean_choice(
            raw_choice: Any,
            fallback: Dict[str, Any],
            *,
            explicit: bool = False,
            allow_empty_category: bool = False,
        ) -> Dict[str, Any]:
            if not isinstance(raw_choice, dict):
                out = dict(fallback)
                if allow_empty_category:
                    out_cat = str(out.get("category") or "").strip()
                    out["category"] = out_cat
                    out["confirmed"] = bool(out.get("confirmed", False)) and bool(out_cat)
                return out
            if "category" in raw_choice:
                cat = str(raw_choice.get("category") or "").strip()
            else:
                cat = str(fallback.get("category") or ("" if allow_empty_category else "02_素人_社媒")).strip()
            if cat:
                if cat not in VIDEO_CATEGORIES:
                    raise ValueError(f"不支持的目标大类: {cat}")
            elif not allow_empty_category:
                raise ValueError("目标大类不能为空")
            mode = str(raw_choice.get("mode") or fallback.get("mode") or "keep_collection").strip()
            if mode not in VALID_TARGET_MODES:
                raise ValueError(f"不支持的归档模式: {mode}")
            sub = str(raw_choice.get("subcategory") or "").strip()
            if sub and sub not in VALID_ANIME_SUBCATEGORIES:
                raise ValueError(f"不支持的动漫/3D 子类: {sub}")
            for text_key in ("source", "folder_name"):
                val = str(raw_choice.get(text_key) or "").strip()
                if "\x00" in val or val.startswith(("/", "\\")) or "\\" in val or ".." in val or ":" in val:
                    raise ValueError(f"{text_key} 不能包含绝对路径或越界字符")
            cleaned: Dict[str, Any] = {
                "category": cat,
                "mode": mode,
                "source": str(raw_choice.get("source") or "").strip()[:64],
                "subcategory": sub,
                "folder_name": str(raw_choice.get("folder_name") or "").strip()[:96],
            }
            if allow_empty_category:
                if "confirmed" in raw_choice:
                    if not isinstance(raw_choice["confirmed"], bool):
                        raise ValueError("confirmed 应为布尔值")
                    cleaned["confirmed"] = bool(raw_choice["confirmed"]) and bool(cat)
                elif explicit:
                    cleaned["confirmed"] = bool(cat)
                else:
                    cleaned["confirmed"] = bool(fallback.get("confirmed", False)) and bool(cat)
            else:
                # 仅单片覆盖允许携带人工番号/确认无番号归入 01 的标记，避免批量草稿绕过拦截
                if "manual_code" in raw_choice:
                    mc = str(raw_choice.get("manual_code") or "").strip()[:40]
                    if "\x00" in mc or "/" in mc or "\\" in mc or ".." in mc or ":" in mc:
                        raise ValueError("manual_code 包含非法字符")
                    if mc:
                        cleaned["manual_code"] = mc
                if "confirm_no_code" in raw_choice:
                    if not isinstance(raw_choice["confirm_no_code"], bool):
                        raise ValueError("confirm_no_code 应为布尔值")
                    if raw_choice["confirm_no_code"]:
                        cleaned["confirm_no_code"] = True
            return cleaned

        snap_prev = {k: v for k, v in current.items() if k != "history"}
        history.append(snap_prev)
        if len(history) > 20:
            history = history[-20:]

        prev_selected_groups = [str(g) for g in (current.get("selected_groups") or []) if isinstance(g, str) and g]
        prev_selected_set = set(prev_selected_groups)
        if "selected_items" in current and isinstance(current.get("selected_items"), (list, set, tuple)):
            prev_selected_items = {str(x) for x in current["selected_items"] if x}
        else:
            prev_selected_items = resolve_selected_item_ids(items, current)

        cur_excluded_set = {str(x) for x in (current.get("excluded_items") or []) if x}
        cur_deferred_set = {str(x) for x in (current.get("deferred_items") or []) if x}

        def _sync_selected_groups(candidate_keys: List[str], sel_items: Set[str]) -> List[str]:
            if not valid_ids:
                return list(dict.fromkeys(candidate_keys))
            kept: List[str] = []
            for gk in dict.fromkeys(candidate_keys):
                full_ids = resolve_group_item_ids(items, gk) - cur_excluded_set - cur_deferred_set
                if full_ids and full_ids.issubset(sel_items):
                    kept.append(gk)
            return kept

        if body.get("action") == "select_group":
            target_group_key = str(body.get("group_key") or "").strip()
            if not target_group_key:
                raise ValueError("缺少 group_key")
            want_selected = bool(body.get("selected", True))
            matched_ids = resolve_group_item_ids(
                items,
                target_group_key,
                dir_filter=dir_filter,
                status_filter=status_filter,
                excluded_items=cur_excluded_set,
                deferred_items=cur_deferred_set,
                selected_items=prev_selected_items,
            )
            next_selected_items = {
                x for x in prev_selected_items if x in valid_ids or not valid_ids
            }
            if want_selected:
                # 勾选整组时不重新纳入已排除或已暂缓的成员，并清理本组内残留的已排除/暂缓 ID
                next_selected_items -= (matched_ids & (cur_excluded_set | cur_deferred_set))
                next_selected_items |= (matched_ids - cur_excluded_set - cur_deferred_set)
                candidate_groups = [*prev_selected_groups, target_group_key]
            else:
                next_selected_items -= matched_ids
                candidate_groups = [g for g in prev_selected_groups if g != target_group_key]
            selected_groups = _sync_selected_groups(candidate_groups, next_selected_items)
        else:
            selected_groups = list(
                dict.fromkeys(
                    str(g)
                    for g in (body.get("selected_groups") if "selected_groups" in body else prev_selected_groups)
                    if isinstance(g, str) and g
                )
            )
            if "selected_items" in body and isinstance(body.get("selected_items"), (list, set, tuple)):
                next_selected_items = {
                    str(x) for x in body["selected_items"] if x and (str(x) in valid_ids or not valid_ids)
                }
            elif "selected_groups" in body:
                new_selected_set = set(selected_groups)
                added_groups = [g for g in selected_groups if g not in prev_selected_set]
                removed_groups = [g for g in prev_selected_groups if g not in new_selected_set]
                next_selected_items = {
                    x for x in prev_selected_items if x in valid_ids or not valid_ids
                }
                if removed_groups:
                    removed_ids: Set[str] = set()
                    for gk in removed_groups:
                        removed_ids |= resolve_group_item_ids(
                            items,
                            gk,
                            dir_filter=dir_filter,
                            status_filter=status_filter,
                            excluded_items=cur_excluded_set,
                            deferred_items=cur_deferred_set,
                            selected_items=prev_selected_items,
                        )
                    remaining_ids: Set[str] = set()
                    for gk in selected_groups:
                        remaining_ids |= resolve_group_item_ids(
                            items,
                            gk,
                            dir_filter=dir_filter,
                            status_filter=status_filter,
                            excluded_items=cur_excluded_set,
                            deferred_items=cur_deferred_set,
                            selected_items=prev_selected_items,
                        )
                    next_selected_items -= (removed_ids - remaining_ids)
                for gk in added_groups:
                    next_selected_items |= resolve_group_item_ids(
                        items,
                        gk,
                        dir_filter=dir_filter,
                        status_filter=status_filter,
                        excluded_items=cur_excluded_set,
                        deferred_items=cur_deferred_set,
                        selected_items=prev_selected_items,
                    )
                if dir_filter or status_filter:
                    selected_groups = _sync_selected_groups(selected_groups, next_selected_items)
            else:
                next_selected_items = {
                    x for x in prev_selected_items if x in valid_ids or not valid_ids
                }

        excluded_raw = body.get("excluded_items") if "excluded_items" in body else current.get("excluded_items") or []
        deferred_raw = body.get("deferred_items") if "deferred_items" in body else current.get("deferred_items") or []
        excluded_items = sorted({str(x) for x in excluded_raw if str(x) in valid_ids or not valid_ids})
        deferred_items = sorted({str(x) for x in deferred_raw if str(x) in valid_ids or not valid_ids})

        overrides_in = body.get("item_overrides") if "item_overrides" in body else current.get("item_overrides") or {}
        clean_overrides: Dict[str, Any] = {}
        if isinstance(overrides_in, dict):
            for iid, raw_ov in overrides_in.items():
                if valid_ids and str(iid) not in valid_ids:
                    continue
                if raw_ov is None:
                    continue
                clean_overrides[str(iid)] = _clean_choice(
                    raw_ov,
                    current.get("target_choice") or {},
                    explicit=True,
                    allow_empty_category=False,
                )

        has_explicit_target = "target_choice" in body
        new_choice = _clean_choice(
            body.get("target_choice") if has_explicit_target else current.get("target_choice"),
            current.get("target_choice") or {"category": "", "mode": "split_by_account", "confirmed": False},
            explicit=has_explicit_target,
            allow_empty_category=True,
        )
        new_draft = {
            "version": int(body.get("version") or version or 0),
            "selected_groups": selected_groups,
            "selected_items": sorted(next_selected_items),
            "excluded_items": excluded_items,
            "deferred_items": deferred_items,
            "item_overrides": clean_overrides,
            "target_choice": new_choice,
            "history": history,
        }
        saved = self.task_store.save_inbox_draft(new_draft)
        self.task_store.mark_stale(["inbox"])
        safe = self._decorate_inbox_draft(saved)
        safe["can_undo"] = bool(history)
        return {"ok": True, "draft": safe}

    def preview_inbox(self, body: Dict[str, Any]) -> Dict[str, Any]:
        target_dir = self._require_library_root()
        safe_view = str((body or {}).get("view") or "dir")
        if safe_view not in VALID_VIEWS:
            safe_view = "dir"
        raw_policy = str((body or {}).get("conflict_policy") or "skip").strip().lower()
        safe_policy = raw_policy if raw_policy in VALID_CONFLICT_POLICIES else "skip"
        allow_conflicts = bool((body or {}).get("allow_conflicts", False))
        version, _, _, items = self.task_store.load_inbox_snapshot()
        draft = self.task_store.get_inbox_draft()
        draft_revision = int(draft.get("revision") or 0)
        tc = draft.get("target_choice") if isinstance(draft.get("target_choice"), dict) else {}
        tc_cat = str(tc.get("category") or "").strip()
        if not tc_cat or not bool(tc.get("confirmed", False)):
            raise ValueError("请先确认本批整理去向后再生成预览")

        _, summary, locked_entries = build_inbox_move_plans(
            target_dir,
            items,
            draft,
            view=safe_view,
            conflict_policy=safe_policy,
            allow_conflicts=allow_conflicts,
        )
        all_preview_rows = summary.pop("_all_preview_rows", list(summary.get("items") or []))
        summary["version"] = version
        summary["draft_revision"] = draft_revision
        summary["needs_target_confirm"] = False
        summary["target_choice"] = {**tc, "category": tc_cat, "confirmed": True}
        options = {
            "view": safe_view,
            "conflict_policy": safe_policy,
            "allow_conflicts": allow_conflicts,
            "draft_revision": draft_revision,
            "plan_digest": summary.get("plan_digest", ""),
        }
        self.task_store.save_inbox_preview_rows(summary["preview_id"], all_preview_rows)
        self.task_store.save_preview(
            slot="inbox",
            task_id="",
            preview_id=summary["preview_id"],
            scope_key=json.dumps(options, ensure_ascii=False, sort_keys=True),
            options=options,
            index_versions=self.file_index.get_root_versions(),
            rules_version="",
            summary=summary,
            items=locked_entries,
        )
        return summary

    def get_inbox_preview_items(
        self,
        preview_id: str,
        *,
        offset: int = 0,
        limit: int = 100,
        status_filter: str = "",
    ) -> Dict[str, Any]:
        safe_id = str(preview_id or "").strip()
        if not safe_id:
            raise ValueError("缺少预览 ID")
        res = self.task_store.get_inbox_preview_items(
            safe_id,
            offset=offset,
            limit=limit,
            status_filter=status_filter,
        )
        if not res.get("found"):
            raise ValueError("未找到对应预览明细，请重新生成预览")
        saved = self.task_store.get_preview("inbox")
        res["stale"] = bool(
            saved is None or saved.get("stale") or saved.get("preview_id") != safe_id
        )
        return res

    def execute_inbox(
        self,
        body: Dict[str, Any],
        progress: ScanProgress | None = None,
        *,
        task_id: str = "",
    ) -> Dict[str, Any]:
        progress = progress or ScanProgress()
        target_dir = self._require_library_root()
        lib_root = target_dir.resolve()
        preview_id = str((body or {}).get("preview_id") or "").strip()
        if not preview_id:
            raise ValueError("请先生成待整理移动预览后再执行")

        existing_exec = self.task_store.get_inbox_execution(preview_id)
        if existing_exec is not None:
            if existing_exec.get("status") == "failed":
                return {
                    "already_executed": True,
                    "preview_id": preview_id,
                    "task_id": existing_exec.get("task_id", ""),
                    "status": "failed",
                    "error": "该预览上次执行异常中断，请先刷新并检查回滚记录后重新预览",
                }
            return {
                "already_executed": True,
                "reused": existing_exec.get("status") == "running",
                "preview_id": preview_id,
                "task_id": existing_exec.get("task_id", ""),
                "status": existing_exec.get("status", ""),
                "result": existing_exec.get("result"),
            }

        saved = self.task_store.get_preview("inbox", include_items=True)
        if saved is None or saved.get("stale") or saved.get("preview_id") != preview_id:
            raise PreviewChanged("待整理预览已过期或发生变化，请重新预览")

        current_draft = self.task_store.get_inbox_draft()
        cur_tc = current_draft.get("target_choice") if isinstance(current_draft.get("target_choice"), dict) else {}
        if not str(cur_tc.get("category") or "").strip() or not bool(cur_tc.get("confirmed", False)):
            raise PreviewChanged("请先确认本批整理去向并重新生成预览后再执行")
        saved_rev = (saved.get("options") or {}).get("draft_revision")
        if saved_rev is None or int(current_draft.get("revision") or 0) != int(saved_rev):
            raise PreviewChanged("待整理草稿已变更，请重新生成预览后再执行")

        locked_entries = list(saved.get("items") or [])
        if not locked_entries:
            raise ValueError("当前预览没有可执行的视频")

        claimed, race_exec = self.task_store.claim_inbox_execution(preview_id, task_id)
        if not claimed:
            return {
                "already_executed": True,
                "reused": bool(race_exec and race_exec.get("status") == "running"),
                "preview_id": preview_id,
                "task_id": race_exec.get("task_id", "") if race_exec else "",
                "status": race_exec.get("status", "") if race_exec else "",
                "result": race_exec.get("result") if race_exec else None,
            }

        try:
            plans: List[MovePlan] = []
            group_records: List[Dict[str, Any]] = []
            reserved_dsts: Set[Path] = set()
            inbox_root = (lib_root / INBOX).resolve()
            dir_comp_cache: Dict[Path, Tuple[Optional[Dict[str, Tuple[List[str], List[str], Optional[Path]]]], str]] = {}
            skipped_groups = 0
            verify_errors: List[str] = []

            for entry in locked_entries:
                iid = str(entry.get("item_id") or "")
                rel_path = str(entry.get("rel_path") or "")
                dst_rel = str(entry.get("dst_rel") or "").replace("\\", "/").strip("/")
                category = str(entry.get("category") or "")
                if not iid or not rel_path or not dst_rel or category not in VIDEO_CATEGORIES or category == INBOX:
                    skipped_groups += 1
                    group_records.append({"item_id": iid, "status": "skipped", "reason": "锁定条目路径非法"})
                    continue
                try:
                    video_src = resolve_inbox_item_file(lib_root, {"rel_path": rel_path})
                    v_st = video_src.stat(follow_symlinks=False)
                except (OSError, ValueError) as exc:
                    skipped_groups += 1
                    msg = f"{rel_path}: 源文件不可用（{exc}）"
                    verify_errors.append(msg)
                    group_records.append({"item_id": iid, "status": "needs_review", "reason": msg})
                    continue

                if (
                    str(v_st.st_dev) != str(entry.get("dev") or "")
                    or str(v_st.st_ino) != str(entry.get("ino") or "")
                    or int(v_st.st_size) != int(entry.get("size") or 0)
                    or int(v_st.st_mtime_ns) != int(entry.get("mtime_ns") or 0)
                ):
                    skipped_groups += 1
                    msg = f"{rel_path}: 执行前检测到文件身份变化，已跳过"
                    verify_errors.append(msg)
                    group_records.append({"item_id": iid, "status": "needs_review", "reason": msg})
                    continue

                video_dst = lib_root / dst_rel
                if not video_dst.parent.resolve().is_relative_to(lib_root):
                    skipped_groups += 1
                    group_records.append({"item_id": iid, "status": "needs_review", "reason": "目标路径超出媒体库范围"})
                    continue

                # 按父目录一次性复核实时旁车归属，防止预览后新增字幕遗留或新转共用旁车被误动
                parent_dir = video_src.parent
                cached_dir = dir_comp_cache.get(parent_dir)
                if cached_dir is None:
                    try:
                        _, _, live_map = _scan_dir_files(parent_dir, inbox_root)
                        cached_dir = (live_map, "")
                    except (OSError, ValueError) as exc:
                        cached_dir = (None, f"复核目录旁车失败：{exc}")
                    dir_comp_cache[parent_dir] = cached_dir
                live_map, live_dir_err = cached_dir
                if live_dir_err or live_map is None:
                    skipped_groups += 1
                    msg = f"{rel_path}: {live_dir_err or '复核目录旁车失败'}"
                    verify_errors.append(msg)
                    group_records.append({"item_id": iid, "status": "needs_review", "reason": msg})
                    continue
                live_entry = live_map.get(rel_path)
                expected_excl = {str(cp_entry.get("rel_path") or "") for cp_entry in (entry.get("companions") or []) if cp_entry.get("rel_path")}
                expected_shared = {str(x) for x in (entry.get("shared_companions") or []) if x}
                if (
                    live_entry is None
                    or set(live_entry[0]) != expected_excl
                    or set(live_entry[1]) != expected_shared
                ):
                    skipped_groups += 1
                    msg = f"{rel_path}: 配套文件自预览后已变化（新增或转为共用），已整组暂缓，请刷新后重新预览"
                    verify_errors.append(msg)
                    group_records.append({"item_id": iid, "status": "needs_review", "reason": msg})
                    continue

                comp_tuples: List[Tuple[Path, Path, int, int]] = []
                comp_err = ""
                for cp_entry in (entry.get("companions") or []):
                    cp_rel = str(cp_entry.get("rel_path") or "")
                    cp_dst_rel = str(cp_entry.get("dst_rel") or "").replace("\\", "/").strip("/")
                    try:
                        cp_src = resolve_inbox_item_file(lib_root, {"rel_path": cp_rel})
                        cp_st = cp_src.stat(follow_symlinks=False)
                    except (OSError, ValueError) as exc:
                        comp_err = f"配套文件不可用（{cp_rel}）: {exc}"
                        break
                    if (
                        str(cp_st.st_dev) != str(cp_entry.get("dev") or "")
                        or str(cp_st.st_ino) != str(cp_entry.get("ino") or "")
                        or int(cp_st.st_size) != int(cp_entry.get("size") or 0)
                        or int(cp_st.st_mtime_ns) != int(cp_entry.get("mtime_ns") or 0)
                    ):
                        comp_err = f"配套文件身份变化（{cp_rel}），已整组跳过"
                        break
                    cp_dst = lib_root / cp_dst_rel
                    if not cp_dst.parent.resolve().is_relative_to(lib_root):
                        comp_err = f"配套目标路径越界（{cp_dst_rel}）"
                        break
                    comp_tuples.append((cp_src, cp_dst, int(cp_st.st_size), int(cp_st.st_mtime_ns)))

                if comp_err:
                    skipped_groups += 1
                    verify_errors.append(f"{rel_path}: {comp_err}")
                    group_records.append({"item_id": iid, "status": "needs_review", "reason": comp_err})
                    continue

                group_dsts = [video_dst, *(d for _, d, _, _ in comp_tuples)]
                if any(d in reserved_dsts or os.path.lexists(d) for d in group_dsts):
                    skipped_groups += 1
                    msg = f"{rel_path}: 执行前目标出现同名文件，已整组跳过"
                    verify_errors.append(msg)
                    group_records.append({"item_id": iid, "status": "skipped", "reason": msg})
                    continue

                reserved_dsts.update(group_dsts)
                src_hint = entry.get("source_hint") if isinstance(entry.get("source_hint"), dict) else {}
                reason = str(entry.get("reason") or "待整理工作台人工归档")
                detected_code = str(entry.get("detected_code") or "")
                g_key = str(video_src)
                plans.append(MovePlan(
                    src=video_src,
                    dst=video_dst,
                    category=category,
                    reason=reason,
                    detected_code=detected_code,
                    status="PLANNED",
                    size=int(v_st.st_size),
                    mtime_ns=int(v_st.st_mtime_ns),
                    video_group=g_key,
                    manual_override=True,
                    source_origin="inbox",
                    source_hint=src_hint,
                ))
                for cp_src, cp_dst, cp_size, cp_mtime in comp_tuples:
                    plans.append(MovePlan(
                        src=cp_src,
                        dst=cp_dst,
                        category=category,
                        reason="随主视频整组移动",
                        detected_code=detected_code,
                        status="PLANNED",
                        size=cp_size,
                        mtime_ns=cp_mtime,
                        video_group=g_key,
                        manual_override=True,
                        source_origin="inbox",
                        source_hint=src_hint,
                    ))
                group_records.append({
                    "item_id": iid,
                    "src": str(video_src),
                    "dst": str(video_dst),
                    "dst_rel": dst_rel,
                    "status": "pending",
                })

            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            undo_path = self.data_dir / f"undo_log_codes_{ts}.csv"
            progress.stage = "移动待整理文件"
            moved = 0
            failed = 0
            exec_errors: List[str] = []
            if plans:
                moved, failed, exec_errors, _ = execute_plans(
                    plans,
                    undo_path,
                    cleanup_empty_subdirs=False,
                    protected_roots=[lib_root / INBOX],
                    progress=progress,
                    file_index=self.file_index,
                    task_store=self.task_store,
                    task_id=task_id,
                    batch_origin="inbox",
                )
            stopped_early = progress.is_cancelled()

            moved_item_ids: List[str] = []
            succeeded_groups = 0
            failed_groups = 0
            for gr in group_records:
                if gr["status"] != "pending":
                    continue
                src_p = Path(gr["src"])
                dst_p = Path(gr["dst"])
                if not src_p.exists() and dst_p.exists():
                    gr["status"] = "succeeded"
                    moved_item_ids.append(str(gr["item_id"]))
                    succeeded_groups += 1
                elif stopped_early and src_p.exists():
                    gr["status"] = "skipped"
                    gr["reason"] = "已按取消请求安全停止，保留在原位置"
                    skipped_groups += 1
                else:
                    gr["status"] = "failed"
                    failed_groups += 1

            # 从待整理快照、当前草稿和草稿撤销历史中移除已移出条目，防止同名新文件被撤销误选中
            if moved_item_ids:
                moved_set = set(moved_item_ids)
                self.task_store.remove_inbox_items(moved_item_ids)
                _, _, _, remaining_items = self.task_store.load_inbox_snapshot()
                _prune_stale_inbox_draft(self.task_store, moved_set, remaining_items)
            # 本批完成移动后重置目标确认标记，避免下一批静默沿用上一批去向
            if moved > 0:
                cur_draft = self.task_store.get_inbox_draft()
                next_tc = dict(cur_draft.get("target_choice") or {})
                next_tc["confirmed"] = False
                cur_draft["target_choice"] = next_tc
                self.task_store.save_inbox_draft(cur_draft)

            library_refreshed = False
            library_needs_rescan = False
            if moved > 0:
                dst_paths = [
                    Path(str(gr["dst"]))
                    for gr in group_records
                    if gr.get("status") == "succeeded" and gr.get("dst")
                ]
                library_refreshed, library_needs_rescan = self._refresh_library_paths(lib_root, dst_paths)
            self.task_store.mark_stale(["organize", "cleanup:duplicate", "clean-tags", "maintenance", "inbox", "library"])
            all_errors = verify_errors + exec_errors
            resp: Dict[str, Any] = {
                "mode": "EXECUTE",
                "preview_id": preview_id,
                "origin": "inbox",
                "moved": moved,
                "failed": failed,
                "succeeded_groups": succeeded_groups,
                "skipped_groups": skipped_groups,
                "failed_groups": failed_groups,
                "planned": len(plans),
                "undo_log": str(undo_path) if moved > 0 else "",
                "undo_log_name": undo_path.name if moved > 0 else "",
                "fast_moves": progress.fast_moves,
                "copy_moves": progress.copy_moves,
                "archived_bytes": progress.archived_bytes,
                "copied_bytes": progress.copied_bytes,
                "library_refreshed": library_refreshed,
                "library_needs_rescan": library_needs_rescan,
                "errors": all_errors[:50],
                "groups": group_records[:300],
            }
            if stopped_early:
                resp["stopped_early"] = True
                resp["unprocessed"] = max(0, len(group_records) - succeeded_groups - failed_groups)

            final_status = "cancelled" if stopped_early else "completed"
            self.task_store.update_inbox_execution(
                preview_id,
                status=final_status,
                undo_log_name=undo_path.name if moved > 0 else "",
                result=resp,
            )
            self.record_log(
                f"[待整理执行] 成功 {succeeded_groups} 组（{moved} 个文件），跳过 {skipped_groups} 组，失败 {failed_groups} 组"
                + ("（已按请求提前停止）" if stopped_early else "")
            )
            return resp
        except Exception:
            self.task_store.update_inbox_execution(preview_id, status="failed")
            raise

    def get_inbox_item_video_path(self, item_id: str) -> Path:
        target_dir = self._require_library_root()
        item = self.task_store.get_inbox_item(item_id)
        if item is None:
            raise ValueError("待整理条目不存在或清单已更新")
        return resolve_inbox_item_file(target_dir, item)

    def get_inbox_item_thumbnail(self, item_id: str, slot: int = 0) -> Optional[Tuple[bytes, str]]:
        target_dir = self._require_library_root()
        item = self.task_store.get_inbox_item(item_id)
        if item is None:
            return None
        file_path = resolve_inbox_item_file(target_dir, item)
        st = file_path.stat(follow_symlinks=False)
        return extract_inbox_thumbnail(
            file_path,
            self.data_dir / "inbox_thumbs",
            dev=str(st.st_dev),
            ino=str(st.st_ino),
            size=int(st.st_size),
            mtime_ns=int(st.st_mtime_ns),
            slot=slot,
        )

    # ==================== 库内整理工作台（P0-A 只读复查） ====================

    @staticmethod
    def _decision_matches_item(item: Dict[str, Any], rec: Optional[Dict[str, Any]]) -> bool:
        if not isinstance(rec, dict):
            return False
        dec = str(rec.get("decision") or "").strip()
        note = str(rec.get("note") or "").strip()
        if not dec and not note:
            return False
        rec_dev = str(rec.get("dev") or "")
        rec_ino = str(rec.get("ino") or "")
        rec_size = int(rec.get("size") or 0)
        rec_mtime = int(rec.get("mtime_ns") or 0)
        if not (rec_dev or rec_ino or rec_size or rec_mtime):
            return True
        return (
            rec_dev == str(item.get("dev") or "")
            and rec_ino == str(item.get("ino") or "")
            and rec_size == int(item.get("size") or 0)
            and rec_mtime == int(item.get("mtime_ns") or 0)
        )

    def _attach_library_decisions(
        self,
        items: List[Dict[str, Any]],
        decisions: Dict[str, Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for it in items:
            iid = str(it.get("item_id") or "")
            rec = decisions.get(iid) if decisions else None
            if self._decision_matches_item(it, rec):
                copy = dict(it)
                copy["review_decision"] = str(rec.get("decision") or "")
                copy["review_note"] = str(rec.get("note") or "")
                out.append(copy)
            elif it.get("review_decision") or it.get("review_note"):
                copy = dict(it)
                copy["review_decision"] = ""
                copy["review_note"] = ""
                out.append(copy)
            else:
                out.append(it)
        return out

    @staticmethod
    def _decorate_library_draft(draft: Dict[str, Any]) -> Dict[str, Any]:
        safe = {k: v for k, v in draft.items() if k != "history"}
        tc = safe.get("target_choice") if isinstance(safe.get("target_choice"), dict) else {}
        cat = str(tc.get("category") or "").strip()
        confirmed = bool(tc.get("confirmed", False)) and bool(cat)
        safe["target_choice"] = {
            "category": cat,
            "mode": str(tc.get("mode") or "keep_collection").strip() or "keep_collection",
            "source": str(tc.get("source") or "").strip(),
            "subcategory": str(tc.get("subcategory") or "").strip(),
            "folder_name": str(tc.get("folder_name") or "").strip(),
            "confirmed": confirmed,
        }
        safe["needs_target_confirm"] = not confirmed
        safe["can_undo"] = bool(draft.get("history"))
        return safe

    @staticmethod
    def _clean_library_choice(
        raw_choice: Any,
        fallback: Dict[str, Any],
        *,
        explicit: bool = False,
        allow_empty_category: bool = True,
    ) -> Dict[str, Any]:
        if not isinstance(raw_choice, dict):
            cat = str(fallback.get("category") or "").strip()
            if cat and cat not in LIBRARY_CATEGORIES:
                cat = ""
            if not cat and not allow_empty_category:
                raise ValueError("单片覆盖必须指定有效的目标大类")
            cleaned = {
                "category": cat,
                "mode": str(fallback.get("mode") or "keep_collection").strip() or "keep_collection",
                "source": str(fallback.get("source") or "").strip()[:64],
                "subcategory": str(fallback.get("subcategory") or "").strip(),
                "folder_name": str(fallback.get("folder_name") or "").strip()[:96],
            }
            if allow_empty_category:
                cleaned["confirmed"] = bool(fallback.get("confirmed", False)) and bool(cat)
            else:
                fb_mc = str(fallback.get("manual_code") or "").strip()[:40]
                if fb_mc and not ("\x00" in fb_mc or "/" in fb_mc or "\\" in fb_mc or ".." in fb_mc or ":" in fb_mc):
                    cleaned["manual_code"] = fb_mc
                if fallback.get("confirm_no_code") is True:
                    cleaned["confirm_no_code"] = True
            return cleaned
        if "category" in raw_choice:
            cat = str(raw_choice.get("category") or "").strip()
        else:
            cat = str(fallback.get("category") or "").strip()
        if cat:
            if cat not in LIBRARY_CATEGORIES:
                raise ValueError(f"不支持的库内目标大类: {cat}")
        elif not allow_empty_category:
            raise ValueError("单片覆盖必须指定有效的目标大类")
        mode = str(raw_choice.get("mode") or fallback.get("mode") or "keep_collection").strip()
        if mode not in VALID_TARGET_MODES:
            raise ValueError(f"不支持的归档模式: {mode}")
        sub = str(raw_choice.get("subcategory") or "").strip()
        if sub and sub not in VALID_ANIME_SUBCATEGORIES:
            raise ValueError(f"不支持的动漫/3D 子类: {sub}")
        for text_key in ("source", "folder_name"):
            val = str(raw_choice.get(text_key) or "").strip()
            if "\x00" in val or val.startswith(("/", "\\")) or "\\" in val or ".." in val or ":" in val:
                raise ValueError(f"{text_key} 不能包含绝对路径或越界字符")
        cleaned = {
            "category": cat,
            "mode": mode,
            "source": str(raw_choice.get("source") or "").strip()[:64],
            "subcategory": sub,
            "folder_name": str(raw_choice.get("folder_name") or "").strip()[:96],
        }
        if allow_empty_category:
            if "confirmed" in raw_choice:
                if not isinstance(raw_choice["confirmed"], bool):
                    raise ValueError("confirmed 应为布尔值")
                cleaned["confirmed"] = bool(raw_choice["confirmed"]) and bool(cat)
            elif explicit:
                cleaned["confirmed"] = bool(cat)
            else:
                cleaned["confirmed"] = bool(fallback.get("confirmed", False)) and bool(cat)
        else:
            # 仅单片覆盖允许携带人工番号/确认无番号归入 01 的标记，避免批量草稿绕过拦截
            if "manual_code" in raw_choice:
                mc = str(raw_choice.get("manual_code") or "").strip()[:40]
                if "\x00" in mc or "/" in mc or "\\" in mc or ".." in mc or ":" in mc:
                    raise ValueError("manual_code 包含非法字符")
                if mc:
                    cleaned["manual_code"] = mc
            if "confirm_no_code" in raw_choice:
                if not isinstance(raw_choice["confirm_no_code"], bool):
                    raise ValueError("confirm_no_code 应为布尔值")
                if raw_choice["confirm_no_code"]:
                    cleaned["confirm_no_code"] = True
        return cleaned

    @staticmethod
    def _validate_library_filters(
        *,
        view: str = "dir",
        category: str = "",
        dir_filter: str = "",
        batch_filter: str = "",
        review_status: str = "",
    ) -> Tuple[str, str, str, str, str]:
        safe_view = str(view or "dir").strip()
        if safe_view not in LIBRARY_VALID_VIEWS:
            raise ValueError(f"不支持的库内分组视图: {safe_view}")
        safe_cat = str(category or "").strip()
        if safe_cat == "all":
            safe_cat = ""
        if safe_cat and safe_cat not in LIBRARY_CATEGORIES:
            raise ValueError(f"不支持的库内大类筛选: {safe_cat}")
        raw_dir = str(dir_filter or "").strip()
        safe_dir = "" if raw_dir in ("", "all") else raw_dir
        raw_batch = str(batch_filter or "").strip()
        safe_batch = "" if raw_batch in ("", "all") else raw_batch
        safe_review = str(review_status or "").strip()
        if safe_review not in LIBRARY_VALID_REVIEW_STATUSES:
            raise ValueError(f"不支持的复查状态筛选: {safe_review}")
        return safe_view, safe_cat, safe_dir, safe_batch, safe_review

    def scan_library(
        self,
        body: Dict[str, Any],
        progress: ScanProgress | None = None,
        *,
        task_id: str = "",
    ) -> Dict[str, Any]:
        del task_id
        progress = progress or ScanProgress()
        target_dir = self._require_library_root()
        force_full = bool((body or {}).get("force_full", False))

        def _on_progress(info: Any = None, **kwargs: Any) -> None:
            data = info if isinstance(info, dict) else kwargs
            if isinstance(info, str) and "stage" not in data:
                progress.stage = info
            if "stage" in data and data["stage"] is not None:
                progress.stage = str(data["stage"])
            if "directories" in data and data["directories"] is not None:
                progress.directories = int(data["directories"])
            if "files" in data and data["files"] is not None:
                progress.files = int(data["files"])
            if "cache_hits" in data and data["cache_hits"] is not None:
                progress.cache_hits = int(data["cache_hits"])
            progress.bytes_read = 0

        res = run_library_scan(
            target_dir,
            self.data_dir,
            self.task_store,
            force_full=force_full,
            cancel_check=progress.is_cancelled,
            progress_cb=_on_progress,
        )
        progress.bytes_read = 0
        if res.get("cancelled"):
            raise ScanCancelled()
        stats = dict(res.get("stats") or {})
        batch_count = int(res.get("batch_count") or 0)
        self.record_log(
            f"[库内整理扫描] 共 {stats.get('total_videos', 0)} 部视频，"
            f"历史批次 {batch_count} 个（版本 {res.get('version', 0)}）"
        )
        return {
            "cancelled": False,
            "version": int(res.get("version") or 0),
            "stats": stats,
            "batch_count": batch_count,
            "total": int(stats.get("total_videos") or 0),
            "read_only": True,
        }

    def get_library_batches(self) -> Dict[str, Any]:
        version, updated_at, _, _ = self.task_store.load_library_snapshot()
        batches = list(self.task_store.load_library_batch_summaries() or [])
        return {
            "version": int(version or 0),
            "updated_at": float(updated_at or 0.0),
            "batches": batches,
            "total": len(batches),
            "read_only": True,
        }

    def get_library_groups(
        self,
        *,
        view: str = "dir",
        category: str = "",
        dir_filter: str = "",
        batch_filter: str = "",
        review_status: str = "",
        code_status: str = "",
        manual: str = "",
        preset: str = "",
        sample_seed: int = 0,
        offset: int = 0,
        limit: int = 50,
    ) -> Dict[str, Any]:
        safe_view, safe_cat, safe_dir, safe_batch, safe_review = self._validate_library_filters(
            view=view,
            category=category,
            dir_filter=dir_filter,
            batch_filter=batch_filter,
            review_status=review_status,
        )
        version, updated_at, stats, raw_items = self.task_store.load_library_snapshot()
        batches = list(self.task_store.load_library_batch_summaries() or [])
        draft = self.task_store.get_library_draft()
        safe_draft = self._decorate_library_draft(draft)
        decisions = self.task_store.get_library_review_decisions()
        items = self._attach_library_decisions(raw_items, decisions)
        payload = build_library_groups_payload(
            items,
            safe_draft,
            batches,
            version=version,
            updated_at=updated_at,
            stats=stats,
            view=safe_view,
            category=safe_cat,
            dir_filter=safe_dir,
            batch_filter=safe_batch,
            review_status=safe_review,
            code_status=str(code_status or "").strip(),
            manual=str(manual or "").strip(),
            preset=str(preset or "").strip(),
            sample_seed=max(0, int(sample_seed or 0)),
            offset=max(0, int(offset or 0)),
            limit=max(1, min(int(limit or 50), 500)),
        )
        if isinstance(payload.get("draft"), dict):
            payload["draft"]["can_undo"] = bool(safe_draft.get("can_undo"))
            payload["draft"]["needs_target_confirm"] = bool(safe_draft.get("needs_target_confirm"))
        return payload

    def get_library_items(
        self,
        *,
        view: str = "dir",
        category: str = "",
        dir_filter: str = "",
        batch_filter: str = "",
        review_status: str = "",
        code_status: str = "",
        manual: str = "",
        preset: str = "",
        group_key: str = "",
        offset: int = 0,
        limit: int = 50,
    ) -> Dict[str, Any]:
        safe_view, safe_cat, safe_dir, safe_batch, safe_review = self._validate_library_filters(
            view=view,
            category=category,
            dir_filter=dir_filter,
            batch_filter=batch_filter,
            review_status=review_status,
        )
        version, _, _, raw_items = self.task_store.load_library_snapshot()
        draft = self.task_store.get_library_draft()
        decisions = self.task_store.get_library_review_decisions()
        items = self._attach_library_decisions(raw_items, decisions)
        selected_set = {str(x) for x in (draft.get("selected_items") or []) if x}
        excluded_set = {str(x) for x in (draft.get("excluded_items") or []) if x}
        item_overrides = dict(draft.get("item_overrides") or {})

        filtered = filter_library_items(
            items,
            category=safe_cat,
            dir_filter=safe_dir,
            batch_filter=safe_batch,
            review_status=safe_review,
            code_status=str(code_status or "").strip(),
            manual=str(manual or "").strip(),
            preset=str(preset or "").strip(),
            selected_items=selected_set,
            excluded_items=excluded_set,
        )
        target_group_key = str(group_key or "").strip()
        matched: List[Dict[str, Any]] = []
        for it in filtered:
            iid = str(it["item_id"])
            g_key, g_label, _ = group_key_for_library_item(it, safe_view)
            if target_group_key and g_key != target_group_key:
                continue
            enriched = dict(it)
            dec = str(it.get("review_decision") or "")
            enriched["group_key"] = g_key
            enriched["group_label"] = g_label
            enriched["selected"] = iid in selected_set and iid not in excluded_set and dec not in ("keep", "defer")
            enriched["excluded"] = iid in excluded_set
            enriched["override"] = item_overrides.get(iid)
            enriched["review_decision"] = dec
            enriched["review_note"] = str(it.get("review_note") or "")
            matched.append(enriched)

        safe_offset = max(0, int(offset or 0))
        safe_limit = max(1, min(int(limit or 50), 500))
        total = len(matched)
        page = matched[safe_offset : safe_offset + safe_limit]
        return {
            "version": int(version or 0),
            "total": total,
            "offset": safe_offset,
            "limit": safe_limit,
            "items": page,
            "read_only": True,
        }

    def save_library_draft(self, body: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("草稿请求体应为 JSON 对象")
        current = self.task_store.get_library_draft()
        history = list(current.get("history") or [])
        version, _, _, raw_items = self.task_store.load_library_snapshot()
        decisions = self.task_store.get_library_review_decisions()
        items = self._attach_library_decisions(raw_items, decisions)
        items_by_id = {str(it["item_id"]): it for it in items}
        valid_ids = set(items_by_id.keys())

        if body.get("version") is not None:
            raw_ver = body.get("version")
            if isinstance(raw_ver, bool):
                raise ValueError("清单版本号无效")
            try:
                req_ver = int(raw_ver)
            except (TypeError, ValueError) as exc:
                raise ValueError("清单版本号无效") from exc
            if req_ver > 0 and version > 0 and req_ver != version:
                raise PreviewChanged("库内清单已更新，请刷新后重新选择")

        expected_rev: Optional[int] = None
        if body.get("revision") is not None:
            raw_rev = body.get("revision")
            if isinstance(raw_rev, bool):
                raise ValueError("草稿修订号无效")
            try:
                req_rev = int(raw_rev)
            except (TypeError, ValueError) as exc:
                raise ValueError("草稿修订号无效") from exc
            cur_rev = int(current.get("revision") or 0)
            if req_rev < 0:
                raise ValueError("草稿修订号无效")
            # 包含 revision=0 在内的所有显式修订号均严格校验，并传入事务内做原子比较
            if req_rev != cur_rev:
                raise PreviewChanged("草稿已被其他操作更新，请刷新后重试")
            expected_rev = req_rev

        held_ids = {
            str(it["item_id"])
            for it in items
            if str(it.get("review_decision") or "") in ("keep", "defer")
        }

        def _sync_library_groups(
            candidate_keys: List[str],
            sel_items: Set[str],
            excl_items: Set[str],
        ) -> List[str]:
            if not valid_ids:
                return list(dict.fromkeys(candidate_keys))
            kept: List[str] = []
            for gk in dict.fromkeys(candidate_keys):
                full_ids = resolve_library_group_item_ids(items, gk) - excl_items - held_ids
                if full_ids and full_ids.issubset(sel_items):
                    kept.append(gk)
            return kept

        action = str(body.get("action") or "").strip()
        if action == "undo":
            if not history:
                safe = self._decorate_library_draft(current)
                safe["can_undo"] = False
                return {"ok": True, "undone": False, "draft": safe, "read_only": True}
            prev = history.pop()
            # 撤销恢复历史草稿时同样过滤已暂缓/确认保留项及已排除项，防止隐藏选区复活
            prev_excl = {str(x) for x in (prev.get("excluded_items") or []) if x and (not valid_ids or str(x) in valid_ids)}
            prev_sel = {
                str(x) for x in (prev.get("selected_items") or [])
                if x and (not valid_ids or str(x) in valid_ids)
            } - prev_excl - held_ids
            prev_groups = [str(g) for g in (prev.get("selected_groups") or []) if isinstance(g, str) and g]
            prev["selected_items"] = sorted(prev_sel)
            prev["excluded_items"] = sorted(prev_excl)
            prev["selected_groups"] = _sync_library_groups(prev_groups, prev_sel, prev_excl)
            prev["history"] = history
            try:
                saved = self.task_store.save_library_draft(prev, expected_revision=expected_rev)
            except ValueError as exc:
                if "已被其他操作更新" in str(exc):
                    raise PreviewChanged(str(exc)) from exc
                raise
            safe = self._decorate_library_draft(saved)
            safe["can_undo"] = bool(history)
            return {"ok": True, "undone": True, "draft": safe, "read_only": True}

        if action == "set_decision":
            raw_ids = body.get("item_ids")
            if not isinstance(raw_ids, (list, set, tuple)):
                raise ValueError("item_ids 应为列表")
            unique_ids = list(dict.fromkeys(str(x).strip() for x in raw_ids if str(x).strip()))
            if not unique_ids:
                raise ValueError("缺少需要更新复查决定的条目")
            decision = str(body.get("decision") or "").strip()
            if decision not in ("", "keep", "defer"):
                raise ValueError(f"不支持的复查决定: {decision}")
            note_provided = "note" in body
            provided_note = str(body.get("note") or "").strip()[:200] if note_provided else ""
            missing = [iid for iid in unique_ids if iid not in items_by_id]
            if missing:
                raise ValueError(f"库内条目不存在或清单已更新: {missing[0]}")
            for iid in unique_ids:
                it = items_by_id[iid]
                eff_note = provided_note if note_provided else str(it.get("review_note") or "")
                self.task_store.set_library_review_decision(
                    iid,
                    decision,
                    dev=str(it.get("dev") or ""),
                    ino=str(it.get("ino") or ""),
                    size=int(it.get("size") or 0),
                    mtime_ns=int(it.get("mtime_ns") or 0),
                    note=eff_note,
                )
            draft_out = current
            if decision in ("keep", "defer"):
                held_ids |= set(unique_ids)
                cur_sel = {str(x) for x in (current.get("selected_items") or []) if x}
                cur_excl = {str(x) for x in (current.get("excluded_items") or []) if x}
                cur_groups = [str(g) for g in (current.get("selected_groups") or []) if isinstance(g, str) and g]
                next_sel = cur_sel - held_ids
                if next_sel != cur_sel:
                    snap_prev = {k: v for k, v in current.items() if k != "history"}
                    history.append(snap_prev)
                    if len(history) > 20:
                        history = history[-20:]
                    new_draft = {
                        "version": int(body.get("version") or version or 0),
                        "selected_groups": _sync_library_groups(cur_groups, next_sel, cur_excl),
                        "selected_items": sorted(next_sel),
                        "excluded_items": sorted(cur_excl),
                        "item_overrides": dict(current.get("item_overrides") or {}),
                        "target_choice": self._clean_library_choice(
                            current.get("target_choice"),
                            {},
                            explicit=False,
                            allow_empty_category=True,
                        ),
                        "history": history,
                    }
                    try:
                        draft_out = self.task_store.save_library_draft(new_draft, expected_revision=expected_rev)
                    except ValueError as exc:
                        if "已被其他操作更新" in str(exc):
                            raise PreviewChanged(str(exc)) from exc
                        raise
            return {
                "ok": True,
                "decision": decision,
                "updated_count": len(unique_ids),
                "item_ids": unique_ids,
                "draft": self._decorate_library_draft(draft_out),
                "read_only": True,
            }

        _, safe_cat, safe_dir, safe_batch, safe_review = self._validate_library_filters(
            view="dir",
            category=str(body.get("category") or ""),
            dir_filter=str(body.get("dir_filter") or body.get("dir") or ""),
            batch_filter=str(body.get("batch_filter") or body.get("batch") or ""),
            review_status=str(body.get("review_status") or ""),
        )
        code_status = str(body.get("code_status") or "").strip()
        manual = str(body.get("manual") or "").strip()
        preset = str(body.get("preset") or "").strip()

        prev_selected_items = {
            str(x) for x in (current.get("selected_items") or []) if x and (not valid_ids or str(x) in valid_ids)
        }
        prev_selected_groups = [str(g) for g in (current.get("selected_groups") or []) if isinstance(g, str) and g]
        next_excluded_set = {
            str(x) for x in (current.get("excluded_items") or []) if x and (not valid_ids or str(x) in valid_ids)
        }
        next_selected_items = set(prev_selected_items)
        next_selected_groups = list(dict.fromkeys(prev_selected_groups))
        clean_overrides: Dict[str, Any] = dict(current.get("item_overrides") or {})
        if valid_ids:
            clean_overrides = {str(k): v for k, v in clean_overrides.items() if str(k) in valid_ids}
        next_choice = self._clean_library_choice(
            current.get("target_choice"),
            {},
            explicit=False,
            allow_empty_category=True,
        )

        def _strict_selected_flag() -> bool:
            if "selected" not in body:
                return True
            if not isinstance(body["selected"], bool):
                raise ValueError("selected 应为布尔值")
            return bool(body["selected"])

        if action == "select_group":
            target_group_key = str(body.get("group_key") or "").strip()
            if not target_group_key:
                raise ValueError("缺少 group_key")
            want_selected = _strict_selected_flag()
            matched_ids = resolve_library_group_item_ids(
                items,
                target_group_key,
                category=safe_cat,
                dir_filter=safe_dir,
                batch_filter=safe_batch,
                review_status=safe_review,
                code_status=code_status,
                manual=manual,
                preset=preset,
                selected_items=prev_selected_items,
                excluded_items=next_excluded_set,
            )
            if want_selected:
                next_selected_items -= (matched_ids & (next_excluded_set | held_ids))
                next_selected_items |= (matched_ids - next_excluded_set - held_ids)
                candidate_groups = [*next_selected_groups, target_group_key]
            else:
                next_selected_items -= matched_ids
                candidate_groups = [g for g in next_selected_groups if g != target_group_key]
            next_selected_groups = _sync_library_groups(candidate_groups, next_selected_items, next_excluded_set)
        elif action == "select_page":
            raw_ids = body.get("item_ids")
            if not isinstance(raw_ids, (list, set, tuple)):
                raise ValueError("item_ids 应为列表")
            page_ids = {
                str(x) for x in raw_ids if x and (not valid_ids or str(x) in valid_ids)
            }
            want_selected = _strict_selected_flag()
            if want_selected:
                selectable_page = page_ids - held_ids
                next_selected_items |= selectable_page
                next_excluded_set -= selectable_page
            else:
                next_selected_items -= page_ids
            next_selected_groups = _sync_library_groups(next_selected_groups, next_selected_items, next_excluded_set)
        elif action == "select_filtered":
            want_selected = _strict_selected_flag()
            matched = filter_library_items(
                items,
                category=safe_cat,
                dir_filter=safe_dir,
                batch_filter=safe_batch,
                review_status=safe_review,
                code_status=code_status,
                manual=manual,
                preset=preset,
                selected_items=prev_selected_items,
                excluded_items=next_excluded_set,
            )
            matched_ids = {str(it["item_id"]) for it in matched}
            if want_selected:
                next_selected_items -= (matched_ids & held_ids)
                next_selected_items |= (matched_ids - next_excluded_set - held_ids)
            else:
                next_selected_items -= matched_ids
            next_selected_groups = _sync_library_groups(next_selected_groups, next_selected_items, next_excluded_set)
        elif action == "clear_hidden_selection":
            matched = filter_library_items(
                items,
                category=safe_cat,
                dir_filter=safe_dir,
                batch_filter=safe_batch,
                review_status=safe_review,
                code_status=code_status,
                manual=manual,
                preset=preset,
                selected_items=prev_selected_items,
                excluded_items=next_excluded_set,
            )
            visible_ids = {str(it["item_id"]) for it in matched}
            next_selected_items = (prev_selected_items & visible_ids) - next_excluded_set - held_ids
            next_selected_groups = _sync_library_groups(next_selected_groups, next_selected_items, next_excluded_set)
        elif action == "clear_selection":
            next_selected_items = set()
            next_selected_groups = []
        elif action == "clear_target":
            next_choice = {
                "category": "",
                "mode": "keep_collection",
                "source": "",
                "subcategory": "",
                "folder_name": "",
                "confirmed": False,
            }
        elif action == "":
            if "selected_items" in body:
                if not isinstance(body["selected_items"], (list, set, tuple)):
                    raise ValueError("selected_items 应为列表")
                explicit_sel = {
                    str(x) for x in body["selected_items"] if x and (not valid_ids or str(x) in valid_ids)
                }
                newly_selected = explicit_sel - prev_selected_items - held_ids
                next_selected_items = explicit_sel - held_ids
                if "excluded_items" not in body:
                    next_excluded_set -= newly_selected
            if "excluded_items" in body:
                if not isinstance(body["excluded_items"], (list, set, tuple)):
                    raise ValueError("excluded_items 应为列表")
                next_excluded_set = {
                    str(x) for x in body["excluded_items"] if x and (not valid_ids or str(x) in valid_ids)
                }
                next_selected_items -= (next_excluded_set | held_ids)
            else:
                next_selected_items -= (next_excluded_set | held_ids)
            candidate_groups = (
                [str(g) for g in body["selected_groups"] if isinstance(g, str) and g]
                if "selected_groups" in body and isinstance(body.get("selected_groups"), (list, set, tuple))
                else next_selected_groups
            )
            next_selected_groups = _sync_library_groups(candidate_groups, next_selected_items, next_excluded_set)
            if "item_overrides" in body:
                overrides_in = body["item_overrides"]
                if not isinstance(overrides_in, dict):
                    raise ValueError("item_overrides 应为对象")
                updated_overrides: Dict[str, Any] = {}
                for iid, raw_ov in overrides_in.items():
                    if valid_ids and str(iid) not in valid_ids:
                        continue
                    if raw_ov is None:
                        continue
                    updated_overrides[str(iid)] = self._clean_library_choice(
                        raw_ov,
                        current.get("target_choice") or {},
                        explicit=True,
                        allow_empty_category=False,
                    )
                clean_overrides = updated_overrides
            if "target_choice" in body:
                if body["target_choice"] is None:
                    next_choice = {
                        "category": "",
                        "mode": "keep_collection",
                        "source": "",
                        "subcategory": "",
                        "folder_name": "",
                        "confirmed": False,
                    }
                elif not isinstance(body["target_choice"], dict):
                    raise ValueError("target_choice 应为对象")
                else:
                    next_choice = self._clean_library_choice(
                        body["target_choice"],
                        current.get("target_choice") or {},
                        explicit=True,
                        allow_empty_category=True,
                    )
        else:
            raise ValueError(f"不支持的草稿操作: {action}")

        snap_prev = {k: v for k, v in current.items() if k != "history"}
        history.append(snap_prev)
        if len(history) > 20:
            history = history[-20:]
        new_draft = {
            "version": int(body.get("version") or version or 0),
            "selected_groups": next_selected_groups,
            "selected_items": sorted(next_selected_items),
            "excluded_items": sorted(next_excluded_set),
            "item_overrides": clean_overrides,
            "target_choice": next_choice,
            "history": history,
        }
        try:
            saved = self.task_store.save_library_draft(new_draft, expected_revision=expected_rev)
        except ValueError as exc:
            if "已被其他操作更新" in str(exc):
                raise PreviewChanged(str(exc)) from exc
            raise
        return {"ok": True, "draft": self._decorate_library_draft(saved), "read_only": True}

    @staticmethod
    def _safe_library_dst(lib_root: Path, dst_rel: str, expected_cat: str) -> Optional[Path]:
        raw_text = str(dst_rel or "").replace("\\", "/")
        if not raw_text or "\x00" in raw_text or raw_text.startswith("/"):
            return None
        if len(raw_text) >= 2 and raw_text[1] == ":" and raw_text[0].isalpha():
            return None
        rel_text = raw_text.rstrip("/")
        if not rel_text:
            return None
        parts = tuple(p for p in rel_text.split("/") if p != "")
        if len(parts) < 2:
            return None
        ignored = {"@eadir", ".peach-tidy-trash", "$recycle.bin", "system volume information"}
        if any(p in (".", "..") or p.startswith(".") or p.lower() in ignored for p in parts):
            return None
        if parts[0] not in LIBRARY_CATEGORIES or parts[0] != expected_cat:
            return None
        cur = lib_root
        for seg in parts:
            cur = cur / seg
            try:
                if cur.is_symlink():
                    return None
            except OSError:
                return None
        cat_root = (lib_root / expected_cat).resolve()
        cand = lib_root.joinpath(*parts)
        try:
            parent_res = cand.parent.resolve()
            cand_res = cand.resolve()
        except OSError:
            return None
        if not parent_res.is_relative_to(cat_root) or not cand_res.is_relative_to(cat_root):
            return None
        if not cand_res.is_relative_to(lib_root):
            return None
        return cand

    def preview_library(self, body: Dict[str, Any]) -> Dict[str, Any]:
        target_dir = self._require_library_root()
        req = body if isinstance(body, dict) else {}
        raw_view = req.get("view", "dir")
        safe_view = "dir" if raw_view is None or str(raw_view).strip() == "" else str(raw_view).strip()
        if safe_view not in LIBRARY_VALID_VIEWS:
            raise ValueError(f"不支持的库内分组视图: {safe_view}")
        raw_policy = req.get("conflict_policy", "skip")
        safe_policy = (
            "skip"
            if raw_policy is None or str(raw_policy).strip() == ""
            else str(raw_policy).strip().lower()
        )
        if safe_policy not in VALID_CONFLICT_POLICIES:
            raise ValueError(f"不支持的重名冲突策略: {safe_policy}")
        if "allow_conflicts" in req and not isinstance(req["allow_conflicts"], bool):
            raise ValueError("allow_conflicts 应为布尔值")
        if "exclude_copy" in req and not isinstance(req["exclude_copy"], bool):
            raise ValueError("exclude_copy 应为布尔值")
        allow_conflicts = bool(req.get("allow_conflicts", False))
        exclude_copy = bool(req.get("exclude_copy", False))

        version, _, _, raw_items = self.task_store.load_library_snapshot()
        decisions = self.task_store.get_library_review_decisions()
        items = self._attach_library_decisions(raw_items, decisions)
        draft = self.task_store.get_library_draft()
        draft_revision = int(draft.get("revision") or 0)

        if req.get("version") is not None:
            raw_ver = req.get("version")
            if isinstance(raw_ver, bool):
                raise ValueError("清单版本号无效")
            try:
                req_ver = int(raw_ver)
            except (TypeError, ValueError) as exc:
                raise ValueError("清单版本号无效") from exc
            if req_ver > 0 and version > 0 and req_ver != version:
                raise PreviewChanged("库内清单已更新，请刷新后重新预览")

        if req.get("revision") is not None:
            raw_rev = req.get("revision")
            if isinstance(raw_rev, bool):
                raise ValueError("草稿修订号无效")
            try:
                req_rev = int(raw_rev)
            except (TypeError, ValueError) as exc:
                raise ValueError("草稿修订号无效") from exc
            if req_rev < 0:
                raise ValueError("草稿修订号无效")
            if req_rev != draft_revision:
                raise PreviewChanged("草稿已被其他操作更新，请刷新后重新预览")

        items_by_id = {str(it["item_id"]): it for it in items if it.get("item_id")}
        selected_raw = {str(x) for x in (draft.get("selected_items") or []) if x}
        excluded_set = {str(x) for x in (draft.get("excluded_items") or []) if x}
        effective_selected = [
            iid
            for iid in sorted(selected_raw)
            if iid in items_by_id
            and iid not in excluded_set
            and str(items_by_id[iid].get("review_decision") or "") not in ("keep", "defer")
        ]
        if not effective_selected:
            raise ValueError("请先选择要调整的影片")

        item_overrides = draft.get("item_overrides") if isinstance(draft.get("item_overrides"), dict) else {}
        tc = draft.get("target_choice") if isinstance(draft.get("target_choice"), dict) else {}
        tc_cat = str(tc.get("category") or "").strip()
        tc_confirmed = bool(tc.get("confirmed", False)) and tc_cat in LIBRARY_CATEGORIES
        has_uncovered = False
        for iid in effective_selected:
            ov = item_overrides.get(iid)
            ov_cat = str(ov.get("category") or "").strip() if isinstance(ov, dict) else ""
            if not ov_cat or ov_cat not in LIBRARY_CATEGORIES:
                has_uncovered = True
                break
        if has_uncovered and not tc_confirmed:
            raise ValueError("请先确认本批整理去向后再生成预览")

        _, summary, locked_entries = build_library_move_plans(
            target_dir,
            items,
            draft,
            view=safe_view,
            conflict_policy=safe_policy,
            allow_conflicts=allow_conflicts,
            exclude_copy=exclude_copy,
        )
        all_preview_rows = summary.pop("_all_preview_rows", list(summary.get("items") or []))
        summary["version"] = int(version or 0)
        summary["draft_revision"] = draft_revision
        summary["needs_target_confirm"] = False
        summary["target_choice"] = {**tc, "category": tc_cat, "confirmed": tc_confirmed}
        options = {
            "view": safe_view,
            "conflict_policy": safe_policy,
            "allow_conflicts": allow_conflicts,
            "exclude_copy": exclude_copy,
            "draft_revision": draft_revision,
            "plan_digest": summary.get("plan_digest", ""),
        }
        self.task_store.save_library_preview_rows(summary["preview_id"], all_preview_rows)
        self.task_store.save_preview(
            slot="library",
            task_id="",
            preview_id=summary["preview_id"],
            scope_key=json.dumps(options, ensure_ascii=False, sort_keys=True),
            options=options,
            index_versions=self.file_index.get_root_versions(),
            rules_version="",
            summary=summary,
            items=locked_entries,
        )
        return summary

    def get_library_preview_items(
        self,
        preview_id: str,
        *,
        offset: int = 0,
        limit: int = 100,
        status_filter: str = "",
    ) -> Dict[str, Any]:
        safe_id = str(preview_id or "").strip()
        if not safe_id:
            raise ValueError("缺少预览 ID")
        res = self.task_store.get_library_preview_items(
            safe_id,
            offset=offset,
            limit=limit,
            status_filter=status_filter,
        )
        if not res.get("found"):
            raise ValueError("未找到对应预览明细，请重新生成预览")
        saved = self.task_store.get_preview("library")
        res["stale"] = bool(
            saved is None or saved.get("stale") or saved.get("preview_id") != safe_id
        )
        return res

    def execute_library(
        self,
        body: Dict[str, Any],
        progress: ScanProgress | None = None,
        *,
        task_id: str = "",
    ) -> Dict[str, Any]:
        progress = progress or ScanProgress()
        target_dir = self._require_library_root()
        lib_root = target_dir.resolve()
        req = body if isinstance(body, dict) else {}
        preview_id = str(req.get("preview_id") or "").strip()
        if not preview_id:
            raise ValueError("请先生成库内整理移动预览后再执行")

        existing_exec = self.task_store.get_library_execution(preview_id)
        if existing_exec is not None:
            if existing_exec.get("status") == "failed":
                return {
                    "already_executed": True,
                    "preview_id": preview_id,
                    "task_id": existing_exec.get("task_id", ""),
                    "status": "failed",
                    "error": "该预览上次执行异常中断，请先刷新并检查回滚记录后重新预览",
                }
            return {
                "already_executed": True,
                "reused": existing_exec.get("status") == "running",
                "preview_id": preview_id,
                "task_id": existing_exec.get("task_id", ""),
                "status": existing_exec.get("status", ""),
                "result": existing_exec.get("result"),
            }

        saved = self.task_store.get_preview("library", include_items=True)
        if saved is None or saved.get("stale") or saved.get("preview_id") != preview_id:
            raise PreviewChanged("库内整理预览已过期或发生变化，请重新预览")

        current_draft = self.task_store.get_library_draft()
        saved_rev = (saved.get("options") or {}).get("draft_revision")
        if saved_rev is None or int(current_draft.get("revision") or 0) != int(saved_rev):
            raise PreviewChanged("库内草稿已变更，请重新生成预览后再执行")

        locked_entries = list(saved.get("items") or [])
        if not locked_entries:
            raise ValueError("当前预览没有可执行的视频")

        cur_tc = current_draft.get("target_choice") if isinstance(current_draft.get("target_choice"), dict) else {}
        cur_tc_cat = str(cur_tc.get("category") or "").strip()
        cur_tc_confirmed = bool(cur_tc.get("confirmed", False)) and cur_tc_cat in LIBRARY_CATEGORIES
        cur_overrides = current_draft.get("item_overrides") if isinstance(current_draft.get("item_overrides"), dict) else {}
        cur_excluded = {str(x) for x in (current_draft.get("excluded_items") or []) if x}
        cur_selected = [str(x) for x in (current_draft.get("selected_items") or []) if x and str(x) not in cur_excluded]
        check_ids = list(
            dict.fromkeys([str(e.get("item_id") or "") for e in locked_entries if e.get("item_id")] + cur_selected)
        )
        has_uncovered = False
        for iid in check_ids:
            ov = cur_overrides.get(iid)
            ov_cat = str(ov.get("category") or "").strip() if isinstance(ov, dict) else ""
            if not ov_cat or ov_cat not in LIBRARY_CATEGORIES:
                has_uncovered = True
                break
        if has_uncovered and not cur_tc_confirmed:
            raise PreviewChanged("请先确认本批整理去向并重新生成预览后再执行")

        saved_summary = saved.get("summary") if isinstance(saved.get("summary"), dict) else {}
        if bool(saved_summary.get("requires_scope_confirm")) and req.get("confirm_scope") is not True:
            raise ValueError("跨批次或超过 100 部需要额外确认操作范围")

        claimed, race_exec = self.task_store.claim_library_execution(preview_id, task_id)
        if not claimed:
            return {
                "already_executed": True,
                "reused": bool(race_exec and race_exec.get("status") == "running"),
                "preview_id": preview_id,
                "task_id": race_exec.get("task_id", "") if race_exec else "",
                "status": race_exec.get("status", "") if race_exec else "",
                "result": race_exec.get("result") if race_exec else None,
            }

        try:
            plans: List[MovePlan] = []
            group_records: List[Dict[str, Any]] = []
            reserved_dsts: Set[Path] = set()
            dir_comp_cache: Dict[Path, Tuple[Optional[Dict[str, Tuple[List[str], List[str], Optional[Path]]]], str]] = {}
            skipped_groups = 0
            verify_errors: List[str] = []

            for entry in locked_entries:
                iid = str(entry.get("item_id") or "")
                rel_path = str(entry.get("rel_path") or "").replace("\\", "/")
                dst_rel = str(entry.get("dst_rel") or "")
                category = str(entry.get("category") or "")
                src_category = str(entry.get("src_category") or (rel_path.split("/", 1)[0] if "/" in rel_path else ""))
                if not iid or not rel_path or not dst_rel or category not in LIBRARY_CATEGORIES:
                    skipped_groups += 1
                    group_records.append({"item_id": iid, "status": "skipped", "reason": "锁定条目路径非法"})
                    continue
                try:
                    video_src = resolve_library_item_file(lib_root, entry)
                    v_st = video_src.stat(follow_symlinks=False)
                except (OSError, ValueError) as exc:
                    skipped_groups += 1
                    msg = f"{rel_path}: 源文件不可用或身份变化（{exc}）"
                    verify_errors.append(msg)
                    group_records.append({"item_id": iid, "status": "needs_review", "reason": msg})
                    continue

                video_dst = self._safe_library_dst(lib_root, dst_rel, category)
                if video_dst is None:
                    skipped_groups += 1
                    msg = f"{rel_path}: 目标路径非法或超出 01～03 范围"
                    verify_errors.append(msg)
                    group_records.append({"item_id": iid, "status": "needs_review", "reason": msg})
                    continue
                if video_dst.resolve() == video_src.resolve():
                    skipped_groups += 1
                    group_records.append({"item_id": iid, "status": "skipped", "reason": "目标与源位置相同"})
                    continue

                # 按父目录缓存复核实时专属/共用旁车集合，防止预览后新增或新转共用旁车被遗漏/误动
                parent_dir = video_src.parent
                cached_dir = dir_comp_cache.get(parent_dir)
                if cached_dir is None:
                    try:
                        _, _, live_map = _scan_dir_files(parent_dir, lib_root)
                        cached_dir = (live_map, "")
                    except (OSError, ValueError) as exc:
                        cached_dir = (None, f"复核目录旁车失败：{exc}")
                    dir_comp_cache[parent_dir] = cached_dir
                live_map, live_dir_err = cached_dir
                if live_dir_err or live_map is None:
                    skipped_groups += 1
                    msg = f"{rel_path}: {live_dir_err or '复核目录旁车失败'}"
                    verify_errors.append(msg)
                    group_records.append({"item_id": iid, "status": "needs_review", "reason": msg})
                    continue
                live_entry = live_map.get(rel_path)
                expected_excl = {
                    str(cp_entry.get("rel_path") or "").replace("\\", "/")
                    for cp_entry in (entry.get("companions") or [])
                    if cp_entry.get("rel_path")
                }
                expected_shared = {
                    str(x).replace("\\", "/") for x in (entry.get("shared_companions") or []) if x
                }
                if (
                    live_entry is None
                    or set(live_entry[0]) != expected_excl
                    or set(live_entry[1]) != expected_shared
                ):
                    skipped_groups += 1
                    msg = f"{rel_path}: 配套文件自预览后已变化（新增或转为共用），已整组暂缓，请刷新后重新预览"
                    verify_errors.append(msg)
                    group_records.append({"item_id": iid, "status": "needs_review", "reason": msg})
                    continue

                comp_tuples: List[Tuple[Path, Path, int, int]] = []
                comp_err = ""
                for cp_entry in (entry.get("companions") or []):
                    cp_rel = str(cp_entry.get("rel_path") or "").replace("\\", "/")
                    cp_dst_rel = str(cp_entry.get("dst_rel") or "")
                    cp_check = {
                        "rel_path": cp_rel,
                        "dev": cp_entry.get("dev"),
                        "ino": cp_entry.get("ino"),
                        "size": cp_entry.get("size"),
                        "mtime_ns": cp_entry.get("mtime_ns"),
                    }
                    try:
                        cp_src = resolve_library_item_file(lib_root, cp_check)
                        cp_st = cp_src.stat(follow_symlinks=False)
                    except (OSError, ValueError) as exc:
                        comp_err = f"配套文件不可用或身份变化（{cp_rel}）: {exc}"
                        break
                    cp_dst = self._safe_library_dst(lib_root, cp_dst_rel, category)
                    if cp_dst is None:
                        comp_err = f"配套目标路径非法或越界（{cp_dst_rel}）"
                        break
                    comp_tuples.append((cp_src, cp_dst, int(cp_st.st_size), int(cp_st.st_mtime_ns)))

                if comp_err:
                    skipped_groups += 1
                    verify_errors.append(f"{rel_path}: {comp_err}")
                    group_records.append({"item_id": iid, "status": "needs_review", "reason": comp_err})
                    continue

                group_dsts = [video_dst, *(d for _, d, _, _ in comp_tuples)]
                if any(d in reserved_dsts or os.path.lexists(d) for d in group_dsts):
                    skipped_groups += 1
                    msg = f"{rel_path}: 执行前目标出现同名文件，已整组跳过"
                    verify_errors.append(msg)
                    group_records.append({"item_id": iid, "status": "skipped", "reason": msg})
                    continue

                reserved_dsts.update(group_dsts)
                src_hint = entry.get("source_hint") if isinstance(entry.get("source_hint"), dict) else {}
                reason = str(entry.get("reason") or "库内整理工作台人工调整")
                detected_code = str(entry.get("detected_code") or "")
                g_key = str(video_src)
                plans.append(MovePlan(
                    src=video_src,
                    dst=video_dst,
                    category=category,
                    reason=reason,
                    detected_code=detected_code,
                    status="PLANNED",
                    size=int(v_st.st_size),
                    mtime_ns=int(v_st.st_mtime_ns),
                    video_group=g_key,
                    manual_override=True,
                    source_origin="library",
                    source_hint=src_hint,
                ))
                for cp_src, cp_dst, cp_size, cp_mtime in comp_tuples:
                    plans.append(MovePlan(
                        src=cp_src,
                        dst=cp_dst,
                        category=category,
                        reason="随主视频整组移动",
                        detected_code=detected_code,
                        status="PLANNED",
                        size=cp_size,
                        mtime_ns=cp_mtime,
                        video_group=g_key,
                        manual_override=True,
                        source_origin="library",
                        source_hint=src_hint,
                    ))
                group_records.append({
                    "item_id": iid,
                    "src": str(video_src),
                    "dst": str(video_dst),
                    "dst_rel": dst_rel.replace("\\", "/").strip("/"),
                    "src_category": src_category,
                    "category": category,
                    "status": "pending",
                })

            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            undo_path = self.data_dir / f"undo_log_codes_{ts}.csv"
            progress.stage = "移动库内文件"
            moved = 0
            failed = 0
            exec_errors: List[str] = []
            if plans:
                moved, failed, exec_errors, _ = execute_plans(
                    plans,
                    undo_path,
                    cleanup_empty_subdirs=False,
                    protected_roots=[lib_root / c for c in LIBRARY_CATEGORIES],
                    progress=progress,
                    file_index=self.file_index,
                    task_store=self.task_store,
                    task_id=task_id,
                    batch_origin="library",
                )
            stopped_early = progress.is_cancelled()

            moved_item_ids: List[str] = []
            succeeded_groups = 0
            failed_groups = 0
            for gr in group_records:
                if gr["status"] != "pending":
                    continue
                src_p = Path(gr["src"])
                dst_p = Path(gr["dst"])
                if not src_p.exists() and dst_p.exists():
                    gr["status"] = "succeeded"
                    moved_item_ids.append(str(gr["item_id"]))
                    succeeded_groups += 1
                elif stopped_early and src_p.exists():
                    gr["status"] = "skipped"
                    gr["reason"] = "已按取消请求安全停止，保留在原位置"
                    skipped_groups += 1
                else:
                    gr["status"] = "failed"
                    failed_groups += 1

            library_refreshed = False
            needs_rescan = False
            if moved_item_ids:
                moved_set = set(moved_item_ids)
                affected_dirs: Set[Path] = set()
                for gr in group_records:
                    if gr.get("status") == "succeeded":
                        affected_dirs.add(Path(str(gr["src"])).parent)
                        affected_dirs.add(Path(str(gr["dst"])).parent)
                try:
                    rescan_res = rescan_library_dirs(
                        lib_root,
                        self.data_dir,
                        self.task_store,
                        affected_dirs,
                    )
                    updated_items = list(rescan_res.get("items") or [])
                    prune_stale_library_draft(self.task_store, moved_set, updated_items)
                    library_refreshed = True
                    needs_rescan = False
                except Exception as exc:
                    LOGGER.warning("执行库内整理后局部刷新清单失败: %s", exc)
                    self.task_store.remove_library_items(moved_item_ids)
                    self.task_store.set_library_needs_rescan(True)
                    _, _, _, remaining_items = self.task_store.load_library_snapshot()
                    prune_stale_library_draft(self.task_store, moved_set, remaining_items)
                    library_refreshed = False
                    needs_rescan = True
            if moved > 0:
                cur_draft = self.task_store.get_library_draft()
                next_tc = dict(cur_draft.get("target_choice") or {})
                next_tc["confirmed"] = False
                cur_draft["target_choice"] = next_tc
                self.task_store.save_library_draft(cur_draft)
                self.task_store.mark_stale(["organize", "cleanup:duplicate", "clean-tags", "maintenance", "library"])

            affected_categories = sorted({
                str(c)
                for gr in group_records
                if gr.get("status") == "succeeded"
                for c in (gr.get("src_category"), gr.get("category"))
                if c in LIBRARY_CATEGORIES
            })
            all_errors = verify_errors + exec_errors
            resp: Dict[str, Any] = {
                "mode": "EXECUTE",
                "preview_id": preview_id,
                "origin": "library",
                "moved": moved,
                "failed": failed,
                "succeeded_groups": succeeded_groups,
                "skipped_groups": skipped_groups,
                "failed_groups": failed_groups,
                "planned": len(plans),
                "undo_log": str(undo_path) if moved > 0 else "",
                "undo_log_name": undo_path.name if moved > 0 else "",
                "fast_moves": progress.fast_moves,
                "copy_moves": progress.copy_moves,
                "archived_bytes": progress.archived_bytes,
                "copied_bytes": progress.copied_bytes,
                "affected_categories": affected_categories,
                "library_refreshed": library_refreshed,
                "needs_rescan": needs_rescan,
                "errors": all_errors[:50],
                "groups": group_records[:300],
            }
            if stopped_early:
                resp["stopped_early"] = True
                resp["unprocessed"] = max(0, len(group_records) - succeeded_groups - failed_groups)

            final_status = "cancelled" if stopped_early else "completed"
            self.task_store.update_library_execution(
                preview_id,
                status=final_status,
                undo_log_name=undo_path.name if moved > 0 else "",
                result=resp,
            )
            self.record_log(
                f"[库内整理执行] 成功 {succeeded_groups} 组（{moved} 个文件），跳过 {skipped_groups} 组，失败 {failed_groups} 组"
                + ("（已按请求提前停止）" if stopped_early else "")
            )
            return resp
        except Exception:
            self.task_store.update_library_execution(preview_id, status="failed")
            raise

    def get_library_item_video_path(self, item_id: str) -> Path:
        target_dir = self._require_library_root()
        item = self.task_store.get_library_item(item_id)
        if item is None:
            raise ValueError("库内条目不存在或清单已更新")
        return resolve_library_item_file(target_dir, item)

    def get_library_item_thumbnail(self, item_id: str, slot: int = 0) -> Optional[Tuple[bytes, str]]:
        target_dir = self._require_library_root()
        item = self.task_store.get_library_item(item_id)
        if item is None:
            return None
        file_path = resolve_library_item_file(target_dir, item)
        st = file_path.stat(follow_symlinks=False)
        return extract_library_thumbnail(
            file_path,
            self.data_dir / "library_thumbs",
            dev=str(st.st_dev),
            ino=str(st.st_ino),
            size=int(st.st_size),
            mtime_ns=int(st.st_mtime_ns),
            slot=slot,
        )

    def get_rules(self) -> Dict[str, Any]:
        if self.rules_path.exists():
            return load_rules(self.rules_path)
        if self.default_rules_path.exists():
            return load_rules(self.default_rules_path)
        raise FileNotFoundError(f"找不到标签规则文件: {self.rules_path}")

    def save_rules(self, rules: Dict[str, Any]) -> Dict[str, Any]:
        with self.task_lock:
            write_rules_file(self.rules_path, rules)
            self.task_store.mark_stale(["clean-tags"])
        return {"ok": True}

    def probe_storage(self) -> Dict[str, Any]:
        target_dir = self.library_root
        source_dir = self.sources_dir
        if source_dir is None:
            subdirs = self.list_source_subdirs()
            source_dir = subdirs[0] if subdirs else None
        if source_dir is None or target_dir is None:
            return {
                "sources_dir": str(source_dir) if source_dir is not None else "",
                "target_dir": str(target_dir) if target_dir is not None else "",
                "same_device": False,
                "archive_fast": False,
                "archive_error": "目录未配置或离线",
                "undo_fast": False,
                "undo_error": "",
            }
        return probe_move_capability(source_dir, target_dir)


_SERVICE_LOCK = threading.Lock()
_SERVICE: Optional[PeachService] = None


def get_service() -> PeachService:
    global _SERVICE
    with _SERVICE_LOCK:
        if _SERVICE is None:
            _SERVICE = PeachService(PeachConfig())
        return _SERVICE


def configure(config: PeachConfig) -> PeachService:
    global _SERVICE
    with _SERVICE_LOCK:
        if _SERVICE is None:
            _SERVICE = PeachService(config)
        else:
            _SERVICE.configure(config)
        return _SERVICE


def reset() -> None:
    global _SERVICE
    with _SERVICE_LOCK:
        if _SERVICE is not None:
            _SERVICE.stop_scheduler()
            _SERVICE = None
