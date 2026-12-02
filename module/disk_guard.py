"""Local disk free-space watchdog with hysteresis auto-pause and auto-resume."""
import logging
import os
import shutil
import threading
import time
from typing import Callable, Optional

from module import notifier, web_log

logger = logging.getLogger(__name__)


class DiskGuardConfig:
    """Configuration for monitoring local download disk space."""

    def __init__(self):
        self.enable: bool = False
        self.min_free_gb: float = 5.0
        self.resume_free_gb: float = 8.0
        self.check_interval_seconds: int = 60
        self.auto_pause: bool = True
        self.auto_resume: bool = True


def assign_disk_guard_config(config: DiskGuardConfig, raw: dict) -> DiskGuardConfig:
    """Apply a raw ``disk_guard`` config section to ``config``."""
    if not isinstance(raw, dict):
        return config
    if "enable" in raw:
        config.enable = bool(raw["enable"])
    if "min_free_gb" in raw:
        try:
            config.min_free_gb = round(max(0.5, min(float(raw["min_free_gb"]), 500.0)), 2)
        except (TypeError, ValueError):
            pass
    if "resume_free_gb" in raw:
        try:
            config.resume_free_gb = round(
                max(config.min_free_gb, min(float(raw["resume_free_gb"]), 1000.0)), 2
            )
        except (TypeError, ValueError):
            pass
    else:
        config.resume_free_gb = max(config.resume_free_gb, config.min_free_gb)
    if "check_interval_seconds" in raw:
        try:
            config.check_interval_seconds = max(
                15, min(int(raw["check_interval_seconds"]), 3600)
            )
        except (TypeError, ValueError):
            pass
    if "auto_pause" in raw:
        config.auto_pause = bool(raw["auto_pause"])
    if "auto_resume" in raw:
        config.auto_resume = bool(raw["auto_resume"])
    return config


_lock = threading.RLock()
_config = DiskGuardConfig()
_watch_path_provider: Optional[Callable[[], str]] = None
_paused_by_guard = False
_last_snapshot: dict = {}
_monitor_stop = threading.Event()
_monitor_thread: Optional[threading.Thread] = None


def configure(
    config: Optional[DiskGuardConfig],
    watch_path_provider: Optional[Callable[[], str]] = None,
) -> None:
    """Bind the active disk guard config and target directory provider."""
    global _config, _watch_path_provider
    with _lock:
        _config = config or DiskGuardConfig()
        if watch_path_provider is not None:
            _watch_path_provider = watch_path_provider


def get_config() -> DiskGuardConfig:
    with _lock:
        return _config


def clear_guard_pause() -> None:
    """Clear the auto-pause marker when the user manually changes download state."""
    global _paused_by_guard
    with _lock:
        _paused_by_guard = False


def is_paused_by_guard() -> bool:
    with _lock:
        return _paused_by_guard


def _resolve_existing_dir(path: str) -> str:
    candidate = os.path.abspath(path or ".")
    while candidate and not os.path.exists(candidate):
        parent = os.path.dirname(candidate)
        if parent == candidate:
            break
        candidate = parent
    return candidate or os.path.abspath(".")


def get_disk_status(
    path: Optional[str] = None,
    config: Optional[DiskGuardConfig] = None,
) -> dict:
    """Inspect current disk usage for ``path`` (or configured download path)."""
    with _lock:
        cfg = config or _config
        target = path or (_watch_path_provider() if _watch_path_provider else os.path.abspath("."))
        paused_flag = _paused_by_guard

    resolved = _resolve_existing_dir(target)
    try:
        usage = shutil.disk_usage(resolved)
        total_gb = round(usage.total / (1024 ** 3), 2)
        free_gb = round(usage.free / (1024 ** 3), 2)
        used_pct = round((usage.used / usage.total) * 100, 1) if usage.total > 0 else 0.0
        low = bool(cfg.enable and free_gb < cfg.min_free_gb)
        return {
            "ok": True,
            "path": resolved,
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
            "total_gb": total_gb,
            "free_gb": free_gb,
            "used_pct": used_pct,
            "low": low,
            "paused_by_guard": paused_flag,
            "min_free_gb": cfg.min_free_gb,
            "resume_free_gb": cfg.resume_free_gb,
            "checked_at": time.time(),
        }
    except OSError as exc:
        return {
            "ok": False,
            "path": resolved,
            "total_bytes": 0,
            "used_bytes": 0,
            "free_bytes": 0,
            "total_gb": 0.0,
            "free_gb": 0.0,
            "used_pct": 0.0,
            "low": False,
            "paused_by_guard": paused_flag,
            "min_free_gb": cfg.min_free_gb,
            "resume_free_gb": cfg.resume_free_gb,
            "error": str(exc),
            "checked_at": time.time(),
        }


def check_once(
    path: Optional[str] = None,
    config: Optional[DiskGuardConfig] = None,
) -> dict:
    """Evaluate disk space once and pause/resume downloads when crossing thresholds."""
    global _paused_by_guard, _last_snapshot
    cfg = config or get_config()
    status = get_disk_status(path=path, config=cfg)

    with _lock:
        _last_snapshot = status
        if not cfg.enable or not status.get("ok"):
            return status

        free_gb = float(status["free_gb"])
        resume_threshold = max(float(cfg.resume_free_gb), float(cfg.min_free_gb))
        from module.download_stat import (
            DownloadState,
            get_download_state,
            set_download_state,
        )

        if free_gb < float(cfg.min_free_gb):
            paused_now = False
            if cfg.auto_pause and get_download_state() is DownloadState.Downloading:
                set_download_state(DownloadState.StopDownload)
                _paused_by_guard = True
                paused_now = True
            status["paused_by_guard"] = _paused_by_guard
            status["low"] = True
            msg = (
                f"下载目录所在磁盘剩余空间仅 {free_gb:.2f} GB（低于阈值 {cfg.min_free_gb:.2f} GB）"
                + ("，已自动暂停下载队列" if paused_now or _paused_by_guard else "")
            )
            if paused_now:
                web_log.append_log("WARNING", msg, "module.disk_guard:check_once")
            notifier.send_notification_async(
                "本地磁盘空间不足告警",
                msg,
                event="disk_low",
                level="error",
                cooldown_key=f"disk_low:{status['path']}",
            )
        elif _paused_by_guard and cfg.auto_resume and free_gb >= resume_threshold:
            _paused_by_guard = False
            if get_download_state() is DownloadState.StopDownload:
                set_download_state(DownloadState.Downloading)
            status["paused_by_guard"] = False
            msg = (
                f"磁盘剩余空间已恢复至 {free_gb:.2f} GB（>= {resume_threshold:.2f} GB），"
                "已自动恢复下载队列"
            )
            web_log.append_log("INFO", msg, "module.disk_guard:check_once")
            notifier.send_notification_async(
                "磁盘空间恢复，已恢复下载",
                msg,
                event="disk_low",
                level="info",
            )

    return status


def start_monitor() -> None:
    """Start the background daemon thread for periodic disk-space checks."""
    global _monitor_thread
    with _lock:
        if _monitor_thread is not None and _monitor_thread.is_alive():
            return
        _monitor_stop.clear()

    def _loop() -> None:
        while True:
            cfg = get_config()
            interval = max(15, int(getattr(cfg, "check_interval_seconds", 60) or 60))
            if _monitor_stop.wait(interval):
                break
            try:
                if cfg.enable:
                    check_once(config=cfg)
            except Exception as exc:
                logger.warning("Disk guard check error: %s", exc)

    _monitor_thread = threading.Thread(
        target=_loop, name="disk_guard_monitor", daemon=True
    )
    _monitor_thread.start()


def stop_monitor() -> None:
    """Stop the background disk monitor thread."""
    global _monitor_thread
    _monitor_stop.set()
    with _lock:
        _monitor_thread = None
